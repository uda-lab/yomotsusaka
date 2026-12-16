"""Exercise the ordinary batch CLI without a paid or live inference backend."""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from yomotsusaka import ollama_backend
from yomotsusaka.cli import run_batch
from yomotsusaka.inference_backend import InferenceBackendError
from yomotsusaka.search_gateway import SearchGateway

VALUE = "FIC/42EXAMPLE"


def input_one(tmp_path: Path):
    inbox = tmp_path / "test-inbox"
    inbox.mkdir()
    (inbox / "synthetic-filename.txt").write_text(
        f"Private identifier: {VALUE}. Please check the report.", encoding="utf-8"
    )
    vault = tmp_path / "test-vault"
    return inbox, vault


def run_local(inbox, vault):
    return run_batch.main([str(inbox), "--vault-root", str(vault), "--engine", "ollama"])


def stub_backend(monkeypatch, *, candidate=None, task=None):
    sent = []

    def generate(prompt, *, max_tokens=512):
        sent.append(prompt)
        if max_tokens == 256:
            assert VALUE not in prompt
            assert "<ID_NUMBER_" in prompt
            return task or '{"state":"action","actions":["check"]}'
        return candidate if candidate is not None else json.dumps(
            [{"value": VALUE, "kind": "ID_NUMBER"}]
        )

    monkeypatch.setattr(run_batch, "OllamaBackend", lambda: Mock(generate=generate))
    return sent


def test_local_cli_and_second_process_snapshot(tmp_path, monkeypatch, capsys):
    inbox, vault = input_one(tmp_path)
    sent = stub_backend(monkeypatch)
    assert run_local(inbox, vault) == 0
    assert "todo_ready=1 todo_held=0" in capsys.readouterr().out
    assert len(sent) == 2
    files = list((vault / "manifests").glob("*.json"))
    assert len(files) == 1
    assert files[0].stem.startswith("local-")
    assert VALUE not in files[0].read_text()
    second = SearchGateway()
    assert second.load(vault) == 1
    assert len(second.search("report")) == 1


@pytest.mark.parametrize("candidate", [
    'null', '[]', 'not-json', '[{"value":"not-present","kind":"ID_NUMBER"}]',
    '[{"value":"FIC/42EXAMPLE","kind":"ID_NUMBER"},{"value":"42EXAMPLE","kind":"ID_NUMBER"}]',
])
def test_hold_keeps_private_inbox_and_does_not_publish(
    tmp_path, monkeypatch, capsys, caplog, candidate
):
    inbox, vault = input_one(tmp_path)
    sent = stub_backend(monkeypatch, candidate=candidate)
    assert run_local(inbox, vault) == 2
    assert "committed=0 failed=1" in capsys.readouterr().out
    assert len(sent) == 1
    assert not (vault / "manifests").exists()
    assert not (vault / "private").exists()
    assert not (vault / "index").exists()
    assert str(inbox) not in caplog.text and "synthetic-filename" not in caplog.text
    assert VALUE not in caplog.text
    assert len(list(inbox.iterdir())) == 1


def test_failed_snapshot_retries_from_commit_without_model(
    tmp_path, monkeypatch, capsys, caplog,
):
    inbox, vault = input_one(tmp_path)
    stub_backend(monkeypatch)
    with monkeypatch.context() as local:
        local.setattr(SearchGateway, "snapshot", Mock(side_effect=OSError("synthetic fixture")))
        assert run_local(inbox, vault) == 1
        assert "index snapshot failed" in capsys.readouterr().err
    old = {p: p.read_bytes() for subdir in ("manifests", "private")
           for p in (vault / subdir).glob("*.json")}
    assert len(old) == 2
    monkeypatch.setattr(run_batch, "OllamaBackend", lambda: Mock(
        generate=Mock(side_effect=AssertionError("already committed; do not ask again"))
    ))
    assert run_local(inbox, vault) == 0
    assert {p: p.read_bytes() for p in old} == old
    index = SearchGateway()
    assert index.load(vault) == 1 and len(index.search("report")) == 1
    assert VALUE not in caplog.text


def test_todo_failure_is_not_a_redaction_failure(tmp_path, monkeypatch, capsys):
    inbox, vault = input_one(tmp_path)
    stub_backend(monkeypatch, task='{"state":"action","actions":["unexpected raw"]}')
    assert run_local(inbox, vault) == 0
    out = capsys.readouterr().out
    assert "committed=1 failed=0" in out
    assert "todo_ready=0 todo_held=1" in out
    assert "unexpected raw" not in out


def test_failed_local_connection_does_not_publish(tmp_path, monkeypatch, caplog):
    inbox, vault = input_one(tmp_path)
    monkeypatch.setattr(run_batch, "OllamaBackend", lambda: Mock(generate=Mock(
        side_effect=InferenceBackendError("internal value", reason="ollama_unavailable")
    )))
    assert run_local(inbox, vault) == 2
    assert not (vault / "manifests").exists()
    assert "ollama_unavailable" in caplog.text
    assert "internal value" not in caplog.text and str(inbox) not in caplog.text


def test_model_digest_preflight_never_posts_if_tag_changed(monkeypatch):
    conn = Mock()
    conn.getresponse.return_value.status = 200
    conn.getresponse.return_value.read.return_value = json.dumps(
        {"models": [{"name": ollama_backend.MODEL, "digest": "different"}]}
    ).encode()
    factory = Mock(return_value=conn)
    monkeypatch.setattr(ollama_backend.http.client, "HTTPConnection", factory)
    with pytest.raises(InferenceBackendError, match="missing or changed"):
        ollama_backend.OllamaBackend().generate("synthetic payload")
    factory.assert_called_once_with("127.0.0.1", 11434, timeout=5)
    assert conn.request.call_args.args == ("GET", "/api/tags")


def test_fixed_loopback_chat_and_payload(monkeypatch):
    conn = Mock()
    conn.getresponse.return_value.status = 200
    conn.getresponse.return_value.read.side_effect = [
        json.dumps({"models": [{"name": ollama_backend.MODEL, "digest": ollama_backend.DIGEST}]}),
        json.dumps({"model": ollama_backend.MODEL, "done": True, "done_reason": "stop",
                    "message": {"role": "assistant", "content": "[]"}}),
    ]
    factory = Mock(return_value=conn)
    monkeypatch.setattr(ollama_backend.http.client, "HTTPConnection", factory)
    assert ollama_backend.OllamaBackend().generate("synthetic payload", max_tokens=17) == "[]"
    assert factory.call_count == 2
    assert all(call.args == ("127.0.0.1", 11434) for call in factory.call_args_list)
    posted = json.loads(conn.request.call_args.kwargs["body"])
    assert conn.request.call_args.args == ("POST", "/api/chat")
    assert posted["messages"] == [{"role": "user", "content": "synthetic payload"}]
    assert posted["options"]["num_predict"] == 17 and posted["think"] is False


def test_local_inbox_and_vault_cannot_ingest_each_other(tmp_path, capsys):
    inbox, _ = input_one(tmp_path)
    assert run_local(inbox, inbox / "accidental-vault") == 1
    assert "must not overlap" in capsys.readouterr().err
    assert not (inbox / "accidental-vault").exists()


def test_incomplete_prior_commit_is_held_without_reinference(tmp_path, monkeypatch, capsys):
    inbox, vault = input_one(tmp_path)
    stub_backend(monkeypatch)
    assert run_local(inbox, vault) == 0
    capsys.readouterr()
    dictionary = next((vault / "private").glob("*.json"))
    dictionary.write_bytes(b"broken")
    monkeypatch.setattr(run_batch, "OllamaBackend", lambda: Mock(
        generate=Mock(side_effect=AssertionError("do not overwrite an incomplete commit"))
    ))
    assert run_local(inbox, vault) == 2
    assert "committed=0 failed=1" in capsys.readouterr().out
    assert dictionary.read_bytes() == b"broken"
