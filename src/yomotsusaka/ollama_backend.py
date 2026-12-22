"""Explicit private-boundary transport for the installed local model."""

from __future__ import annotations

import http.client
import json
from dataclasses import dataclass

from yomotsusaka.inference_backend import InferenceBackendError, StructuredInferenceBackend


@dataclass(frozen=True)
class Model:
    name: str
    digest: str


MUSE = Model(
    "muse-glimmer-1.5:30b",
    "48d59e0e5f2db7772de3d77408f35ee67da3ee92d29a181ff4fed31e64c1e156",
)
OPTIONS = {"temperature": 0, "seed": 19, "num_ctx": 8192}


class OllamaBackend(StructuredInferenceBackend):
    """Do not proxy, redirect, pull a model or fall back to another provider."""

    def __init__(self, model: Model = MUSE) -> None:
        self.model = model

    def _json(self, method: str, path: str, *, timeout: float, body: bytes | None = None) -> dict:
        conn = http.client.HTTPConnection("127.0.0.1", 11434, timeout=timeout)
        try:
            conn.request(method, path, body=body, headers={"Content-Type": "application/json"})
            response = conn.getresponse()
            if response.status != 200:
                raise InferenceBackendError(
                    "Ollama service rejected request", reason="ollama_unavailable"
                )
            payload = response.read(1024 * 1024 + 1)
            if len(payload) > 1024 * 1024:
                raise ValueError
            value = json.loads(payload)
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
        matches = [x for x in entries if isinstance(x, dict) and x.get("name") == self.model.name]
        if len(matches) != 1 or matches[0].get("digest") != self.model.digest:
            raise InferenceBackendError(
                "Ollama model missing or changed", reason="ollama_model_mismatch"
            )

    def health_check(self) -> bool:
        try:
            self._require_model()
        except InferenceBackendError:
            return False
        return True

    def generate(
        self, prompt: str, *, max_tokens: int = 512, schema: dict | None = None
    ) -> str:
        # Conservative byte budget for this pilot. Never let the server silently
        # crop a long document to fit the context (reserve space for the template).
        if len(prompt.encode()) + max_tokens + 256 > OPTIONS["num_ctx"]:
            raise InferenceBackendError("Ollama input too long", reason="ollama_context_limit")
        self._require_model()
        body = json.dumps(
            {
                "model": self.model.name,
                **({"format": schema} if schema is not None else {}),
                "messages": [{"role": "user", "content": prompt}],
                "stream": False,
                "think": False,
                "keep_alive": "3m",
                "options": {**OPTIONS, "num_predict": max_tokens},
            },
            ensure_ascii=False,
        ).encode()
        value = self._json("POST", "/api/chat", timeout=240, body=body)
        if value.get("done_reason") == "length":
            raise InferenceBackendError("Ollama output truncated", reason="ollama_truncated")
        message = value.get("message")
        if (
            value.get("model") != self.model.name or value.get("done") is not True
            or value.get("done_reason") != "stop" or not isinstance(message, dict)
            or message.get("role") != "assistant"
            or not isinstance(message.get("content"), str) or not message["content"].strip()
        ):
            raise InferenceBackendError("Ollama response invalid", reason="ollama_invalid_response")
        return message["content"]
