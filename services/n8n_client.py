"""HTTP client for a self-hosted n8n instance (async HTTPX).

* Public API (``/api/v1``) with the ``X-N8N-API-KEY`` header: workflow list and execution history.
* Webhooks (``/webhook/<path>``) with the ``X-HR-Webhook-Secret`` header (an n8n "Header Auth" credential)
  and ``X-Request-Id`` / ``Idempotency-Key``: the same id is sent again on a retry, and the workflow's first
  step refuses an id it has already seen, so a retried trigger never runs a workflow twice.
* Retries only temporary failures (connection refused, timeouts, HTTP 429/502/503/504), with a short backoff.
* Every response is validated with Pydantic. Error messages are safe to show and never contain secrets.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from models.automation import (N8nExecution, N8nExecutionList, N8nHealth, N8nWorkflow, N8nWorkflowList,
                               PingResponse, WebhookAck, WebhookTrigger)

logger = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)

TRANSIENT_STATUS = {429, 502, 503, 504}
USER_AGENT = "HR-AI-Assistant-Automation/1.0"
WEBHOOK_SECRET_HEADER = "X-HR-Webhook-Secret"


class N8nError(Exception):
    """User-safe n8n integration error."""


class N8nNotConfiguredError(N8nError):
    pass


class N8nUnavailableError(N8nError):
    """n8n could not be reached (not running, wrong address, timeout)."""


class N8nAuthError(N8nError):
    pass


class N8nResponseError(N8nError):
    pass


class N8nClient:
    def __init__(self, base_url: str, *, api_key: str | None = None, webhook_secret: str | None = None,
                 timeout: float = 10.0, retries: int = 2, backoff: float = 0.5,
                 transport: httpx.AsyncBaseTransport | None = None):
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._webhook_secret = webhook_secret
        self.timeout = timeout
        self.retries = max(0, retries)
        self.backoff = backoff
        self._transport = transport

    @property
    def has_api_key(self) -> bool:
        return bool(self._api_key)

    @property
    def has_webhook_secret(self) -> bool:
        return bool(self._webhook_secret)

    # ------------------------------------------------------------------------------------------ transport
    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=self.base_url, timeout=httpx.Timeout(self.timeout, connect=min(5.0, self.timeout)),
                                 transport=self._transport, headers={"User-Agent": USER_AGENT},
                                 follow_redirects=False)

    def _headers(self, kind: str, request_id: str | None) -> dict[str, str]:
        headers = {"Accept": "application/json"}
        if kind == "api":
            if not self._api_key:
                raise N8nNotConfiguredError("N8N_API_KEY is not set, so workflow details and the execution history "
                                            "cannot be read from n8n.")
            headers["X-N8N-API-KEY"] = self._api_key
        elif kind == "webhook":
            if not self._webhook_secret:
                raise N8nNotConfiguredError("N8N_WEBHOOK_SECRET is not set, so workflows cannot be triggered.")
            headers[WEBHOOK_SECRET_HEADER] = self._webhook_secret
        if request_id:
            headers["X-Request-Id"] = request_id
            headers["Idempotency-Key"] = request_id
        return headers

    async def _request(self, method: str, path: str, *, kind: str = "plain", json: Any = None,
                       params: dict | None = None, request_id: str | None = None) -> httpx.Response:
        headers = self._headers(kind, request_id)
        last: Exception | None = None
        async with self._client() as client:
            for attempt in range(self.retries + 1):
                if attempt:
                    await asyncio.sleep(self.backoff * (2 ** (attempt - 1)))
                try:
                    resp = await client.request(method, path, headers=headers, json=json, params=params)
                except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
                    last = N8nUnavailableError(f"n8n is not reachable at {self.base_url}. Is it running?")
                    logger.info("n8n %s %s: %s (attempt %d)", method, path, type(exc).__name__, attempt + 1)
                    continue
                except httpx.TimeoutException:
                    last = N8nUnavailableError(f"n8n did not answer within {self.timeout:g} seconds.")
                    logger.info("n8n %s %s timed out (attempt %d)", method, path, attempt + 1)
                    continue
                except httpx.HTTPError as exc:
                    raise N8nUnavailableError(f"Could not talk to n8n ({type(exc).__name__}).") from exc
                if resp.status_code in TRANSIENT_STATUS and attempt < self.retries:
                    wait = resp.headers.get("Retry-After", "")
                    if wait.isdigit():
                        await asyncio.sleep(min(int(wait), 5))
                    last = N8nUnavailableError(f"n8n is busy (HTTP {resp.status_code}).")
                    continue
                return resp
        assert last is not None
        raise last

    @staticmethod
    def _check(resp: httpx.Response, kind: str) -> None:
        code = resp.status_code
        if code in (401, 403):
            raise N8nAuthError("n8n refused the API key (N8N_API_KEY)." if kind == "api" else
                               "n8n refused the webhook secret (N8N_WEBHOOK_SECRET does not match the workflow's "
                               "Header Auth credential).")
        if code == 404 and kind == "webhook":
            raise N8nResponseError("The workflow's webhook is not registered in n8n. Import the workflow and "
                                   "activate it (see automation/README.md).")
        if code in TRANSIENT_STATUS:
            raise N8nUnavailableError(f"n8n is busy or unavailable (HTTP {code}).")
        if code >= 400:
            raise N8nResponseError(f"n8n answered HTTP {code}.")

    @staticmethod
    def _parse(resp: httpx.Response, model: type[T]) -> T:
        try:
            return model.model_validate(resp.json())
        except (ValueError, ValidationError) as exc:
            logger.warning("Unexpected n8n response for %s: %s", resp.request.url.path, type(exc).__name__)
            raise N8nResponseError("n8n returned a response the app does not understand.") from exc

    # ------------------------------------------------------------------------------------------ operations
    async def health(self) -> N8nHealth:
        resp = await self._request("GET", "/healthz")
        self._check(resp, "plain")
        return self._parse(resp, N8nHealth)

    async def list_workflows(self, limit: int = 250) -> list[N8nWorkflow]:
        out: list[N8nWorkflow] = []
        cursor = None
        for _ in range(10):
            params = {"limit": min(limit, 250)} | ({"cursor": cursor} if cursor else {})
            resp = await self._request("GET", "/api/v1/workflows", kind="api", params=params)
            self._check(resp, "api")
            page = self._parse(resp, N8nWorkflowList)
            out.extend(page.data)
            cursor = page.next_cursor
            if not cursor or len(out) >= limit:
                break
        return out[:limit]

    async def list_executions(self, limit: int = 100, workflow_id: str | None = None) -> list[N8nExecution]:
        params: dict = {"limit": min(limit, 250), "includeData": "false"}
        if workflow_id:
            params["workflowId"] = workflow_id
        resp = await self._request("GET", "/api/v1/executions", kind="api", params=params)
        self._check(resp, "api")
        return self._parse(resp, N8nExecutionList).data

    async def trigger(self, path: str, payload: WebhookTrigger) -> WebhookAck:
        resp = await self._request("POST", f"/webhook/{path}", kind="webhook",
                                   json=payload.model_dump(mode="json"), request_id=payload.request_id)
        self._check(resp, "webhook")
        if not resp.content:
            return WebhookAck(message="Workflow was started")
        return self._parse(resp, WebhookAck)

    async def ping(self, path: str, payload: WebhookTrigger) -> PingResponse:
        resp = await self._request("POST", f"/webhook/{path}", kind="webhook",
                                   json=payload.model_dump(mode="json"), request_id=payload.request_id)
        self._check(resp, "webhook")
        return self._parse(resp, PingResponse)
