"""Explicit private-boundary transport for the installed local model."""

from __future__ import annotations

import http.client
import json

from yomotsusaka.inference_backend import InferenceBackend, InferenceBackendError

MODEL = "gemma4:26b"
DIGEST = "5571076f3d70050487b26b341705799e0ab29b808164f90d20d4cf84f699d251"


class OllamaBackend(InferenceBackend):
    """Do not proxy, redirect, pull a model or fall back to another provider."""

    def _json(self, method: str, path: str, *, timeout: float, body: bytes | None = None) -> dict:
        conn = http.client.HTTPConnection("127.0.0.1", 11434, timeout=timeout)
        try:
            conn.request(method, path, body=body, headers={"Content-Type": "application/json"})
            response = conn.getresponse()
            if response.status != 200:
                raise InferenceBackendError(
                    "Ollama service rejected request", reason="ollama_unavailable"
                )
            value = json.loads(response.read(1024 * 1024))
        except TimeoutError:
            raise InferenceBackendError("Ollama timed out", reason="ollama_timeout") from None
        except (OSError, http.client.HTTPException):
            raise InferenceBackendError(
                "Ollama unavailable", reason="ollama_unavailable"
            ) from None
        except (ValueError, RecursionError):
            raise InferenceBackendError(
                "Ollama response invalid", reason="ollama_invalid_response"
            ) from None
        finally:
            conn.close()
        if not isinstance(value, dict) or "error" in value:
            raise InferenceBackendError("Ollama response invalid", reason="ollama_invalid_response")
        return value

    def _require_model(self) -> None:
        entries = self._json("GET", "/api/tags", timeout=5).get("models")
        if not isinstance(entries, list):
            raise InferenceBackendError("Ollama response invalid", reason="ollama_invalid_response")
        matches = [x for x in entries if isinstance(x, dict) and x.get("name") == MODEL]
        if len(matches) != 1 or matches[0].get("digest") != DIGEST:
            raise InferenceBackendError(
                "Ollama model missing or changed", reason="ollama_model_mismatch"
            )

    def health_check(self) -> bool:
        try:
            self._require_model()
        except InferenceBackendError:
            return False
        return True

    def generate(self, prompt: str, *, max_tokens: int = 512) -> str:
        self._require_model()
        body = json.dumps(
            {
                "model": MODEL,
                "messages": [{"role": "user", "content": prompt}],
                "stream": False,
                "think": False,
                "keep_alive": "3m",
                "options": {
                    "temperature": 0, "seed": 19, "num_ctx": 8192, "num_predict": max_tokens
                },
            },
            ensure_ascii=False,
        ).encode()
        value = self._json("POST", "/api/chat", timeout=240, body=body)
        message = value.get("message")
        if (
            value.get("model") != MODEL or value.get("done") is not True
            or value.get("done_reason") != "stop" or not isinstance(message, dict)
            or message.get("role") != "assistant"
            or not isinstance(message.get("content"), str) or not message["content"].strip()
        ):
            raise InferenceBackendError("Ollama response invalid", reason="ollama_invalid_response")
        return message["content"]
