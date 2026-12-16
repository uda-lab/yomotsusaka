"""Run and score the fixed synthetic corpus. Nothing reads a mailbox."""

import argparse
import contextlib
import hashlib
import json
import os
import sqlite3
from pathlib import Path

from audit import Audit
from ollama_client import Local, MODEL, DIGEST, OPTS, THINK
from predictor import predict
from synthetic import build, canonical, digest

BATCH = 4
SOURCE = Path(__file__).resolve().parent
CHECKOUT = next((p for p in SOURCE.parents if (p / ".git").exists()), SOURCE)
MODULES = ("run.py", "audit.py", "ollama_client.py", "predictor.py", "synthetic.py")


def dataset_identity(cases):
    return dict(n=len(cases), dataset_sha256=digest(cases), order_sha256=digest(list(cases)))


def identity(cases):
    return digest(dict(
        dataset=dataset_identity(cases), batch=BATCH,
        model=MODEL, model_digest=DIGEST, think=THINK, options=OPTS,
        source={name: hashlib.sha256((SOURCE / name).read_bytes()).hexdigest()
                for name in MODULES},
    ))


def read_batches(db, cases):
    if db.execute("SELECT v FROM manifest").fetchall() != [(identity(cases),)]:
        raise ValueError("Checkpoint input, model or source identity mismatch")
    rows = db.execute("SELECT i,payload,hash FROM batches ORDER BY i").fetchall()
    if len(rows) * BATCH > len(cases):
        raise ValueError("Checkpoint has too many batches")
    for j, (i, payload, saved_digest) in enumerate(rows):
        if i != BATCH * j or digest(payload.encode()) != saved_digest:
            raise ValueError("Checkpoint batch offset or checksum mismatch")
        content = json.loads(payload)
        if set(content) != {"predictions", "calls"} or len(content["predictions"]) != BATCH:
            raise ValueError("Invalid checkpoint batch")
        yield i, content


def score_batches(batches, cases):
    keys = list(cases)
    audit = Audit()
    calls = 0
    for i, content in batches:
        for key, result in zip(keys[i:i+BATCH], content["predictions"]):
            audit.accept(cases[key], result)
        calls += len(content["calls"])
    if audit.n != len(cases):
        raise ValueError("Checkpoint is incomplete")
    return dict(calls=calls, **audit.summary())


def score_checkpoint(path, cases):
    wal = path.with_name(path.name + "-wal")
    if wal.exists() and wal.stat().st_size:
        raise ValueError("Stop the writing process and checkpoint the WAL before offline scoring")
    with contextlib.closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        return score_batches(read_batches(db, cases), cases)


def run_checkpoint(out, cases, resume):
    out = out.resolve()
    if CHECKOUT in (out, *out.parents):
        raise ValueError("Use a dedicated output directory outside the repository checkout")
    path = out / "batches.sqlite3"
    if resume:
        if not out.is_dir() or not path.is_file() or any(p.is_symlink() for p in out.iterdir()):
            raise ValueError("Resume requires an existing experiment directory with no links")
        connection = sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)
    else:
        out.mkdir(mode=0o700)  # fail if the output directory already exists
        connection = sqlite3.connect(path)
    with contextlib.closing(connection) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA synchronous=FULL")
        if not resume:
            with db:
                db.execute("CREATE TABLE manifest (v TEXT PRIMARY KEY)")
                db.execute("CREATE TABLE batches (i INTEGER PRIMARY KEY, payload TEXT NOT NULL, "
                           "hash TEXT NOT NULL)")
                db.execute("INSERT INTO manifest VALUES (?)", (identity(cases),))
        done = len(list(read_batches(db, cases))) * BATCH
        keys = list(cases)
        if done < len(keys):
            client = Local()
            for offset in range(done, len(keys), BATCH):
                ids = keys[offset:offset+BATCH]
                visible = {k: {"parts": [list(pair) for pair in cases[k]["parts"]]} for k in ids}
                start = len(client.trace)
                preds = predict(client, visible)
                payload = canonical(dict(predictions=[preds.get(k) for k in ids],
                                         calls=client.trace[start:])).decode()
                with db:
                    db.execute("INSERT INTO batches VALUES (?,?,?)",
                               (offset, payload, digest(payload.encode())))
        return score_batches(read_batches(db, cases), cases)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("verify", help="Regenerate the fixed input and display its hashes offline")
    scorer = commands.add_parser("score", help="Rescore a complete synthetic checkpoint read-only")
    scorer.add_argument("--db", type=Path, required=True)
    live = commands.add_parser("run", help="Run the synthetic corpus using Ollama on localhost")
    live.add_argument("--output", type=Path, required=True)
    live.add_argument("--resume", action="store_true")
    args = parser.parse_args()
    if not __debug__:
        raise SystemExit("Do not use Python -O: generator and scorer assertions are required")
    os.umask(0o077)
    cases = build()
    if args.command == "verify":
        result = dataset_identity(cases)
    elif args.command == "score":
        result = score_checkpoint(args.db.resolve(), cases)
    else:
        result = run_checkpoint(args.output.resolve(), cases, args.resume)
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
