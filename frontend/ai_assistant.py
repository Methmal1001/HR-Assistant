"""AI HR Assistant chat page (local Ollama)."""

from __future__ import annotations

import itertools
import logging
import time

import streamlit as st

from config.constants import SUGGESTED_QUESTIONS
from frontend.components import chip, esc, html, icon, page_header
from frontend.state import current_ollama_status, get_services
from services.ollama_service import OllamaError

logger = logging.getLogger(__name__)

CHAT_KEY = "chat_messages"
PENDING_KEY = "chat_pending_prompt"
AVATARS = {"assistant": ":material/smart_toy:", "user": ":material/person:"}
XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


def _messages() -> list[dict]:
    return st.session_state.setdefault(CHAT_KEY, [])


def _ask(question: str) -> None:
    st.session_state[PENDING_KEY] = question


def _render_extras(msg: dict, index: int) -> None:
    if msg.get("report_bytes"):
        report = msg["report"]
        st.download_button(
            f"Download {report.title} (.xlsx)", data=msg["report_bytes"], file_name=report.filename,
            mime=XLSX_MIME, icon=":material/download:", key=f"chat_dl_{index}", type="primary",
        )
    if msg.get("tables"):
        with st.expander("Data used for this answer", icon=":material/table_view:"):
            for t_index, table in enumerate(msg["tables"]):
                st.caption(table.title)
                st.dataframe(table.data, hide_index=True, width="stretch", key=f"chat_tbl_{index}_{t_index}")
    if msg.get("meta"):
        html(f'<div class="hr-msg-meta">{esc(msg["meta"])}</div>')


def _render_history() -> None:
    for i, msg in enumerate(_messages()):
        with st.chat_message(msg["role"], avatar=AVATARS[msg["role"]]):
            if msg["role"] == "user":
                _user_bubble(msg["content"])
                continue
            if msg.get("warning"):
                st.warning(msg["warning"], icon=":material/cloud_off:")
            st.markdown(msg["content"])
            _render_extras(msg, i)


def _user_bubble(text: str) -> None:
    # The marker class lets the stylesheet tell user and assistant messages apart.
    html(f'<div class="hr-role-user">{esc(text)}</div>')


def _answer(question: str) -> None:
    svc = get_services()
    history = [{"role": m["role"], "content": m["content"]} for m in _messages()]
    _messages().append({"role": "user", "content": question})
    with st.chat_message("user", avatar=AVATARS["user"]):
        _user_bubble(question)

    with st.chat_message("assistant", avatar=AVATARS["assistant"]):
        started = time.perf_counter()
        try:
            with st.spinner("Analysing HR data..."):
                context = svc.ai.build_context(question)
        except Exception:  # noqa: BLE001
            logger.exception("Failed to build AI context")
            text = "Sorry - I could not read the HR data needed to answer this question. Please try again."
            st.error(text, icon=":material/error:")
            _messages().append({"role": "assistant", "content": text})
            return

        msg = {"role": "assistant", "content": "", "tables": context.tables, "report": context.report,
               "report_bytes": context.report_bytes}
        status = current_ollama_status()
        text, warning = "", None
        if status.ready:
            try:
                stream = svc.ai.stream_answer(context, history)
                with st.spinner(f"{svc.settings.ollama_model} is writing a response..."):
                    first = next(stream, "")
                text = st.write_stream(itertools.chain([first], stream))
                text = text if isinstance(text, str) else "".join(map(str, text))
                msg["meta"] = f"Answered by {svc.settings.ollama_model} (local) in {time.perf_counter() - started:.1f}s · figures calculated by the application"
            except OllamaError as exc:
                logger.warning("Ollama error during chat: %s", exc)
                warning = f"{exc} Showing the calculated data instead."
                current_ollama_status(force=True)
            except Exception as exc:  # noqa: BLE001
                logger.exception("Unexpected chat error")
                warning = f"The AI model could not complete the answer ({exc.__class__.__name__}). Showing the calculated data instead."
        else:
            warning = f"{status.message} Showing the calculated data instead."

        if warning:
            st.warning(warning, icon=":material/cloud_off:")
            partial = f"{text}\n\n---\n\n" if text else ""
            text = partial + svc.ai.fallback_answer(context)
            st.markdown(svc.ai.fallback_answer(context))
            msg["warning"] = warning
            msg["meta"] = "Data-only answer (AI model unavailable)"
        if not text.strip():
            text = "I could not generate a response. Please try rephrasing your question."
            st.markdown(text)
        msg["content"] = text
        _messages().append(msg)
        _render_extras(msg, len(_messages()) - 1)


def render_ai_assistant() -> None:
    svc = get_services()
    status = current_ollama_status()
    model_chip = (
        chip(f"{svc.settings.ollama_model} · online", "ok", "bolt") if status.ready
        else chip("Model unavailable" if status.running else "Ollama offline", "bad", "cloud_off")
    )
    page_header("AI HR Assistant", "Ask questions in plain language - answers use your HR data, calculated locally",
                "smart_toy", svc.attendance.reference_date(), extra_chips=[model_chip])

    if not status.ready:
        st.warning(f"{status.message} You can still ask questions: the assistant will show the calculated "
                   "HR figures without an AI-written explanation.", icon=":material/cloud_off:")

    # chat_input is pinned to the bottom of the page wherever it is called.
    prompt = st.chat_input("Ask about employees, attendance, leave or reports...")
    pending = st.session_state.pop(PENDING_KEY, None)
    question = (prompt or pending or "").strip()

    messages = _messages()
    if messages or question:
        c1, c2, c3 = st.columns([6, 1.3, 1.3])
        with c2:
            with st.popover("Suggestions", icon=":material/lightbulb:", width="stretch"):
                for i, q in enumerate(SUGGESTED_QUESTIONS):
                    st.button(q, key=f"pop_suggest_{i}", on_click=_ask, args=(q,), width="stretch")
        with c3:
            if st.button("Clear chat", icon=":material/delete_sweep:", width="stretch"):
                st.session_state[CHAT_KEY] = []
                st.rerun()
    else:
        html(
            f'<div class="hr-hero"><div class="hr-hero-icon">{icon("smart_toy")}</div>'
            f'<h2>Hello! I\'m your HR AI Assistant.</h2>'
            f'<p>I can summarise attendance, find employees, check leave and generate Excel reports. '
            f'All figures are calculated by the application from {esc(svc.repositories.source_name)}; '
            f'the local AI model ({esc(svc.settings.ollama_model)}) only explains them - nothing leaves this computer.</p></div>'
        )
        html('<div class="hr-suggest-label">Try asking</div>')
        cols = st.columns(2, gap="small")
        for i, q in enumerate(SUGGESTED_QUESTIONS):
            with cols[i % 2]:
                st.button(q, key=f"suggest_{i}", on_click=_ask, args=(q,), width="stretch",
                          icon=":material/chat_bubble:")

    _render_history()

    if question:
        if len(question) > 1000:
            st.warning("Please keep questions under 1,000 characters.", icon=":material/warning:")
        else:
            _answer(question)
