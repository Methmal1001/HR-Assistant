"""Chat actions: changes the assistant can make in the HR system, always confirmed by the user first.

Currently the HR API offers one write operation: a manual attendance entry. The assistant prepares it, the API
checks it (preview, nothing saved), and the user clicks **Confirm and save**. The confirmation is valid for
15 minutes, can be used once, and only in the browser session that prepared it.
"""

from __future__ import annotations

import datetime as dt
import logging
import uuid

import streamlit as st

from frontend.components import esc, html
from frontend.state import end_session, get_services, reload_services
from models.chat import ChatAction, ChatMessage, Conversation
from repositories.api_repository import HRApiError, SessionExpiredError
from services.attendance_action import is_cancel, wants_add_attendance
from services.hr_api_service import ValidationFailedError

logger = logging.getLogger(__name__)

PENDING_KEY = "chat_pending_actions"  # action id -> {"entry": AttendanceEntry, "expires": datetime}
DRAFT_KEY = "chat_action_draft"  # an add-attendance request that still lacks details
ACTIVE_KEY = "chat_active_conversation"
ACTION_TTL = dt.timedelta(minutes=15)

STATUS = {
    "pending": ("schedule", "warn", "Waiting for your confirmation - nothing saved yet"),
    "saved": ("check_circle", "ok", "Saved to the HR system"),
    "cancelled": ("block", "muted", "Cancelled - nothing was saved"),
    "failed": ("error", "bad", "Not saved"),
    "invalid": ("error", "bad", "Not accepted by the HR system - nothing was saved"),
    "expired": ("timer_off", "muted", "Confirmation expired - nothing was saved"),
}


def handles(svc, question: str) -> bool:
    """True when the message is (or continues) a request to change data in the HR system."""
    if getattr(svc, "actions", None) is None:
        return False
    return wants_add_attendance(question) or bool(st.session_state.get(DRAFT_KEY))


def _pending() -> dict:
    return st.session_state.setdefault(PENDING_KEY, {})


def run(svc, question: str) -> ChatMessage:
    """Prepare the action for ``question`` inside the assistant's chat bubble and return the message to store."""
    draft = st.session_state.pop(DRAFT_KEY, None)
    if draft and is_cancel(question):
        text = "OK - cancelled. Nothing was added to the HR system."
        st.markdown(text)
        return ChatMessage(role="assistant", content=text)
    text = f"{draft} {question}" if draft and not wants_add_attendance(question) else question
    try:
        with st.spinner("Checking the entry with the HR system..."):
            plan = svc.actions.plan(text)
    except SessionExpiredError:
        raise
    except ValidationFailedError as exc:
        content = "The HR system will not accept this entry:\n" + "\n".join(f"- {e}" for e in exc.errors or [str(exc)])
        st.markdown(content)
        return ChatMessage(role="assistant", content=content)
    except HRApiError as exc:
        content = f"I could not check this entry with the HR system: {exc}"
        st.error(content, icon=":material/cloud_off:")
        return ChatMessage(role="assistant", content=content)

    if plan.missing or plan.preview is None:
        st.session_state[DRAFT_KEY] = text
        content = plan.message + "\n\nReply with the missing details, or say **cancel**."
        st.markdown(content)
        return ChatMessage(role="assistant", content=content)

    preview = plan.preview
    action = ChatAction(id=uuid.uuid4().hex, status="pending" if preview.ok else "invalid",
                        details=[[k, v] for k, v in preview.rows()], payload=plan.entry.payload())
    if preview.ok:
        _pending()[action.id] = {"entry": plan.entry, "expires": dt.datetime.now() + ACTION_TTL}
    st.markdown(plan.message)
    return ChatMessage(role="assistant", content=plan.message, action=action,
                       meta="Checked by the HR system (preview) · nothing is saved until you confirm")


def render(msg: ChatMessage) -> None:
    """The action card: what will be / was saved, its status, and Confirm / Cancel while it is pending."""
    action = msg.action
    if action is None:
        return
    status = action.status
    info = _pending().get(action.id)
    if status == "pending" and (info is None or info["expires"] < dt.datetime.now()):
        status = "expired"
    icon_name, tone, label = STATUS[status]
    rows = "".join(f"<tr><th>{esc(k)}</th><td>{esc(v)}</td></tr>" for k, v in action.details)
    result = f'<div class="hr-action-result">{esc(action.result)}</div>' if action.result else ""
    html(
        f'<div class="hr-action {tone}"><div class="hr-action-head"><span class="msr">{icon_name}</span>'
        f'<b>Add attendance record</b><span class="hr-action-status">{esc(label)}</span></div>'
        f'<table class="hr-action-table">{rows}</table>{result}</div>'
    )
    if status == "pending":
        c1, c2, _ = st.columns([1.4, 1, 2.6])
        c1.button("Confirm and save", key=f"act_ok_{action.id}", type="primary", icon=":material/check:",
                  on_click=_confirm, args=(action.id,), width="stretch")
        c2.button("Cancel", key=f"act_no_{action.id}", icon=":material/close:", on_click=_cancel,
                  args=(action.id,), width="stretch")


# --- callbacks ---------------------------------------------------------------------------------
def _find(action_id: str) -> tuple[Conversation | None, ChatAction | None]:
    conv: Conversation | None = st.session_state.get(ACTIVE_KEY)
    if conv is None:
        return None, None
    for m in conv.messages:
        if m.action and m.action.id == action_id:
            return conv, m.action
    return conv, None


def _store(conv: Conversation) -> None:
    try:
        get_services().chats.save(conv)
    except Exception:  # noqa: BLE001 - history is optional
        logger.exception("Could not save the conversation after an action")


def _cancel(action_id: str) -> None:
    conv, action = _find(action_id)
    _pending().pop(action_id, None)
    if action is None or action.status != "pending":
        return
    action.status = "cancelled"
    conv.messages.append(ChatMessage(role="assistant", content="Cancelled - nothing was added to the HR system."))
    _store(conv)


def _confirm(action_id: str) -> None:
    conv, action = _find(action_id)
    info = _pending().pop(action_id, None)  # one use only
    if action is None or action.status != "pending":
        return
    if info is None or info["expires"] < dt.datetime.now():
        action.status = "expired"
        conv.messages.append(ChatMessage(role="assistant", content="That confirmation has expired, so nothing was "
                                         "saved. Ask me again to add the attendance record."))
        _store(conv)
        return
    svc = get_services()
    entry = info["entry"]
    try:
        record = svc.actions.save(entry)
    except SessionExpiredError as exc:
        action.status = "failed"
        action.result = "Your session expired before the record was saved."
        _store(conv)
        end_session(str(exc))
        return
    except ValidationFailedError as exc:
        action.status = "failed"
        action.result = "; ".join(exc.errors) or str(exc)
        conv.messages.append(ChatMessage(role="assistant", content="The HR system did not save the record: "
                                         + action.result))
        _store(conv)
        return
    except HRApiError as exc:
        action.status = "failed"
        action.result = str(exc)
        conv.messages.append(ChatMessage(role="assistant", content=f"The record was not saved: {exc}"))
        _store(conv)
        return

    emp = record.get("employee") or {}
    in_t = (record.get("inTime") or "")[:5] or "-"
    out_t = (record.get("outTime") or "")[:5] or "-"
    action.status = "saved"
    action.result = f"Attendance record #{record.get('id')} - status {record.get('status')}"
    conv.messages.append(ChatMessage(
        role="assistant",
        content=(f"Saved. **{emp.get('name', entry.employee)} ({emp.get('code', '')})** now has an attendance record "
                 f"for **{dt.date.fromisoformat(record['attendanceDate']):%a, %d %b %Y}** in the HR system: "
                 f"clock-in {in_t}, clock-out {out_t}, status **{record.get('status')}** "
                 f"(record #{record.get('id')}). It was recorded under your account in the HR system's audit log."),
        meta="Saved through the HR API (POST /api/attendance)",
    ))
    _store(conv)
    reload_services()  # download the data again so dashboards and answers include the new record
    st.toast("Attendance record saved to the HR system.", icon=":material/check_circle:")
