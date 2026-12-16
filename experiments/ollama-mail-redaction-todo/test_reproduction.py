"""Checks for a new checkout: fixed input, independent scorer and offline readback."""

import contextlib
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from audit import Audit, score
from run import BATCH, CHECKOUT, identity, run_checkpoint, score_checkpoint
from synthetic import build, canonical, digest

# Input/output golden values for generator identity only, not inference artifacts.
DATASET = "59a2f556b644cc6f3f3d50ef05e51ee09e35b0aeb7fb8f925fa88f3bcce3886f"
ORDER = "d180e217d2e7e8c7153c84297beac1e95365ce0b7eb4df3e32baa0c595977aca"


def known_answer(case):
    return {k: case[k] for k in ("state", "actions", "private")}


class ReproductionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = build()

    def test_offline_verify_cli(self):
        result = subprocess.run([sys.executable, "-B", "run.py", "verify"],
                                cwd=Path(__file__).resolve().parent, check=True,
                                capture_output=True, text=True)
        self.assertEqual(json.loads(result.stdout),
                         dict(n=1024, dataset_sha256=DATASET, order_sha256=ORDER))
        self.assertEqual(len({canonical(x["parts"]) for x in self.cases.values()}), 1024)

    def test_score_distinguishes_same_string_in_different_roles(self):
        case = next(x for x in self.cases.values()
                    if {dict(x["parts"])[i] for i in x["date"]} &
                       {dict(x["parts"])[i] for i in x["private"]})
        good = known_answer(case)
        audit = Audit()
        audit.accept(case, good)
        audit.accept(case, dict(good, private=good["private"]+case["date"]))
        self.assertEqual(audit.summary()["totals"]["joint"], 2)
        self.assertEqual(audit.summary()["totals"]["date_mask"], 1)
        self.assertEqual(score(dict(good, private=case["date"]), case)["leak"], 1)
        public = next(i for i, _ in case["parts"] if i not in case["private"]+case["date"])
        wrong = dict(good, private=good["private"]+[public])
        self.assertEqual(score(wrong, case)["over"], 1)
        self.assertEqual(score(dict(good, state="hold" if good["state"]!="hold" else "done"),
                               case)["joint"], 0)
        self.assertFalse(score(None, case)["valid"])

    def test_real_sqlite_offline_score_and_integrity(self):
        entries = list(self.cases.values())
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "generated-test.sqlite3"
            with contextlib.closing(sqlite3.connect(path)) as db:
                with db:
                    db.execute("CREATE TABLE manifest (v TEXT PRIMARY KEY)")
                    db.execute("CREATE TABLE batches (i INTEGER PRIMARY KEY,payload TEXT,hash TEXT)")
                    db.execute("INSERT INTO manifest VALUES (?)", (identity(self.cases),))
                    for i in range(0, len(entries), BATCH):
                        answers = [known_answer(x) for x in entries[i:i+BATCH]]
                        payload = canonical(dict(predictions=answers, calls=[]))
                        db.execute("INSERT INTO batches VALUES (?,?,?)",
                                   (i, payload.decode(), digest(payload)))
            before = hashlib.sha256(path.read_bytes()).hexdigest()
            summary = score_checkpoint(path, self.cases)
            self.assertEqual(summary["totals"]["joint"], len(entries))
            self.assertEqual(summary["calls"], 0)
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)
            with contextlib.closing(sqlite3.connect(path)) as db:
                with db:
                    db.execute("UPDATE batches SET hash='intentionally-invalid' WHERE i=0")
            with self.assertRaisesRegex(ValueError, "checksum"):
                score_checkpoint(path, self.cases)


    def test_rejects_output_under_repository_checkout(self):
        path = CHECKOUT / "test-reserved-output-never-created"
        with self.assertRaisesRegex(ValueError, "outside the repository checkout"):
            run_checkpoint(path, self.cases, False)
        self.assertFalse(path.exists())

    def test_run_resumes_only_incomplete_batches(self):
        cases = dict(list(self.cases.items())[:2*BATCH])
        visited = []

        class FixtureClient:
            trace = ()

        def interrupted(client, visible):
            self.assertTrue(all(set(x) == {"parts"} for x in visible.values()))
            visited.append(tuple(visible))
            if len(visited) == 2:
                raise RuntimeError("diagnostic simulated interruption")
            return {key: known_answer(cases[key]) for key in visible}

        def finish(client, visible):
            visited.append(tuple(visible))
            return {key: known_answer(cases[key]) for key in visible}

        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "new"
            with mock.patch("run.Local", FixtureClient), mock.patch("run.predict", interrupted):
                with self.assertRaisesRegex(RuntimeError, "interruption"):
                    run_checkpoint(out, cases, False)
            with self.assertRaisesRegex(ValueError, "incomplete"):
                score_checkpoint(out / "batches.sqlite3", cases)
            with mock.patch("run.Local", FixtureClient), mock.patch("run.predict", finish):
                result = run_checkpoint(out, cases, True)
            self.assertEqual(result["totals"]["joint"], len(cases))
            self.assertEqual(visited, [tuple(list(cases)[:BATCH]), tuple(list(cases)[BATCH:]),
                                       tuple(list(cases)[BATCH:])])
            with mock.patch("run.Local", side_effect=AssertionError("must not call model")):
                self.assertEqual(run_checkpoint(out, cases, True), result)


if __name__ == "__main__":
    unittest.main()
