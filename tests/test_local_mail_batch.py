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

    def generate(prompt, *, max_tokens=512, schema):
        sent.append(prompt)
        if "actions" in schema["properties"]:
            assert VALUE not in prompt
            assert "<ID_NUMBER_" in prompt
            if isinstance(task, Exception):
                raise task
            return task or '{"state":"action","actions":["check"]}'
        return candidate if candidate is not None else json.dumps(
            {"decision": "redact", "values": [{"value": VALUE, "kind": "ID_NUMBER"}]}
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
        {"models": [{"name": ollama_backend.MUSE.name, "digest": "different"}]}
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
        json.dumps({"models": [{"name": ollama_backend.MUSE.name, "digest": ollama_backend.MUSE.digest}]}),
        json.dumps({"model": ollama_backend.MUSE.name, "done": True, "done_reason": "stop",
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


@pytest.mark.parametrize("failure", [
    '{"state":"hold","actions":[]}', 'invalid',
    InferenceBackendError("private diagnostic", reason="ollama_timeout"),
])
def test_retry_todo_from_committed_projection_only(tmp_path, monkeypatch, capsys, failure):
    inbox, vault = input_one(tmp_path)
    sent = stub_backend(monkeypatch, task=failure)
    assert run_local(inbox, vault) == 0
    assert "todo_ready=0 todo_held=1" in capsys.readouterr().out
    files = [next((vault / part).glob("*.json")) for part in ("manifests", "private")]
    original = [f.stat().st_mtime_ns for f in files]
    # Recovery does not depend on retaining the private inbox.
    next(inbox.iterdir()).unlink()
    second = stub_backend(monkeypatch)
    assert run_local(inbox, vault) == 0
    assert second == [sent[1]]
    assert "todo_ready=1 todo_held=0" in capsys.readouterr().out
    result = json.loads(next((vault / "todos").glob("*.json")).read_text())
    assert result["task"] == {"state": "action", "actions": ["check"]}
    assert VALUE not in str(result)
    assert run_local(inbox, vault) == 0
    assert len(second) == 1
    assert [f.stat().st_mtime_ns for f in files] == original


@pytest.mark.parametrize("damage", ["corrupt", "missing", "missing_manifest"])
def test_rejected_snapshot_cannot_resurface(tmp_path, monkeypatch, damage):
    inbox, vault = input_one(tmp_path)
    sent = stub_backend(monkeypatch)
    assert run_local(inbox, vault) == 0
    assert SearchGateway().load(vault) == 1
    if damage == "missing_manifest":
        next((vault / "manifests").glob("*.json")).unlink()
        next(inbox.iterdir()).unlink()
    else:
        dictionary = next((vault / "private").glob("*.json"))
        if damage == "corrupt":
            dictionary.write_bytes(b"broken")
        else:
            dictionary.unlink()
    assert run_local(inbox, vault) == (0 if damage == "missing_manifest" else 2)
    assert len(sent) == 2
    recovered = SearchGateway()
    assert recovered.load(vault) == 0
    assert not recovered.search("report")


def test_retry_targets_only_pending_committed_local_documents(tmp_path, monkeypatch, capsys):
    inbox, vault = input_one(tmp_path)
    (inbox / "second.txt").write_text(next(inbox.iterdir()).read_text())
    stub_backend(monkeypatch)
    assert run_local(inbox, vault) == 0
    assert "todo_ready=2 todo_held=0" in capsys.readouterr().out
    first, second = sorted((vault / "todos").glob("*.json"))
    first.write_text("broken")
    unaffected = second.stat().st_mtime_ns
    sent = stub_backend(monkeypatch, task='{"state":"hold","actions":[]}')
    assert run_local(inbox, vault) == 0
    assert "todo_ready=0 todo_held=1" in capsys.readouterr().out
    assert len(sent) == 1
    retry = stub_backend(monkeypatch)
    assert run_local(inbox, vault) == 0
    assert retry == sent
    assert second.stat().st_mtime_ns == unaffected
    next((vault / "private").glob("*.json")).unlink()
    assert run_local(inbox, vault) == 2
    assert SearchGateway().load(vault) == 1
    assert len(retry) == 1


def test_failed_todo_write_stays_pending_without_losing_index(tmp_path, monkeypatch, capsys):
    inbox, vault = input_one(tmp_path)
    vault.mkdir()
    path = vault / "todos"
    path.touch()
    stub_backend(monkeypatch)
    assert run_local(inbox, vault) == 0
    assert "todo_ready=0 todo_held=1" in capsys.readouterr().out
    assert SearchGateway().load(vault) == 1
    path.unlink()
    sent = stub_backend(monkeypatch)
    assert run_local(inbox, vault) == 0
    assert "todo_ready=1 todo_held=0" in capsys.readouterr().out
    assert len(sent) == 1


def test_verified_clear_uses_proposer_path_without_loosening_public_request(
    tmp_path, monkeypatch, capsys
):
    from yomotsusaka.boundary import ProcessRequest
    from yomotsusaka.facade import LocalFacade

    inbox, vault = input_one(tmp_path)
    text = "共用の窓口はdesk@example.invalid。ご案内です。"
    next(inbox.iterdir()).write_text(text)
    backend = Mock()
    backend.generate.side_effect = [
        '{"decision":"clear","values":[]}', '{"state":"none","actions":[]}',
    ]
    monkeypatch.setattr(run_batch, "OllamaBackend", lambda: backend)
    assert run_local(inbox, vault) == 0
    assert "todo_ready=1 todo_held=0" in capsys.readouterr().out
    assert SearchGateway().load(vault) == 1
    with pytest.raises(ValueError):
        LocalFacade(vault).process(ProcessRequest(doc_id="ambiguous", raw_text=text, spans=[]))


def test_diagnostic_does_not_echo_or_accept_model_text(tmp_path, monkeypatch, caplog):
    inbox, vault = input_one(tmp_path)
    sent = stub_backend(monkeypatch, candidate='{"decision":"clear","values":[]}')
    assert run_local(inbox, vault) == 2
    assert len(sent) == 1
    assert "private_residual" in caplog.text
    assert VALUE not in caplog.text
    assert not (vault / "manifests").exists()


@pytest.mark.parametrize("label", [
    "非共用の連絡先は", "not public contact: ", "備品担当の連絡先は",
    "未公開の窓口は", "公開しないメール：", "publicity contact: ", "共有不可の窓口：",
])
def test_clear_must_not_publish_negated_or_unrelated_contacts(
    tmp_path, monkeypatch, caplog, label
):
    inbox, vault = input_one(tmp_path)
    address = "box@example.invalid"
    next(inbox.iterdir()).write_text(f"{label}{address}。")
    sent = stub_backend(monkeypatch, candidate='{"decision":"clear","values":[]}')
    assert run_local(inbox, vault) == 2
    assert len(sent) == 1
    assert address not in caplog.text
    assert not (vault / "manifests").exists()
    assert SearchGateway().load(vault) == 0


@pytest.mark.parametrize("role", ["受取人", "申請者", "届出人"])
def test_clear_omitting_recipient_fails_before_commit_and_todo(
    tmp_path, monkeypatch, caplog, role
):
    inbox, vault = input_one(tmp_path)
    name = "人工の" + "甲"
    next(inbox.iterdir()).write_text(f"{role}は{name}。貸出用物品の資産記号：BOX/0123。")
    sent = stub_backend(monkeypatch, candidate='{"decision":"clear","values":[]}')
    assert run_local(inbox, vault) == 2
    assert len(sent) == 1
    assert "private_residual" in caplog.text and name not in caplog.text
    assert not (vault / "manifests").exists()
    assert not (vault / "todos").exists()
    assert SearchGateway().load(vault) == 0


def test_dictionary_without_manifest_never_restarts_inference(tmp_path, monkeypatch):
    inbox, vault = input_one(tmp_path)
    sent = stub_backend(monkeypatch)
    assert run_local(inbox, vault) == 0
    next((vault / "manifests").glob("*.json")).unlink()
    dictionary = next((vault / "private").glob("*.json"))
    stamp = dictionary.stat().st_mtime_ns
    assert run_local(inbox, vault) == 2
    assert len(sent) == 2
    assert dictionary.stat().st_mtime_ns == stamp
    assert not list((vault / "manifests").glob("*.json"))
    assert SearchGateway().load(vault) == 0


@pytest.mark.parametrize("separator", ["、", ", ", "，", " ", "／", ""])
@pytest.mark.parametrize("assignment", ["：", "　"])
def test_prior_name_cannot_hide_behind_later_mask(tmp_path, monkeypatch, separator, assignment):
    inbox, vault = input_one(tmp_path)
    next(inbox.iterdir()).write_text(f"氏名{assignment}人工の甲{separator}社員番号：{VALUE}。")
    sent = stub_backend(monkeypatch)
    assert run_local(inbox, vault) == 2
    assert len(sent) == 1
    assert not (vault / "manifests").exists()
    assert SearchGateway().load(vault) == 0
