"""Builds the importable n8n workflow files in automation/n8n/workflows/ from the workflow catalog
(services/automation_catalog.py), so the schedules, webhook paths and names always match the app.

    .venv\\Scripts\\python.exe automation\\build_workflows.py

Every workflow follows the same safe pattern:
  trigger (schedule / authenticated webhook) -> Prepare run -> Register run (duplicate check)
  -> ask the HR Assistant automation API -> e-mail -> Record result
  and on any failure: Describe failure -> Record failure (-> release events) -> Stop and Error.

No secrets are written to these files: they reference n8n credentials by name/id
("HR Assistant Automation API", "HR Assistant Webhook Secret", "HR Assistant SMTP"). Environment-specific
values come from n8n environment variables (HR_ASSISTANT_API_URL, HR_ASSISTANT_DATA_MODE, HR_NOTIFY_FROM).
"""

from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from services import automation_catalog as catalog  # noqa: E402

OUT = ROOT / "automation" / "n8n" / "workflows"
API = "={{ $env.HR_ASSISTANT_API_URL }}/api/automation"
API_CRED = {"httpHeaderAuth": {"id": "hrAsstApiToken01", "name": "HR Assistant Automation API"}}
HOOK_CRED = {"httpHeaderAuth": {"id": "hrAsstWebhook001", "name": "HR Assistant Webhook Secret"}}
SMTP_CRED = {"smtp": {"id": "hrAsstSmtpMail01", "name": "HR Assistant SMTP"}}
WORKFLOW_IDS = {"attendance_monitor": "hrAsstWfAttMon01", "attendance_report": "hrAsstWfAttRep01",
                "leave_notifications": "hrAsstWfLeave001", "onboarding": "hrAsstWfOnboard1",
                "hr_summary": "hrAsstWfSummary1", "connectivity_check": "hrAsstWfConnChk1"}
# endpoint, the node name, allowed manual/schedule params, event fields (event-driven workflows)
SPEC = {
    "attendance_monitor": ("/attendance/monitor", "Get attendance check", [], []),
    "attendance_report": ("/reports/attendance", "Generate report", ["period", "days_back"], []),
    "leave_notifications": ("/leave/notifications", "Prepare leave notifications", ["mode"],
                            ["event_type", "leave_id", "occurred_at", "source"]),
    "onboarding": ("/onboarding", "Prepare onboarding", ["mode"], ["event_type", "employee_id", "start_date", "source"]),
    "hr_summary": ("/summary", "Calculate HR summary", ["kind", "explain", "days_back"], []),
}
SETTINGS = {
    "executionOrder": "v1",
    "timezone": catalog.TIMEZONE_NAME,
    # successful executions contain e-mail texts with employee names: n8n does not keep them
    # (the app's run log records the result). Failed executions are kept for troubleshooting.
    "saveDataSuccessExecution": "none",
    "saveDataErrorExecution": "all",
    "saveManualExecutions": False,
    "callerPolicy": "workflowsFromSameOwner",
}


def _uid(*parts: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, "hr-assistant/" + "/".join(parts)))


class Flow:
    def __init__(self, wf: catalog.WorkflowDef):
        self.wf = wf
        self.nodes: list[dict] = []
        self.connections: dict[str, dict] = {}

    def add(self, name: str, type_: str, version: float, params: dict, pos: tuple[int, int], **extra) -> str:
        node = {"parameters": params, "id": _uid(self.wf.key, name), "name": name, "type": type_,
                "typeVersion": version, "position": list(pos), **extra}
        self.nodes.append(node)
        return name

    def link(self, src: str, dst: str, output: int = 0) -> None:
        outs = self.connections.setdefault(src, {"main": []})["main"]
        while len(outs) <= output:
            outs.append([])
        outs[output].append({"node": dst, "type": "main", "index": 0})

    def export(self) -> dict:
        return {"id": WORKFLOW_IDS[self.wf.key], "name": self.wf.n8n_name, "nodes": self.nodes,
                "connections": self.connections, "settings": SETTINGS, "active": False, "pinData": {},
                "meta": {"templateCredsSetupCompleted": False}}


# --------------------------------------------------------------------------------------------- nodes
def http(flow: Flow, name: str, method: str, path: str, pos, body: str | None = None, *, mode_header=True,
         timeout=30000, on_error="continueErrorOutput", file=False, url: str | None = None) -> str:
    params: dict = {"method": method, "url": url or f"{API}{path}", "authentication": "genericCredentialType",
                    "genericAuthType": "httpHeaderAuth"}
    if mode_header:
        params |= {"sendHeaders": True, "headerParameters": {"parameters": [
            {"name": "X-HR-Expected-Mode", "value": "={{ $env.HR_ASSISTANT_DATA_MODE }}"}]}}
    if body is not None:
        params |= {"sendBody": True, "specifyBody": "json", "jsonBody": body}
    options: dict = {"timeout": timeout}
    if file:
        options["response"] = {"response": {"responseFormat": "file"}}
    params["options"] = options
    return flow.add(name, "n8n-nodes-base.httpRequest", 4.2, params, pos, credentials=API_CRED, onError=on_error,
                    retryOnFail=on_error == "continueErrorOutput" and method == "GET", maxTries=3,
                    waitBetweenTries=2000)


def code(flow: Flow, name: str, js: str, pos) -> str:
    return flow.add(name, "n8n-nodes-base.code", 2, {"jsCode": js}, pos)


def if_node(flow: Flow, name: str, left: str, operator: dict, right, pos) -> str:
    return flow.add(name, "n8n-nodes-base.if", 2.2, {
        "conditions": {"options": {"caseSensitive": True, "leftValue": "", "typeValidation": "loose", "version": 2},
                       "conditions": [{"id": _uid(flow.wf.key, name, "c"), "leftValue": left, "rightValue": right,
                                       "operator": operator}],
                       "combinator": "and"},
        "looseTypeValidation": True, "options": {}}, pos)


def email(flow: Flow, name: str, pos, to: str, subject: str, text: str, attach: bool = False) -> str:
    options: dict = {"appendAttribution": False}
    if attach:
        options["attachments"] = "data"
    return flow.add(name, "n8n-nodes-base.emailSend", 2.1, {
        "fromEmail": "={{ $env.HR_NOTIFY_FROM }}", "toEmail": to, "subject": subject, "emailFormat": "text",
        "text": text, "options": options}, pos, credentials=SMTP_CRED, onError="continueErrorOutput")


def prepare_js(wf: catalog.WorkflowDef, allowed: list[str], event_fields: list[str]) -> str:
    return f"""// Turns the trigger (schedule, app webhook or event webhook) into one run description.
// Only known, non-personal fields are passed on; the HR Assistant validates them again.
const WF = '{wf.key}';
const ALLOWED_PARAMS = {json.dumps(allowed)};
const EVENT_FIELDS = {json.dumps(event_fields)};
const input = $input.first().json;
const fromWebhook = input.headers !== undefined && input.body !== undefined;
const body = fromWebhook && input.body && typeof input.body === 'object' ? input.body : {{}};
if (body.request_id !== undefined && !/^[A-Za-z0-9][A-Za-z0-9._:-]{{5,99}}$/.test(String(body.request_id))) {{
  throw new Error('Invalid request_id');
}}
if (body.workflow !== undefined && body.workflow !== WF) {{
  throw new Error(`This webhook belongs to ${{WF}}, not ${{body.workflow}}`);
}}
let trigger = 'schedule';
let requestId = `sched-${{WF}}-${{$execution.id}}`;
let dataMode = null;
let raw = fromWebhook ? body.params : input.params;
if (fromWebhook) {{
  trigger = ['manual', 'test'].includes(body.trigger) ? body.trigger : 'webhook';
  requestId = body.request_id ? String(body.request_id) : `evt-${{WF}}-${{$execution.id}}`;
  dataMode = ['demo', 'live'].includes(body.data_mode) ? body.data_mode : null;
}}
const params = {{}};
if (raw && typeof raw === 'object' && !Array.isArray(raw)) {{
  for (const k of ALLOWED_PARAMS) if (raw[k] !== undefined) params[k] = raw[k];
}}
let payload = params;
const ev = body.event && typeof body.event === 'object' ? body.event : (body.event_type ? body : null);
if (ev && EVENT_FIELDS.length) {{
  const event = {{}};
  for (const f of EVENT_FIELDS) if (ev[f] !== undefined && ev[f] !== null) event[f] = ev[f];
  payload = {{ mode: 'event', event }};
}}
return [{{ json: {{ workflow: WF, request_id: requestId, trigger, data_mode: dataMode, payload,
  n8n_execution_id: String($execution.id) }} }}];
"""


def collect_js(get_node: str) -> str:
    return f"""// One summary for the run log (counts only - no employee records).
const run = $('Prepare run').first().json;
const result = $('{get_node}').first().json;
const sent = result.message_count > 0 ? $input.all().length : 0;
const warn = (result.warnings || []).join(' ');
// The figures are calculated and recorded in the app; e-mail is optional. A completed run is a success.
const note = sent > 0 ? ` ${{sent}} e-mail(s) sent.` : '';
const status = 'success';
const summary = `${{result.summary}}${{note}}${{warn ? ' ' + warn : ''}}`.slice(0, 500);
return [{{ json: {{ request_id: run.request_id, workflow: run.workflow, status, summary,
  n8n_execution_id: run.n8n_execution_id }} }}];
"""


def failure_js(wf: catalog.WorkflowDef, get_node: str | None) -> str:
    keys = (f"try {{ keys = $('{get_node}').first().json.event_keys || []; }} catch (e) {{}}"
            if get_node else "")
    return f"""// Something failed: describe it for the run log (no employee data, short message).
const err = $input.first().json;
const detail = err.error && (err.error.message || err.error.description);
const message = String(detail || err.message || 'A workflow step failed').slice(0, 600);
let run;
try {{ run = $('Prepare run').first().json; }}
catch (e) {{ run = {{ workflow: '{wf.key}', request_id: `fail-{wf.key}-${{$execution.id}}` }}; }}
let keys = [];
{keys}
return [{{ json: {{ finish: {{ request_id: run.request_id, workflow: run.workflow || '{wf.key}', status: 'failed',
  summary: 'The workflow failed.', error: message, n8n_execution_id: String($execution.id) }}, keys, message }} }}];
"""


# --------------------------------------------------------------------------------------------- flows
def triggers(flow: Flow, target: str) -> None:
    wf = flow.wf
    y = 0
    for i, s in enumerate(wf.schedules):
        name = f"Schedule: {s.description}"[:60]
        flow.add(name, "n8n-nodes-base.scheduleTrigger", 1.2,
                 {"rule": {"interval": [{"field": "cronExpression", "expression": s.cron}]}}, (0, y))
        pname = f"Schedule {i + 1} options"
        flow.add(pname, "n8n-nodes-base.set", 3.4,
                 {"mode": "raw", "jsonOutput": json.dumps({"params": s.params}, indent=2), "options": {}}, (220, y))
        flow.link(name, pname)
        flow.link(pname, target)
        y += 160
    if wf.webhook:
        hook = flow.add("Webhook: app or event" if wf.event_driven else "Webhook: run from the app",
                        "n8n-nodes-base.webhook", 2,
                        {"httpMethod": "POST", "path": wf.webhook_path, "authentication": "headerAuth",
                         "responseMode": "onReceived", "options": {}}, (110, y),
                        credentials=HOOK_CRED, webhookId=_uid(wf.key, "webhook"))
        flow.link(hook, target)


def standard_flow(wf: catalog.WorkflowDef) -> dict:
    path, get_node, allowed, event_fields = SPEC[wf.key]
    f = Flow(wf)
    x = 480
    prep = code(f, "Prepare run", prepare_js(wf, allowed, event_fields), (x, 160))
    triggers(f, prep)
    reg = http(f, "Register run", "POST", "/runs/start", (x + 220, 160), mode_header=False, body=(
        "={{ JSON.stringify({ request_id: $json.request_id, workflow: $json.workflow, trigger: $json.trigger, "
        "n8n_execution_id: $json.n8n_execution_id, data_mode: $json.data_mode }) }}"))
    f.link(prep, reg)
    dup = if_node(f, "Already started?", "={{ $json.duplicate }}",
                  {"type": "boolean", "operation": "true", "singleValue": True}, "", (x + 440, 160))
    f.link(reg, dup)
    stop = f.add("Duplicate - nothing to do", "n8n-nodes-base.noOp", 1, {}, (x + 660, 20))
    f.link(dup, stop, 0)
    timeout = 240000 if wf.key == "hr_summary" else 120000  # the summary may wait for the local AI model
    get = http(f, get_node, "POST", path, (x + 660, 200), timeout=timeout,
               body="={{ JSON.stringify($('Prepare run').first().json.payload) }}")
    f.link(dup, get, 1)
    anything = if_node(f, "Anything to send?", "={{ $json.message_count }}",
                       {"type": "number", "operation": "gt"}, 0, (x + 880, 200))
    f.link(get, anything)
    collect = code(f, "Collect result", collect_js(get_node), (x + 1540, 260))
    if wf.key == "attendance_report":
        dl = http(f, "Download report", "GET", "", (x + 1100, 120), file=True,
                  url="={{ $env.HR_ASSISTANT_API_URL }}{{ $json.download_path }}")
        f.link(anything, dl, 0)
        first = f"$('{get_node}').first().json.messages[0]"
        mail = email(f, "E-mail the report", (x + 1320, 120), f"={{{{ {first}.to }}}}", f"={{{{ {first}.subject }}}}",
                     f"={{{{ {first}.text }}}}", attach=True)
        f.link(dl, mail)
    else:
        split = f.add("One item per e-mail", "n8n-nodes-base.splitOut", 1,
                      {"fieldToSplitOut": "messages", "options": {}}, (x + 1100, 120))
        f.link(anything, split, 0)
        mail = email(f, "E-mail HR", (x + 1320, 120), "={{ $json.to }}", "={{ $json.subject }}", "={{ $json.text }}")
        f.link(split, mail)
    f.link(mail, collect, 0)
    f.link(anything, collect, 1)
    record = http(f, "Record result", "POST", "/runs/finish", (x + 1760, 260), mode_header=False,
                  body="={{ JSON.stringify($json) }}", on_error="stopWorkflow")
    f.link(collect, record)

    # failure branch
    fail = code(f, "Describe failure", failure_js(wf, get_node), (x + 1100, 520))
    for node in (reg, get, mail) + ((dl,) if wf.key == "attendance_report" else ()):
        f.link(node, fail, 1)
    report = http(f, "Record failure", "POST", "/runs/finish", (x + 1320, 520), mode_header=False,
                  body="={{ JSON.stringify($json.finish) }}", on_error="continueRegularOutput")
    f.link(fail, report)
    last = report
    if wf.event_driven:
        release = http(f, "Release events for retry", "POST", "/events/release", (x + 1540, 520), mode_header=False,
                       body="={{ JSON.stringify({ keys: $('Describe failure').first().json.keys }) }}",
                       on_error="continueRegularOutput")
        f.link(report, release)
        last = release
    stop_err = f.add("Stop and mark as failed", "n8n-nodes-base.stopAndError", 1,
                     {"errorMessage": "={{ $('Describe failure').first().json.message }}"}, (x + 1760, 520))
    f.link(last, stop_err)
    return f.export()


def connectivity_flow(wf: catalog.WorkflowDef) -> dict:
    f = Flow(wf)
    hook = f.add("Webhook: test from the app", "n8n-nodes-base.webhook", 2,
                 {"httpMethod": "POST", "path": wf.webhook_path, "authentication": "headerAuth",
                  "responseMode": "responseNode", "options": {}}, (0, 160),
                 credentials=HOOK_CRED, webhookId=_uid(wf.key, "webhook"))
    check = code(f, "Check request", """// Accept only the app's connectivity test.
const body = $input.first().json.body || {};
if (body.workflow !== 'connectivity_check') throw new Error('Not a connectivity test');
const id = String(body.request_id || '');
if (!/^[A-Za-z0-9][A-Za-z0-9._:-]{5,99}$/.test(id)) throw new Error('Invalid request_id');
return [{ json: { request_id: id } }];
""", (220, 160))
    f.link(hook, check)
    ping = http(f, "Call the automation API", "GET", "/ping", (440, 160), mode_header=False, timeout=10000,
                on_error="continueRegularOutput")
    f.link(check, ping)
    answer = f.add("Answer the app", "n8n-nodes-base.respondToWebhook", 1.1, {
        "respondWith": "json",
        "responseBody": "={{ JSON.stringify({ ok: true, request_id: $('Check request').first().json.request_id, "
                        "n8n_to_app: $json.ok === true }) }}",
        "options": {}}, (660, 160))
    f.link(ping, answer)
    return f.export()


def build() -> list[Path]:
    OUT.mkdir(parents=True, exist_ok=True)
    written = []
    for i, wf in enumerate(catalog.WORKFLOWS, 1):
        data = connectivity_flow(wf) if wf.key == "connectivity_check" else standard_flow(wf)
        path = OUT / f"{i:02d}_{wf.key}.json"
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        written.append(path)
    return written


if __name__ == "__main__":
    for p in build():
        print(p.relative_to(ROOT))
