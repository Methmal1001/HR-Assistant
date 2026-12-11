"""Ollama client tests using a mocked HTTP transport (no real Ollama needed)."""

import json

import httpx
import pytest

from services.ollama_service import (
    OllamaConnectionError, OllamaModelNotFoundError, OllamaService, OllamaTimeoutError, model_matches,
)

TAGS = {"models": [{"name": "llama3.1:8b"}, {"name": "qwen2.5:3b"}]}


def make(handler, model="llama3.1:8b"):
    return OllamaService(base_url="http://ollama.test", model=model, timeout=5,
                         transport=httpx.MockTransport(handler))


def ok_handler(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/api/tags":
        return httpx.Response(200, json=TAGS)
    if request.url.path == "/api/version":
        return httpx.Response(200, json={"version": "0.40.0"})
    if request.url.path == "/api/chat":
        body = json.loads(request.content)
        assert body["model"] == "llama3.1:8b"
        if body["stream"]:
            lines = [json.dumps({"message": {"content": c}, "done": False}) for c in ("Hello", " HR", " team")]
            lines.append(json.dumps({"message": {"content": ""}, "done": True}))
            return httpx.Response(200, content="\n".join(lines).encode())
        return httpx.Response(200, json={"message": {"role": "assistant", "content": "Hi there"}, "done": True})
    return httpx.Response(404)


def test_model_matching():
    assert model_matches("llama3.1:8b", "llama3.1:8b")
    assert model_matches("llama3.1", "llama3.1:latest")
    assert not model_matches("llama3.1:8b", "llama3.1:70b")


def test_status_ready():
    status = make(ok_handler).check_status()
    assert status.running and status.model_available and status.ready
    assert status.version == "0.40.0"
    assert "llama3.1:8b" in status.available_models


def test_status_model_missing():
    status = make(ok_handler, model="mistral:7b").check_status()
    assert status.running and not status.model_available and not status.ready
    assert "ollama pull mistral:7b" in status.message


def test_status_when_ollama_down():
    def down(request):
        raise httpx.ConnectError("refused", request=request)
    status = make(down).check_status()
    assert not status.running and not status.ready
    assert "Cannot connect to Ollama" in status.message


def test_chat_and_stream():
    svc = make(ok_handler)
    assert svc.chat([{"role": "user", "content": "hi"}]) == "Hi there"
    assert "".join(svc.chat_stream([{"role": "user", "content": "hi"}])) == "Hello HR team"


def test_chat_model_not_found():
    svc = make(lambda r: httpx.Response(404, json={"error": "model 'x' not found"}))
    with pytest.raises(OllamaModelNotFoundError):
        svc.chat([{"role": "user", "content": "hi"}])
    with pytest.raises(OllamaModelNotFoundError):
        list(svc.chat_stream([{"role": "user", "content": "hi"}]))


def test_chat_timeout_and_connection_errors():
    def timeout(request):
        raise httpx.ReadTimeout("slow", request=request)

    def refused(request):
        raise httpx.ConnectError("refused", request=request)

    with pytest.raises(OllamaTimeoutError):
        make(timeout).chat([{"role": "user", "content": "hi"}])
    with pytest.raises(OllamaConnectionError):
        list(make(refused).chat_stream([{"role": "user", "content": "hi"}]))


def test_real_unreachable_port_is_handled():
    svc = OllamaService(base_url="http://127.0.0.1:9", timeout=2)
    assert not svc.check_status().running
    with pytest.raises(OllamaConnectionError):
        svc.chat([{"role": "user", "content": "hi"}])
