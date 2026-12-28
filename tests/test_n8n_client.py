"""n8n HTTP client: authentication headers, retries, timeouts, validation, safe errors (mocked n8n)."""

import asyncio
import datetime as dt

import httpx
import pytest

from fake_n8n import API_KEY, WEBHOOK_SECRET, FakeN8n
from models.automation import N8nExecution, WebhookTrigger
from services.n8n_client import (N8nAuthError, N8nClient, N8nNotConfiguredError, N8nResponseError,
                                 N8nUnavailableError)


def client(handler, **kw) -> N8nClient:
    opts = {"api_key": API_KEY, "webhook_secret": WEBHOOK_SECRET, "timeout": 2, "backoff": 0}
    return N8nClient("http://n8n.test", **(opts | kw), transport=httpx.MockTransport(handler))


def payload(workflow="attendance_monitor", request_id="app-test-0001") -> WebhookTrigger:
    return WebhookTrigger(request_id=request_id, workflow=workflow, triggered_by="Tester", data_mode="demo",
                          environment="development", sent_at=dt.datetime(2026, 12, 28, 9, 0))


def run(coro):
    return asyncio.run(coro)


def test_health_and_api_key_header():
    fake = FakeN8n()
    c = client(fake)
    assert run(c.health()).status == "ok"
    wfs = run(c.list_workflows())
    assert len(wfs) == 6 and wfs[0].name.startswith("HR Assistant - ")
    api_calls = [r for r in fake.requests if r.url.path.startswith("/api/v1")]
    assert api_calls and all(r.headers["X-N8N-API-KEY"] == API_KEY for r in api_calls)
    assert "X-HR-Webhook-Secret" not in api_calls[0].headers


def test_webhook_sends_secret_request_id_and_no_api_key():
    fake = FakeN8n()
    ack = run(client(fake).trigger("hr-assistant-attendance-monitor", payload()))
    assert ack.message == "Workflow was started"
    req = fake.requests[-1]
    assert req.headers["X-HR-Webhook-Secret"] == WEBHOOK_SECRET
    assert req.headers["X-Request-Id"] == req.headers["Idempotency-Key"] == "app-test-0001"
    assert "X-N8N-API-KEY" not in req.headers


@pytest.mark.parametrize("kind", ["api", "webhook"])
def test_authentication_failure_is_reported_without_secrets(kind):
    c = client(FakeN8n(), api_key="wrong-key-123", webhook_secret="wrong-secret-123")
    with pytest.raises(N8nAuthError) as exc:
        run(c.list_workflows() if kind == "api" else c.trigger("hr-assistant-attendance-monitor", payload()))
    assert "wrong-key-123" not in str(exc.value) and "wrong-secret-123" not in str(exc.value)


def test_missing_configuration_sends_nothing():
    fake = FakeN8n()
    c = client(fake, api_key=None, webhook_secret=None)
    with pytest.raises(N8nNotConfiguredError):
        run(c.list_workflows())
    with pytest.raises(N8nNotConfiguredError):
        run(c.trigger("hr-assistant-attendance-monitor", payload()))
    assert fake.requests == []


def test_unregistered_webhook_is_explained():
    with pytest.raises(N8nResponseError, match="not registered"):
        run(client(FakeN8n()).trigger("hr-assistant-unknown", payload()))


def test_retries_transient_failures_with_the_same_request_id():
    fake = FakeN8n(fail_first=2)
    run(client(fake, retries=2).trigger("hr-assistant-attendance-monitor", payload()))
    hooks = [r for r in fake.requests if r.url.path.startswith("/webhook/")]
    assert len(hooks) == 3 and {r.headers["X-Request-Id"] for r in hooks} == {"app-test-0001"}
    assert len(fake.webhooks) == 1


def test_gives_up_after_retries():
    fake = FakeN8n(fail_first=10)
    with pytest.raises(N8nUnavailableError, match="busy"):
        run(client(fake, retries=1).health())
    assert len(fake.requests) == 2


def test_connection_refused_is_unavailable():
    with pytest.raises(N8nUnavailableError, match="not reachable"):
        run(client(FakeN8n(down=True), retries=1).health())


def test_timeout_is_unavailable():
    attempts = []

    def slow(request):
        attempts.append(1)
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(N8nUnavailableError, match="did not answer within 2 seconds"):
        run(client(slow, retries=1).health())
    assert len(attempts) == 2


@pytest.mark.parametrize("response", [
    httpx.Response(200, text="<html>not json</html>"),
    httpx.Response(200, json={"unexpected": True}),
    httpx.Response(200, json={"data": [{"name": "no id"}]}),
])
def test_invalid_responses_are_rejected(response):
    c = client(lambda request: response)
    with pytest.raises(N8nResponseError, match="does not understand"):
        run(c.health() if "status" not in response.text else c.list_workflows())
    with pytest.raises(N8nResponseError):
        run(c.list_workflows())


def test_workflow_pages_are_followed():
    pages = {None: {"data": [{"id": "1", "name": "A"}], "nextCursor": "c2"},
             "c2": {"data": [{"id": 2, "name": "B", "active": True}], "nextCursor": None}}

    def handler(request):
        return httpx.Response(200, json=pages[request.url.params.get("cursor")])

    names = [w.name for w in run(client(handler).list_workflows())]
    assert names == ["A", "B"]


@pytest.mark.parametrize("status,finished,expected", [
    ("success", True, "success"), ("error", True, "failed"), ("crashed", True, "failed"),
    ("running", False, "running"), ("waiting", False, "running"), (None, True, "success"),
])
def test_execution_status_mapping(status, finished, expected):
    ex = N8nExecution.model_validate({"id": 5, "workflowId": "wf1", "status": status, "finished": finished,
                                      "startedAt": "2026-12-28T04:30:00.000Z"})
    assert ex.run_status == expected and ex.id == "5"
