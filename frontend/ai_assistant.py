"""AI HR Assistant chat page (local Ollama) with saved conversation history."""

from __future__ import annotations

import itertools
import logging
import time

import streamlit as st

from config.constants import SUGGESTED_QUESTIONS
from frontend import chat_actions
from frontend.components import chip, esc, html, icon, page_header
from frontend.state import current_ollama_status, get_services
from models.chat import ChatMessage, Conversation
from repositories.chat_repository import ChatHistoryError
from services.attendance_action import is_cancel
from services.chat_history_service import report_bytes, table_to_frame
from services.ollama_service import OllamaError
from utils.formatters import fmt_datetime

logger = logging.getLogger(__name__)

ACTIVE_KEY = "chat_active_conversation"   # Conversation being shown (None = new, unsaved chat)
PENDING_KEY = "chat_pending_prompt"
CLARIFY_KEY = "chat_clarify_request"      # the original request, kept while we wait for the user's answer
AVATARS = {"assistant": ":material/smart_toy:", "user": ":material/person:"}
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MAX_QUESTION = 1000


# --- state helpers ----------------------------------------------------------------
def _active() -> Conversation | None:
    return st.session_state.get(ACTIVE_KEY)


def _messages() -> list[ChatMessage]:
    conv = _active()
    return conv.messages if conv else []


def _ask(question: str) -> None:
    st.session_state[PENDING_KEY] = question


def _new_chat() -> None:
    st.session_state[ACTIVE_KEY] = None
    st.session_state.pop(PENDING_KEY, None)
    st.session_state.pop(chat_actions.DRAFT_KEY, None)
    st.session_state.pop(CLARIFY_KEY, None)


def _open_chat(conversation_id: str) -> None:
    try:
        conv = get_services().chats.get(conversation_id)
    except ChatHistoryError:
        conv = None
    if conv is None:
        st.toast("That conversation could not be opened.", icon=":material/error:")
        return
    st.session_state[ACTIVE_KEY] = conv


def _delete_chat(conversation_id: str) -> None:
    try:
        get_services().chats.delete(conversation_id)
    except ChatHistoryError as exc:
        st.toast(str(exc), icon=":material/error:")
        return
    active = _active()
    if active and active.id == conversation_id:
        _new_chat()
    st.toast("Conversation deleted.", icon=":material/delete:")


def _save(conv: Conversation) -> None:
    try:
        get_services().chats.save(conv)
    except ChatHistoryError as exc:
        logger.warning("Chat history not saved: %s", exc)
        st.toast(f"{exc} The chat continues, but may not appear in history.", icon=":material/warning:")


# --- sidebar: conversation list -----------------------------------------------------
def render_chat_sidebar() -> None:
    """New chat button and saved conversations, shown in the app sidebar on the assistant page."""
    svc = get_services()
    active = _active()
    try:
        groups = svc.chats.grouped()
    except Exception:  # noqa: BLE001 - history is optional; never break the page
        logger.exception("Could not list chat history")
        groups = []

    with st.sidebar:
        st.button("New chat", icon=":material/edit_square:", key="chat_new_side", on_click=_new_chat,
                  type="primary", width="stretch", disabled=not _messages())
        if not groups:
            html('<div class="hr-chat-empty">Your conversations will appear here.</div>')
            return
        total = sum(len(items) for _, items in groups)
        box = st.container(height=380 if total > 9 else "content", border=False, key="chat_list")
        with box:
            for label, items in groups:
                html(f'<div class="hr-chat-group">{esc(label)}</div>')
                for conv in items:
                    is_active = bool(active and active.id == conv.id)
                    st.button(
                        conv.title, key=f"{'chatactive' if is_active else 'chatitem'}_{conv.id}",
                        on_click=_open_chat, args=(conv.id,), width="stretch", type="tertiary",
                        help=f"{conv.question_count} question(s) · last active "
                             f"{fmt_datetime(conv.updated_at)}",
                    )


# --- messages ---------------------------------------------------------------------
def _user_bubble(text: str) -> None:
    # The marker class lets the stylesheet tell user and assistant messages apart.
    html(f'<div class="hr-role-user">{esc(text)}</div>')


def _render_clarify(msg: ChatMessage, key: str) -> None:
    """Quick-reply chips under a clarifying question; clicking one answers it. Typing also works."""
    if not msg.clarify_options:
        return
    cols = st.columns(len(msg.clarify_options))
    for i, option in enumerate(msg.clarify_options):
        cols[i].button(option, key=f"clarify_{key}_{i}", on_click=_ask, args=(option,), width="stretch")


def _render_extras(msg: ChatMessage, key: str) -> None:
    if msg.report:
        st.download_button(
            f"Download {msg.report.title} (.xlsx)", data=report_bytes(msg.report), file_name=msg.report.filename,
            mime=XLSX_MIME, icon=":material/download:", key=f"chat_dl_{key}", type="primary",
        )
    # The detailed tables are shown directly (not hidden in a collapsed panel) so the data the user asked
    # for is always visible and does not depend on the local model re-typing it.
    for t_index, table in enumerate(msg.tables):
        st.caption(table.title)
        st.dataframe(table_to_frame(table), hide_index=True, width="stretch",
                     key=f"chat_tbl_{key}_{t_index}")
    if msg.meta:
        html(f'<div class="hr-msg-meta">{esc(msg.meta)}</div>')


def _render_history(conv: Conversation | None) -> None:
    if not conv:
        return
    for i, msg in enumerate(conv.messages):
        with st.chat_message(msg.role, avatar=AVATARS[msg.role]):
            if msg.role == "user":
                _user_bubble(msg.content)
                continue
            if msg.warning:
                st.warning(msg.warning, icon=":material/cloud_off:")
            st.markdown(msg.content)
            chat_actions.render(msg)
            _render_clarify(msg, f"{conv.id}_{i}")
            _render_extras(msg, f"{conv.id}_{i}")


def _answer(question: str) -> bool:
    """Answer one question in the active conversation. Returns True if a new conversation was started."""
    svc = get_services()
    conv = _active()
    created = conv is None
    if created:
        conv = svc.chats.start(question)
        st.session_state[ACTIVE_KEY] = conv
    history = [{"role": m.role, "content": m.content} for m in conv.messages]
    conv.messages.append(svc.chats.user_message(question))
    _save(conv)  # keep the question even if the answer is interrupted
    with st.chat_message("user", avatar=AVATARS["user"]):
        _user_bubble(question)

    with st.chat_message("assistant", avatar=AVATARS["assistant"]):
        if chat_actions.handles(svc, question):  # a change in the HR system (prepared, then confirmed)
            msg = chat_actions.run(svc, question)
            conv.messages.append(msg)
            _save(conv)
            chat_actions.render(msg)
            _render_extras(msg, f"{conv.id}_{len(conv.messages) - 1}")
            return created

        # Multi-turn clarification: if we asked a follow-up last turn, merge the user's answer with the
        # original request; otherwise check whether this request is too vague and ask once before answering.
        pending_request = st.session_state.pop(CLARIFY_KEY, None)
        if pending_request and not is_cancel(question):
            question = f"{pending_request} for {question}"
        elif not pending_request:
            clarify = svc.ai.needs_clarification(question)
            if clarify is not None:
                st.session_state[CLARIFY_KEY] = question
                content = f"{clarify.question}\n\nReply with a period, or pick one below."
                st.markdown(content)
                msg = svc.chats.assistant_message(content, meta="I need one more detail",
                                                  clarify_options=clarify.options)
                conv.messages.append(msg)
                _save(conv)
                _render_clarify(msg, f"{conv.id}_{len(conv.messages) - 1}")
                return created

        started = time.perf_counter()
        try:
            with st.spinner("Analysing HR data..."):
                context = svc.ai.build_context(question)
        except Exception:  # noqa: BLE001
            logger.exception("Failed to build AI context")
            text = "Sorry - I could not read the HR data needed to answer this question. Please try again."
            st.error(text, icon=":material/error:")
            conv.messages.append(svc.chats.assistant_message(text))
            _save(conv)
            return created

        status = current_ollama_status()
        text, warning, meta = "", None, None
        if status.ready:
            try:
                stream = svc.ai.stream_answer(context, history)
                with st.spinner(f"{svc.settings.ollama_model} is writing a response..."):
                    first = next(stream, "")
                text = st.write_stream(itertools.chain([first], stream))
                text = text if isinstance(text, str) else "".join(map(str, text))
                meta = (f"Answered by {svc.settings.ollama_model} (local) in "
                        f"{time.perf_counter() - started:.1f}s · figures calculated by the application")
            except OllamaError as exc:
                logger.warning("Ollama error during chat: %s", exc)
                warning = f"{exc} Showing the calculated data instead."
                current_ollama_status(force=True)
            except Exception as exc:  # noqa: BLE001
                logger.exception("Unexpected chat error")
                warning = (f"The AI model could not complete the answer ({exc.__class__.__name__}). "
                           "Showing the calculated data instead.")
        else:
            warning = f"{status.message} Showing the calculated data instead."

        if warning:
            st.warning(warning, icon=":material/cloud_off:")
            fallback = svc.ai.fallback_answer(context)
            text = (f"{text}\n\n---\n\n" if text else "") + fallback
            st.markdown(fallback)
            meta = "Data-only answer (AI model unavailable)"
        if not text.strip():
            text = "I could not generate a response. Please try rephrasing your question."
            st.markdown(text)

        msg = svc.chats.assistant_message(text, tables=context.tables, report=context.report,
                                          report_data=context.report_bytes, meta=meta, warning=warning)
        conv.messages.append(msg)
        _save(conv)
        _render_extras(msg, f"{conv.id}_{len(conv.messages) - 1}")
    return created


# --- page ---------------------------------------------------------------------------
def _toolbar(conv: Conversation) -> None:
    left, c_sug, c_new, c_del = st.columns([5.2, 1.35, 1.2, 0.55], vertical_alignment="center")
    with left:
        html(
            f'<div class="hr-chat-title">{icon("forum")}<div><b>{esc(conv.title)}</b>'
            f'<span>Started {esc(fmt_datetime(conv.created_at))} · {conv.question_count} question(s)</span>'
            f'</div></div>'
        )
    with c_sug:
        with st.popover("Suggestions", icon=":material/lightbulb:", width="stretch"):
            for i, q in enumerate(_suggestions(get_services())):
                st.button(q, key=f"pop_suggest_{i}", on_click=_ask, args=(q,), width="stretch")
    with c_new:
        st.button("New chat", icon=":material/edit_square:", key="chat_new_top", on_click=_new_chat,
                  width="stretch")
    with c_del:
        with st.popover("", icon=":material/delete:", help="Delete this conversation"):
            st.markdown("**Delete this conversation?**  \nThis removes it from your chat history.")
            st.button("Delete", icon=":material/delete_forever:", key="chat_delete_confirm",
                      on_click=_delete_chat, args=(conv.id,), type="primary", width="stretch")


API_SUGGESTIONS = [
    "What does the leave policy say?",
    "Show the latest payroll summary",
    "Add attendance for EMP0012 today, in 08:30 out 17:30",
    "Which holidays are coming up?",
]


def _suggestions(svc) -> list[str]:
    """The standard questions, plus HR-system look-ups and the attendance action when the HR API is connected."""
    return SUGGESTED_QUESTIONS + API_SUGGESTIONS if getattr(svc, "actions", None) else SUGGESTED_QUESTIONS


def _welcome() -> None:
    svc = get_services()
    extra = (" When you ask, I can also read payroll, policies, leave balances and other HR-system data, and "
             "add a manual attendance record - always shown to you first and saved only when you confirm."
             if getattr(svc, "actions", None) else "")
    html(
        f'<div class="hr-hero"><div class="hr-hero-icon">{icon("smart_toy")}</div>'
        f'<h2>Hello! I\'m your HR AI Assistant.</h2>'
        f'<p>I can summarise attendance, find employees, check leave and generate Excel reports. '
        f'All figures are calculated by the application from {esc(svc.repositories.source_name)}; '
        f'the local AI model ({esc(svc.settings.ollama_model)}) only explains them - nothing leaves this '
        f'computer. Your conversations are saved on this PC and listed in the sidebar.{esc(extra)}</p></div>'
    )
    html('<div class="hr-suggest-label">Try asking</div>')
    cols = st.columns(2, gap="small")
    for i, q in enumerate(_suggestions(svc)):
        with cols[i % 2]:
            st.button(q, key=f"suggest_{i}", on_click=_ask, args=(q,), width="stretch",
                      icon=":material/chat_bubble:")


def render_ai_assistant() -> None:
    svc = get_services()
    status = current_ollama_status()
    model_chip = (
        chip(f"{svc.settings.ollama_model} · online", "ok", "bolt") if status.ready
        else chip("Model unavailable" if status.running else "Ollama offline", "bad", "cloud_off")
    )
    # chat_input is pinned to the bottom of the page wherever it is called.
    prompt = st.chat_input("Ask about employees, attendance, leave or reports...")
    pending = st.session_state.pop(PENDING_KEY, None)
    question = (prompt or pending or "").strip()
    conv = _active()

    # Header + conversation toolbar stay pinned to the top while the messages scroll (see style.css).
    with st.container(key="chat_header"):
        page_header("AI HR Assistant",
                    "Ask questions in plain language - answers use your HR data, calculated locally",
                    "smart_toy", svc.attendance.as_of(), extra_chips=[model_chip])
        if conv and conv.messages:
            _toolbar(conv)

    if not status.ready:
        st.warning(f"{status.message} You can still ask questions: the assistant will show the calculated "
                   "HR figures without an AI-written explanation.", icon=":material/cloud_off:")

    if not (conv and conv.messages) and not question:
        _welcome()

    _render_history(conv)

    if question:
        if len(question) > MAX_QUESTION:
            st.warning(f"Please keep questions under {MAX_QUESTION:,} characters.", icon=":material/warning:")
        elif _answer(question):
            st.rerun()  # show the new conversation in the sidebar list and the toolbar
