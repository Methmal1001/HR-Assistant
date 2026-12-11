"""Client for the local Ollama HTTP API (no cloud AI services are used)."""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from typing import Iterator

import httpx

logger = logging.getLogger(__name__)


class OllamaError(Exception):
    """Base error. `str(exc)` is a user-friendly message."""


class OllamaConnectionError(OllamaError):
    pass


class OllamaTimeoutError(OllamaError):
    pass


class OllamaModelNotFoundError(OllamaError):
    pass


@dataclass
class OllamaStatus:
    base_url: str
    model: str
    running: bool = False
    model_available: bool = False
    version: str | None = None
    available_models: list[str] = field(default_factory=list)
    latency_ms: int | None = None
    message: str = ""

    @property
    def ready(self) -> bool:
        return self.running and self.model_available


def model_matches(configured: str, installed: str) -> bool:
    """'llama3.1' matches 'llama3.1:latest'; 'llama3.1:8b' must match exactly."""
    if configured == installed:
        return True
    if ":" not in configured:
        return installed == f"{configured}:latest"
    return False


class OllamaService:
    def __init__(
        self,
        base_url: str = "http://localhost:11434",
        model: str = "llama3.1:8b",
        timeout: float = 180.0,
        temperature: float = 0.2,
        num_ctx: int = 8192,
        transport: httpx.BaseTransport | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout
        self.temperature = temperature
        self.num_ctx = num_ctx
        self._transport = transport

    def _client(self, timeout: float | None = None) -> httpx.Client:
        total = timeout if timeout is not None else self.timeout
        return httpx.Client(
            base_url=self.base_url,
            timeout=httpx.Timeout(total, connect=min(5.0, total)),
            transport=self._transport,
        )

    def _unreachable_message(self) -> str:
        return (
            f"Cannot connect to Ollama at {self.base_url}. Make sure Ollama is running "
            "(start the Ollama app or run 'ollama serve') and try again."
        )

    # --- Health -------------------------------------------------------------------
    def list_models(self) -> list[str]:
        try:
            with self._client(timeout=5.0) as client:
                resp = client.get("/api/tags")
                resp.raise_for_status()
                return [m.get("name", "") for m in resp.json().get("models", [])]
        except httpx.ConnectTimeout as exc:
            raise OllamaConnectionError(self._unreachable_message()) from exc
        except httpx.TimeoutException as exc:
            raise OllamaTimeoutError(f"Ollama at {self.base_url} did not respond in time.") from exc
        except httpx.HTTPError as exc:
            raise OllamaConnectionError(self._unreachable_message()) from exc
        except ValueError as exc:
            raise OllamaError("Ollama returned an unexpected response while listing models.") from exc

    def check_status(self) -> OllamaStatus:
        status = OllamaStatus(base_url=self.base_url, model=self.model)
        started = time.perf_counter()
        try:
            models = self.list_models()
        except OllamaError as exc:
            status.message = str(exc)
            return status
        status.running = True
        status.latency_ms = int((time.perf_counter() - started) * 1000)
        status.available_models = sorted(models)
        status.model_available = any(model_matches(self.model, m) for m in models)
        try:
            with self._client(timeout=3.0) as client:
                status.version = client.get("/api/version").json().get("version")
        except (httpx.HTTPError, ValueError):
            status.version = None
        status.message = (
            f"Connected. Model '{self.model}' is available."
            if status.model_available
            else f"Ollama is running, but model '{self.model}' is not installed. Run: ollama pull {self.model}"
        )
        return status

    def warm_up(self) -> bool:
        """Ask Ollama to load the model into memory (an empty chat loads it without generating)."""
        try:
            with self._client() as client:
                resp = client.post("/api/chat", json={"model": self.model, "messages": [], "keep_alive": "30m",
                                                      "options": {"num_ctx": self.num_ctx}})
                return resp.status_code < 400
        except httpx.HTTPError:
            return False

    # --- Chat ---------------------------------------------------------------------
    def _payload(self, messages: list[dict], stream: bool) -> dict:
        return {
            "model": self.model,
            "messages": messages,
            "stream": stream,
            "keep_alive": "30m",
            "options": {"temperature": self.temperature, "num_ctx": self.num_ctx, "num_predict": 900},
        }

    def _raise_for_response(self, resp: httpx.Response) -> None:
        if resp.status_code < 400:
            return
        try:
            resp.read()
            detail = resp.json().get("error", "")
        except (ValueError, httpx.HTTPError):
            detail = resp.text if hasattr(resp, "text") else ""
        if resp.status_code == 404 or "not found" in str(detail).lower():
            raise OllamaModelNotFoundError(
                f"The model '{self.model}' is not available in Ollama. Run: ollama pull {self.model}"
            )
        raise OllamaError(f"Ollama returned an error ({resp.status_code}): {detail or 'unknown error'}")

    def chat_json(self, messages: list[dict], schema: dict, max_tokens: int = 200) -> dict:
        """Structured output: the model must answer with JSON matching ``schema`` (Ollama 'format')."""
        payload = self._payload(messages, stream=False)
        payload["format"] = schema
        payload["options"] = {**payload["options"], "temperature": 0, "num_predict": max_tokens}
        try:
            with self._client() as client:
                resp = client.post("/api/chat", json=payload)
                self._raise_for_response(resp)
                data = resp.json()
        except httpx.TimeoutException as exc:
            raise OllamaTimeoutError("The AI model took too long to read the request.") from exc
        except httpx.HTTPError as exc:
            raise OllamaConnectionError(self._unreachable_message()) from exc
        except ValueError as exc:
            raise OllamaError("Ollama returned an unexpected (non-JSON) response.") from exc
        try:
            result = json.loads((data.get("message") or {}).get("content", "") or "{}")
        except json.JSONDecodeError as exc:
            raise OllamaError("The AI model did not return valid JSON.") from exc
        return result if isinstance(result, dict) else {}

    def chat(self, messages: list[dict]) -> str:
        """Send a chat request and return the complete response text."""
        try:
            with self._client() as client:
                resp = client.post("/api/chat", json=self._payload(messages, stream=False))
                self._raise_for_response(resp)
                data = resp.json()
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise OllamaConnectionError(self._unreachable_message()) from exc
        except httpx.TimeoutException as exc:
            raise OllamaTimeoutError(
                f"The AI model took longer than {self.timeout:.0f} seconds to respond. "
                "The first request after starting Ollama can be slow while the model loads - please try again."
            ) from exc
        except httpx.ConnectError as exc:
            raise OllamaConnectionError(self._unreachable_message()) from exc
        except httpx.HTTPError as exc:
            raise OllamaError(f"Communication with Ollama failed: {exc.__class__.__name__}") from exc
        except ValueError as exc:
            raise OllamaError("Ollama returned an unexpected (non-JSON) response.") from exc
        if "error" in data:
            raise OllamaError(f"Ollama error: {data['error']}")
        return (data.get("message") or {}).get("content", "")

    def chat_stream(self, messages: list[dict]) -> Iterator[str]:
        """Yield response text chunks as Ollama generates them."""
        try:
            with self._client() as client:
                with client.stream("POST", "/api/chat", json=self._payload(messages, stream=True)) as resp:
                    self._raise_for_response(resp)
                    for line in resp.iter_lines():
                        if not line.strip():
                            continue
                        try:
                            chunk = json.loads(line)
                        except json.JSONDecodeError:
                            logger.warning("Skipping malformed Ollama stream line")
                            continue
                        if "error" in chunk:
                            raise OllamaError(f"Ollama error: {chunk['error']}")
                        text = (chunk.get("message") or {}).get("content", "")
                        if text:
                            yield text
                        if chunk.get("done"):
                            break
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise OllamaConnectionError(self._unreachable_message()) from exc
        except httpx.TimeoutException as exc:
            raise OllamaTimeoutError(
                f"The AI model did not respond within {self.timeout:.0f} seconds. "
                "The first request can be slow while the model loads into memory - please try again."
            ) from exc
        except httpx.ConnectError as exc:
            raise OllamaConnectionError(self._unreachable_message()) from exc
        except httpx.HTTPError as exc:
            raise OllamaError(f"Communication with Ollama failed: {exc.__class__.__name__}") from exc
