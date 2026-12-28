"""A fake n8n for tests (httpx.MockTransport): /healthz, public API (workflows, executions) and webhooks."""

from __future__ import annotations

import json

import httpx

from services import automation_catalog as catalog

API_KEY = "test-n8n-api-key-0123456789"
WEBHOOK_SECRET = "test-webhook-secret-0123456789"


class FakeN8n:
    def __init__(self, *, imported=None, inactive=(), executions=None, fail_first: int = 0, down: bool = False,
                 ping_reaches_app: bool = True):
        self.requests: list[httpx.Request] = []
        self.webhooks: list[dict] = []
        self.fail_first = fail_first
        self.down = down
        self.ping_reaches_app = ping_reaches_app
        keys = imported if imported is not None else [w.key for w in catalog.WORKFLOWS]
        self.workflows = [{"id": f"wf{i}", "name": catalog.WORKFLOW_BY_KEY[k].n8n_name,
                           "active": k not in inactive, "createdAt": "2026-12-01T08:00:00.000Z",
                           "updatedAt": "2026-12-01T08:00:00.000Z", "tags": []} for i, k in enumerate(keys, 1)]
        self.executions = executions or []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.down:
            raise httpx.ConnectError("refused", request=request)
        if self.fail_first > 0:
            self.fail_first -= 1
            return httpx.Response(503)
        path = request.url.path
        if path == "/healthz":
            return httpx.Response(200, json={"status": "ok"})
        if path.startswith("/api/v1/"):
            if request.headers.get("X-N8N-API-KEY") != API_KEY:
                return httpx.Response(401, json={"message": "unauthorized"})
            if path == "/api/v1/workflows":
                return httpx.Response(200, json={"data": self.workflows, "nextCursor": None})
            if path == "/api/v1/executions":
                return httpx.Response(200, json={"data": self.executions, "nextCursor": None})
        if path.startswith("/webhook/"):
            if request.headers.get("X-HR-Webhook-Secret") != WEBHOOK_SECRET:
                return httpx.Response(403, json={"message": "Authorization data is wrong!"})
            hook = path.removeprefix("/webhook/")
            known = {w.webhook_path for w in catalog.WORKFLOWS}
            if hook not in known:
                return httpx.Response(404, json={"message": "webhook not registered"})
            body = json.loads(request.content)
            self.webhooks.append({"path": hook, "body": body, "request_id": request.headers.get("X-Request-Id")})
            if hook == catalog.WORKFLOW_BY_KEY["connectivity_check"].webhook_path:
                return httpx.Response(200, json={"ok": True, "request_id": body["request_id"],
                                                 "n8n_to_app": self.ping_reaches_app})
            return httpx.Response(200, json={"message": "Workflow was started"})
        return httpx.Response(404)
