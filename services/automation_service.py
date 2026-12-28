"""Workflow automation for the app (Python -> n8n): connection status, workflows, execution history and
authorised manual runs. The page in ``frontend/workflow_automation.py`` only talks to this service.

* Optional: with N8N_ENABLED=false, or n8n not running, everything else in the app works as before and this
  service only reports the state.
* Manual runs check the user's HR role against the workflow (``WorkflowDef.manual_roles``) before anything is
  sent, and send no employee data - only the workflow, the requested option and who started it.
* The execution history is the local run log (written by the app and by n8n through the automation API), plus
  n8n executions that never reported back (read with N8N_API_KEY).
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

from config.settings import Settings
from models.automation import N8nExecution, N8nWorkflow, PingResponse, WebhookTrigger, WorkflowRun
from repositories.automation_repository import AutomationRepository
from services import automation_catalog as catalog
from services.automation_catalog import WorkflowDef
from services.n8n_client import N8nClient, N8nError, N8nNotConfiguredError

logger = logging.getLogger(__name__)

STALE_AFTER = dt.timedelta(minutes=30)  # a queued run n8n never started is shown as failed
LAST_OK_KEY = "n8n_last_success"
LAST_ERROR_KEY = "n8n_last_error"


class AutomationError(Exception):
    """User-safe error (not enabled, not allowed, n8n refused...)."""


class AutomationPermissionError(AutomationError):
    pass


@dataclass
class ConnectionStatus:
    enabled: bool
    base_url: str
    environment: str
    reachable: bool = False
    api_key_ok: bool | None = None  # None: no API key configured
    webhook_secret_set: bool = False
    message: str = ""
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    last_success: dt.datetime | None = None
    checked_at: dt.datetime | None = None

    @property
    def label(self) -> str:
        if not self.enabled:
            return "Disabled"
        if not self.reachable:
            return "Offline"
        return "Connected" if self.api_key_ok is not False else "Connected (API key refused)"


@dataclass
class WorkflowView:
    definition: WorkflowDef
    n8n: N8nWorkflow | None
    last_run: WorkflowRun | None
    next_run: dt.datetime | None
    next_schedule: catalog.Schedule | None
    known: bool  # False when n8n's workflow list could not be read

    @property
    def active(self) -> bool | None:
        if self.n8n is None:
            return None if not self.known else False
        return self.n8n.active

    @property
    def status_label(self) -> str:
        if not self.known:
            return "Unknown"
        if self.n8n is None:
            return "Not imported"
        return "Active" if self.n8n.active else "Inactive"


@dataclass
class AutomationSnapshot:
    status: ConnectionStatus
    workflows: list[WorkflowView]
    runs: list[WorkflowRun]
    taken_at: dt.datetime

    def view(self, key: str) -> WorkflowView | None:
        return next((w for w in self.workflows if w.definition.key == key), None)


def _run_async(coro):
    """Run a coroutine from Streamlit's script thread (no event loop there)."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    import concurrent.futures

    with concurrent.futures.ThreadPoolExecutor(1) as pool:  # pragma: no cover - only inside a running loop
        return pool.submit(asyncio.run, coro).result()


def clean_text(text: str | None, limit: int = 300) -> str:
    """Errors shown in the history: no e-mail addresses, no long tokens, short."""
    text = re.sub(r"[^@\s]+@[^@\s]+\.[A-Za-z]{2,}", "[e-mail]", text or "")
    text = re.sub(r"\b[A-Za-z0-9_\-]{32,}\b", "[hidden]", text)
    return text.strip()[:limit]


class AutomationService:
    def __init__(self, settings: Settings, repo: AutomationRepository, client: N8nClient | None = None,
                 clock=catalog.now):
        self.settings = settings
        self.repo = repo
        self.clock = clock
        if client is None and settings.n8n_enabled:
            client = N8nClient(settings.n8n_base_url,
                               api_key=settings.n8n_api_key.get_secret_value() if settings.n8n_api_key else None,
                               webhook_secret=(settings.n8n_webhook_secret.get_secret_value()
                                               if settings.n8n_webhook_secret else None),
                               timeout=settings.n8n_request_timeout)
        self.client = client if settings.n8n_enabled else None

    @property
    def enabled(self) -> bool:
        return self.client is not None

    @property
    def data_mode(self) -> str:
        return self.settings.data_mode

    def workflows(self, include_system: bool = True) -> list[WorkflowDef]:
        return [w for w in catalog.WORKFLOWS if include_system or not w.system]

    # ------------------------------------------------------------------------------------------ snapshot
    def _base_status(self) -> ConnectionStatus:
        s = self.settings
        status = ConnectionStatus(enabled=self.enabled, base_url=s.n8n_base_url, environment=s.n8n_environment,
                                  webhook_secret_set=s.n8n_webhook_secret is not None,
                                  last_success=_parse_dt(self.repo.get_value(LAST_OK_KEY)),
                                  checked_at=self.clock())
        if s.n8n_environment == "production" and s.n8n_base_url.startswith("http://") and \
                not re.match(r"^http://(localhost|127\.0\.0\.1)(:|/|$)", s.n8n_base_url):
            status.warnings.append("Production setting: use https for N8N_BASE_URL.")
        if s.n8n_webhook_secret is None:
            status.warnings.append("N8N_WEBHOOK_SECRET is not set - manual runs are not possible.")
        elif len(s.n8n_webhook_secret.get_secret_value()) < 24:
            status.warnings.append("N8N_WEBHOOK_SECRET is short; use at least 24 random characters.")
        if s.n8n_api_key is None:
            status.warnings.append("N8N_API_KEY is not set - workflow status and n8n's own execution list are "
                                   "not available (the app's run log still works).")
        return status

    async def _gather(self):
        client = self.client
        tasks = [client.health()]
        if client.has_api_key:
            tasks += [client.list_workflows(), client.list_executions(limit=100)]
        return await asyncio.gather(*tasks, return_exceptions=True)

    def snapshot(self) -> AutomationSnapshot:
        """Everything the page shows, in one go (n8n calls run concurrently)."""
        status = self._base_status()
        n8n_workflows: list[N8nWorkflow] | None = None
        executions: list[N8nExecution] = []
        if not self.enabled:
            status.message = "Workflow automation is turned off (N8N_ENABLED=false). The rest of the app is unaffected."
        else:
            results = _run_async(self._gather())
            health = results[0]
            if isinstance(health, Exception):
                status.errors.append(str(health) if isinstance(health, N8nError) else "n8n health check failed.")
            else:
                status.reachable = health.status == "ok"
            if len(results) > 1:
                wf, ex = results[1], results[2]
                if isinstance(wf, Exception):
                    status.api_key_ok = False if "API key" in str(wf) else None
                    status.errors.append(str(wf) if isinstance(wf, N8nError) else "Could not read the workflows.")
                else:
                    status.api_key_ok, n8n_workflows = True, wf
                if not isinstance(ex, Exception):
                    executions = ex
            if status.reachable:
                self.repo.set_value(LAST_OK_KEY, self.clock().isoformat())
                status.last_success = self.clock()
                status.message = f"n8n is running at {self.settings.n8n_base_url}."
            else:
                self.repo.set_value(LAST_ERROR_KEY, "; ".join(status.errors)[:500])
                status.message = "n8n is not reachable. Scheduled workflows run inside n8n and will catch up when it is back."
        runs = self._runs(n8n_workflows, executions)
        return AutomationSnapshot(status, self._views(n8n_workflows, runs), runs, self.clock())

    def _runs(self, n8n_workflows, executions) -> list[WorkflowRun]:
        now = self.clock()
        runs = []
        for r in self.repo.list_runs():
            if r.status == "queued" and now - r.started_at > STALE_AFTER:
                r = r.model_copy(update={"status": "failed", "error": "n8n did not start the workflow (no response "
                                                                      "within 30 minutes)."})
            runs.append(r)
        known_ids = {r.n8n_execution_id for r in runs if r.n8n_execution_id}
        by_id = {w.id: catalog.WORKFLOW_BY_NAME.get(w.name) for w in n8n_workflows or []}
        for ex in executions:
            wf = by_id.get(ex.workflow_id or "")
            if wf is None or ex.id in known_ids or ex.started_at is None:
                continue
            runs.append(WorkflowRun(
                request_id=f"n8n-{ex.id}", workflow=wf.key, trigger={"trigger": "schedule", "webhook": "webhook"}.get(
                    ex.mode or "", ex.mode or "n8n"), status=ex.run_status, data_mode=self.data_mode,
                n8n_execution_id=ex.id, started_at=ex.started_at.astimezone(catalog.TZ),
                finished_at=ex.stopped_at.astimezone(catalog.TZ) if ex.stopped_at else None,
                summary="Known only from n8n - the workflow did not report a result to the app.",
                error="See the execution in n8n." if ex.run_status == "failed" else None, source="n8n"))
        return sorted(runs, key=lambda r: r.started_at, reverse=True)

    def _views(self, n8n_workflows, runs) -> list[WorkflowView]:
        by_name = {w.name: w for w in n8n_workflows or []}
        views = []
        for wf in catalog.WORKFLOWS:
            last = next((r for r in runs if r.workflow == wf.key), None)
            nxt = catalog.next_scheduled(wf, self.clock())
            views.append(WorkflowView(wf, by_name.get(wf.n8n_name), last, nxt[0] if nxt else None,
                                      nxt[1] if nxt else None, known=n8n_workflows is not None))
        return views

    # ------------------------------------------------------------------------------------------ history
    @staticmethod
    def history_frame(runs: list[WorkflowRun]) -> pd.DataFrame:
        rows = [{
            "Workflow": catalog.WORKFLOW_BY_KEY[r.workflow].title if r.workflow in catalog.WORKFLOW_BY_KEY else r.workflow,
            "workflow_key": r.workflow,
            "Execution ID": r.n8n_execution_id or "-",
            "Request ID": r.request_id,
            "Started": r.started_at.astimezone(catalog.TZ).replace(tzinfo=None),
            "Status": r.status.capitalize(),
            "Duration (s)": round(r.duration_seconds, 1) if r.duration_seconds is not None else None,
            "Trigger": r.trigger.capitalize(),
            "Started by": r.triggered_by or ("n8n schedule" if r.trigger == "schedule" else "-"),
            "Result": r.summary,
            "Error": clean_text(r.error) if r.error else "",
        } for r in runs]
        cols = ["Workflow", "workflow_key", "Execution ID", "Request ID", "Started", "Status", "Duration (s)",
                "Trigger", "Started by", "Result", "Error"]
        return pd.DataFrame(rows, columns=cols)

    @staticmethod
    def filter_history(df: pd.DataFrame, workflows: list[str] | None = None, statuses: list[str] | None = None,
                       start: dt.date | None = None, end: dt.date | None = None) -> pd.DataFrame:
        if workflows:
            df = df[df["workflow_key"].isin(workflows)]
        if statuses:
            df = df[df["Status"].isin(statuses)]
        if start:
            df = df[df["Started"] >= pd.Timestamp(start)]
        if end:
            df = df[df["Started"] < pd.Timestamp(end) + pd.Timedelta(days=1)]
        return df.reset_index(drop=True)

    @staticmethod
    def kpis(snapshot: AutomationSnapshot) -> dict:
        hr = [w for w in snapshot.workflows if not w.definition.system]
        known = all(w.known for w in hr)
        runs = [r for r in snapshot.runs if not catalog.WORKFLOW_BY_KEY.get(r.workflow, None) or
                not catalog.WORKFLOW_BY_KEY[r.workflow].system]
        return {
            "total": len(hr),
            "active": sum(1 for w in hr if w.active) if known else None,
            "inactive": sum(1 for w in hr if w.active is False) if known else None,
            "success": sum(1 for r in runs if r.status == "success"),
            "failed": sum(1 for r in runs if r.status == "failed"),
            "last": runs[0] if runs else None,
        }

    # ------------------------------------------------------------------------------------------ actions
    def _payload(self, wf: WorkflowDef, user_label: str, params: dict, trigger: str = "manual") -> WebhookTrigger:
        return WebhookTrigger(request_id=f"app-{wf.key}-{uuid.uuid4().hex[:16]}", workflow=wf.key, trigger=trigger,
                              triggered_by=user_label[:80], data_mode=self.data_mode,
                              environment=self.settings.n8n_environment, params=params, sent_at=self.clock())

    def trigger(self, key: str, user_label: str, roles: list[str] | None, params: dict | None = None) -> WorkflowRun:
        """Start a workflow for an authorised HR user. roles=None means demo mode without login."""
        wf = catalog.WORKFLOW_BY_KEY.get(key)
        if wf is None or wf.system or not wf.webhook:
            raise AutomationError("This workflow cannot be started from the app.")
        if not self.enabled:
            raise AutomationError("Workflow automation is turned off (N8N_ENABLED=false).")
        if not wf.can_run(roles):
            raise AutomationPermissionError(f"Your role cannot run '{wf.title}'. Allowed: {', '.join(wf.manual_roles)}.")
        params = dict(params or {})
        if wf.manual_option:
            allowed = {v for v, _ in wf.manual_option.options}
            value = params.get(wf.manual_option.name, next(iter(allowed)))
            if value not in allowed:
                raise AutomationError("Invalid option for this workflow.")
            params = {wf.manual_option.name: value}
        elif wf.event_driven:
            params = {"mode": "scan"}  # the app never invents events - it asks the workflow to look for new ones
        else:
            params = {}
        payload = self._payload(wf, user_label, params)
        run = WorkflowRun(request_id=payload.request_id, workflow=wf.key, trigger="manual", status="queued",
                          data_mode=self.data_mode, triggered_by=user_label[:80], started_at=self.clock(),
                          summary="Sent to n8n - waiting for the result.")
        self.repo.queue_run(run)
        try:
            _run_async(self.client.trigger(wf.webhook_path, payload))
        except N8nError as exc:
            self.repo.fail_run(run.request_id, clean_text(str(exc)), self.clock())
            raise AutomationError(str(exc)) from exc
        logger.info("Workflow %s triggered by %s (%s)", wf.key, user_label, payload.request_id)
        return run

    def test_webhook(self, user_label: str) -> tuple[PingResponse, float]:
        """Round trip: app -> n8n webhook -> automation API -> n8n -> app. Returns (answer, seconds)."""
        if not self.enabled:
            raise AutomationError("Workflow automation is turned off (N8N_ENABLED=false).")
        wf = catalog.WORKFLOW_BY_KEY["connectivity_check"]
        payload = self._payload(wf, user_label, {}, trigger="test")
        started = self.clock()
        try:
            answer = _run_async(self.client.ping(wf.webhook_path, payload))
        except N8nError as exc:
            raise AutomationError(str(exc)) from exc
        return answer, (self.clock() - started).total_seconds()

    # ------------------------------------------------------------------------------------------ onboarding
    def onboarding_tasks(self, pending_only: bool = False):
        return self.repo.tasks(pending_only=pending_only)

    def set_task_done(self, task_id: int, done: bool, user_label: str, roles: list[str] | None) -> None:
        if not catalog.WORKFLOW_BY_KEY["onboarding"].can_run(roles):
            raise AutomationPermissionError("Your role cannot update onboarding tasks.")
        if not self.repo.set_task_done(task_id, done, user_label[:80], self.clock()):
            raise AutomationError("The task was not found.")

    # ------------------------------------------------------------------------------------------ reports
    def report_dir(self) -> Path:
        """Folder where the attendance-report workflow saves its Excel files (per data mode)."""
        return self.settings.export_dir / "automation" / self.settings.data_mode

    def report_files(self, limit: int = 30) -> list[dict]:
        """Recent generated reports, newest first: name, size (bytes), modified time and full path."""
        directory = self.report_dir()
        if not directory.is_dir():
            return []
        files = [p for p in directory.iterdir() if p.is_file() and p.suffix.lower() == ".xlsx"]
        files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
        out = []
        for p in files[:limit]:
            stat = p.stat()
            out.append({"name": p.name, "size": stat.st_size,
                        "modified": dt.datetime.fromtimestamp(stat.st_mtime, tz=catalog.TZ), "path": p})
        return out


def _parse_dt(value: str | None) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat(value) if value else None
    except ValueError:
        return None


def build_automation(settings: Settings) -> AutomationService:
    return AutomationService(settings, AutomationRepository(settings.automation_state_dir, settings.data_mode))


__all__ = ["AutomationService", "AutomationSnapshot", "AutomationError", "AutomationPermissionError",
           "ConnectionStatus", "WorkflowView", "build_automation", "N8nNotConfiguredError"]
