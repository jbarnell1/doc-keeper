"""Ollama client: the only code in Keeper that talks to the local model server.

Structured output follows ADR-004: the JSON schema goes in the prompt, ``think`` is off, the reply
is parsed leniently (code fences, surrounding prose), validated with a pydantic model, and retried
once with a stricter instruction. Ollama 0.30 ignored ``format`` for qwen3.5 when thinking was
off; 0.40 honors it (ADR-042), but we still do not rely on it alone.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Any, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from doc_keeper.llm.jsonparse import extract_json

M = TypeVar("M", bound=BaseModel)

STRICT_RETRY = (
    "Your previous reply was not valid JSON for the schema. Reply again with ONLY one JSON object "
    "that matches the schema exactly: no prose, no markdown fences, null for unknown values."
)


# Ollama answers 500 when it stops a reply that loops on one token. That is the model failing on
# this input, not the server being down, so it must count as a failed attempt.
RUNAWAY_REPLY = "token repeat limit reached"


class OllamaError(Exception):
    pass


class OllamaUnavailable(OllamaError):
    """Server down, model loading failed, or timed out; retry later."""


def _http_error(path: str, status: int, text: str) -> OllamaError:
    unavailable = status >= 500 and RUNAWAY_REPLY not in text
    return (OllamaUnavailable if unavailable else OllamaError)(
        f"{path}: HTTP {status} {text[:300]}"
    )


@dataclass(frozen=True)
class ChatResult:
    content: str
    tool_calls: list[dict[str, Any]]
    duration_ms: int


class OllamaClient:
    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 600,
        keep_alive: str = "3m",
        num_ctx: int = 16384,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._http = httpx.Client(
            base_url=base_url.rstrip("/"), timeout=timeout, transport=transport
        )
        self.keep_alive = keep_alive
        # One fixed context size: changing num_ctx between calls makes Ollama reload the model.
        self.num_ctx = num_ctx

    def close(self) -> None:
        self._http.close()

    def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        try:
            response = self._http.post(path, json=body)
        except httpx.TransportError as exc:
            raise OllamaUnavailable(f"{path}: {exc}") from exc
        if response.status_code >= 400:
            raise _http_error(path, response.status_code, response.text)
        return response.json()

    def chat(
        self,
        model: str,
        messages: Sequence[dict[str, Any]],
        *,
        tools: Sequence[dict[str, Any]] | None = None,
        temperature: float = 0.0,
        max_tokens: int | None = None,
    ) -> ChatResult:
        options: dict[str, Any] = {"temperature": temperature, "num_ctx": self.num_ctx}
        if max_tokens:
            options["num_predict"] = max_tokens
        body: dict[str, Any] = {
            "model": model,
            "messages": list(messages),
            "stream": False,
            "think": False,
            "options": options,
            "keep_alive": self.keep_alive,
        }
        if tools:
            body["tools"] = list(tools)
        data = self._post("/api/chat", body)
        message = data.get("message") or {}
        return ChatResult(
            content=message.get("content") or "",
            tool_calls=message.get("tool_calls") or [],
            duration_ms=int((data.get("total_duration") or 0) / 1e6),
        )

    def chat_stream(
        self,
        model: str,
        messages: Sequence[dict[str, Any]],
        *,
        tools: Sequence[dict[str, Any]] | None = None,
        temperature: float = 0.0,
    ) -> Iterator[dict[str, Any]]:
        """Yield Ollama's streamed message chunks (content deltas and tool calls)."""
        body: dict[str, Any] = {
            "model": model,
            "messages": list(messages),
            "stream": True,
            "think": False,
            "keep_alive": self.keep_alive,
            "options": {"temperature": temperature, "num_ctx": self.num_ctx},
        }
        if tools:
            body["tools"] = list(tools)
        try:
            with self._http.stream("POST", "/api/chat", json=body) as response:
                if response.status_code >= 400:
                    response.read()
                    raise _http_error("/api/chat", response.status_code, response.text)
                for line in response.iter_lines():
                    if line.strip():
                        yield json.loads(line)
        except httpx.TransportError as exc:
            raise OllamaUnavailable(f"/api/chat stream: {exc}") from exc

    def chat_json(
        self,
        model: str,
        schema: type[M],
        system: str,
        user: str,
        *,
        images: Sequence[str] = (),
        retries: int = 1,
        max_tokens: int | None = None,
    ) -> tuple[M, str, int]:
        """Ask for one JSON object matching ``schema``. Returns (parsed, raw reply, total ms)."""
        user_msg: dict[str, Any] = {"role": "user", "content": user}
        if images:
            user_msg["images"] = list(images)
        messages: list[dict[str, Any]] = [{"role": "system", "content": system}, user_msg]
        total_ms = 0
        last_error = ""
        raw = ""
        for _ in range(retries + 1):
            result = self.chat(model, messages, max_tokens=max_tokens)
            total_ms += result.duration_ms
            raw = result.content
            try:
                return schema.model_validate(extract_json(raw)), raw, total_ms
            except (ValueError, ValidationError) as exc:
                last_error = str(exc)[:500]
                messages = [
                    *messages,
                    {"role": "assistant", "content": raw},
                    {"role": "user", "content": STRICT_RETRY},
                ]
        raise OllamaError(
            f"model did not return valid JSON after {retries + 1} tries: "
            f"{last_error}; reply started: {raw[:200]!r}"
        )

    def embed(
        self, model: str, texts: Sequence[str], *, dimensions: int | None = None
    ) -> list[list[float]]:
        body: dict[str, Any] = {
            "model": model,
            "input": list(texts),
            "keep_alive": self.keep_alive,
            "truncate": True,
        }
        if dimensions:
            body["dimensions"] = dimensions
        return self._post("/api/embed", body)["embeddings"]

    def loaded_models(self) -> list[str]:
        try:
            response = self._http.get("/api/ps", timeout=5)
            response.raise_for_status()
        except httpx.HTTPError:
            return []
        return [m.get("name", "") for m in response.json().get("models", [])]
