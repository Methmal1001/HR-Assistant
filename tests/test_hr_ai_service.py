"""AI orchestration: facts are computed in Python, the LLM only explains them."""

import datetime as dt
import json

import httpx
import pytest

from services.hr_ai_service import HRAIService, table_text
from services.ollama_service import OllamaService

REF = dt.date(2026, 12, 10)


@pytest.mark.parametrize("question, expected", [
    ("How many employees are currently working in the company?", {"headcount"}),
    ("Which employees are absent today?", {"absent"}),
    ("Which employees arrived late today?", {"late"}),
    ("How many employees are currently on leave?", {"on_leave"}),
    ("Give me a monthly attendance summary.", {"monthly", "attendance"}),
    ("Generate an attendance report.", {"report", "attendance"}),
])
def test_intent_detection(question, expected):
    intents = set(HRAIService.detect_intents(question))
    assert expected <= intents
    if "on leave" in question:
        assert "headcount" not in intents


@pytest.mark.parametrize("question, dept", [
    ("Show me the employees in the IT department.", "Information Technology"),
    ("who works in IT?", "Information Technology"),
    ("List the finance team", "Finance"),
    ("customer service attendance", "Customer Service"),
])
def test_department_detection(question, dept):
    assert dept in HRAIService.detect_departments(question)


def test_no_false_department_for_pronoun_it():
    assert HRAIService.detect_departments("Is it raining today?") == []
    assert HRAIService.detect_departments("Give me an HR report") == []


def test_context_uses_exact_computed_numbers(container):
    s = container.attendance.daily_summary(REF)
    ctx = container.ai.build_context("Give me today's attendance summary.")
    assert f"{s.scheduled} scheduled" in ctx.facts
    assert f"{s.absent} absent" in ctx.facts
    assert f"attendance rate {s.rate:.1f}%" in ctx.facts
    assert ctx.report is None
    assert "No report or file was generated" in ctx.facts


def test_absent_and_late_lists_match_data(container):
    ctx = container.ai.build_context("Which employees are absent today and who arrived late?")
    absent = container.attendance.records(REF, REF, statuses=["Absent"])
    late = container.attendance.records(REF, REF, statuses=["Late"])
    for name in list(absent["employee_name"]) + list(late["employee_name"]):
        assert name in ctx.facts
    titles = [t.title for t in ctx.tables]
    assert any(t.startswith("Absent") for t in titles) and any(t.startswith("Late") for t in titles)


def test_department_listing(container):
    ctx = container.ai.build_context("Show me the employees in the IT department.")
    it = container.employees.by_department("Information Technology")
    assert all(name in ctx.facts for name in it["employee_name"])


def test_detailed_request_shows_per_employee_times(container):
    # A "full/detailed" attendance request must give the per-employee breakdown with in/out times,
    # not just the department summary.
    ctx = container.ai.build_context("I want a full attendance report including each employee's in and out times")
    detail = [t for t in ctx.tables if t.title.startswith("Attendance detail")]
    assert detail, [t.title for t in ctx.tables]
    cols = list(detail[0].data.columns)
    assert "Check-in" in cols and "Check-out" in cols and "Status" in cols
    assert "ATTENDANCE DETAIL" in ctx.facts


def test_plain_request_stays_a_summary(container):
    ctx = container.ai.build_context("Give me today's attendance summary.")
    titles = [t.title for t in ctx.tables]
    assert any(t.startswith("Attendance by department") for t in titles)
    assert not any(t.startswith("Attendance detail") for t in titles)


def test_location_request_is_told_not_available(container):
    # Locations are not in the data; the assistant must be told to say so, not silently return a summary.
    ctx = container.ai.build_context("Show today's attendance with each employee's check-in location")
    assert "LOCATION DATA" in ctx.facts and "not available" in ctx.facts


def test_classify_intents_fallback_picks_known_intent(container, monkeypatch):
    monkeypatch.setattr(container.ai.ollama, "chat_json", lambda *a, **k: {"intents": ["attendance"]})
    assert container.ai.classify_intents("how did the team do turning up this morning") == ["attendance"]


def test_classify_intents_fallback_is_safe_when_model_down(container, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("ollama offline")
    monkeypatch.setattr(container.ai.ollama, "chat_json", boom)
    assert container.ai.classify_intents("anything at all") == []


def test_vague_report_asks_for_a_period(container):
    c = container.ai.needs_clarification("give me a downloadable attendance summary report of each department")
    assert c is not None and "period" in c.question.lower()
    assert c.options  # quick replies are offered


def test_report_with_a_period_is_not_questioned(container):
    assert container.ai.needs_clarification("attendance report for yesterday") is None
    assert container.ai.needs_clarification("monthly attendance report for November") is None
    assert container.ai.needs_clarification("department-wise attendance report for this month") is None


def test_non_report_questions_are_not_questioned(container):
    assert container.ai.needs_clarification("who was late today?") is None
    assert container.ai.needs_clarification("how many employees are on leave?") is None
    # leave report defaults to the whole year, so it is not treated as missing a period
    assert container.ai.needs_clarification("export the leave report") is None


def test_merged_answer_generates_the_report(container):
    # Simulates the UI merging the original vague request with the user's answer.
    original = "give me a downloadable attendance summary report of each department"
    merged = f"{original} for This month"
    assert container.ai.needs_clarification(merged) is None
    ctx = container.ai.build_context(merged)
    assert ctx.report is not None and "Attendance Report" in ctx.report.title


def test_report_request_generates_real_file(container):
    ctx = container.ai.build_context("Generate an attendance report.")
    assert ctx.report is not None and ctx.report_bytes
    assert ctx.report_bytes[:2] == b"PK"  # xlsx is a zip file
    assert "successfully GENERATED" in ctx.facts and ctx.report.filename in ctx.facts


def test_report_variants(container):
    assert container.ai.build_context("Export the leave report for December").report.title == "Leave Summary Report"
    assert container.ai.build_context("monthly attendance report for November").report.title == "Monthly Attendance Report"
    assert container.ai.build_context("department-wise attendance report").report.title == "Department-wise Attendance Report"


def test_out_of_range_date_is_reported_not_invented(container):
    ctx = container.ai.build_context("Who was absent on 2025-01-15?")
    assert "No attendance data exists" in ctx.facts


def test_employee_lookup(container):
    emp = container.employees.get("EMP012")
    ctx = container.ai.build_context(f"Tell me about {emp.full_name}")
    assert emp.email in ctx.facts and emp.designation in ctx.facts


def test_messages_include_rules_history_and_facts(container):
    ctx = container.ai.build_context("How many employees are on leave?")
    history = [{"role": "user", "content": f"q{i}"} for i in range(10)]
    msgs = container.ai.build_messages(ctx, history)
    assert msgs[0]["role"] == "system" and "Never invent" in msgs[0]["content"]
    assert len(msgs) == 1 + 6 + 1  # system + last 6 history messages + current
    assert "HR DATA CONTEXT" in msgs[-1]["content"] and ctx.facts in msgs[-1]["content"]


def test_fallback_answer_contains_data(container):
    ctx = container.ai.build_context("Which employees arrived late today?")
    text = HRAIService.fallback_answer(ctx)
    assert "AI model is currently unavailable" in text
    assert "\n\n| Employee" in text  # tables start on their own paragraph


def test_stream_answer_with_mocked_ollama(container):
    captured = {}

    def handler(request):
        captured["body"] = json.loads(request.content)
        line = json.dumps({"message": {"content": "There are 7 late arrivals."}, "done": True})
        return httpx.Response(200, content=line.encode())

    container.ai.ollama = OllamaService(base_url="http://ollama.test", transport=httpx.MockTransport(handler))
    ctx = container.ai.build_context("Which employees arrived late today?")
    assert "".join(container.ai.stream_answer(ctx)) == "There are 7 late arrivals."
    assert captured["body"]["messages"][-1]["content"].endswith("QUESTION: Which employees arrived late today?")


def test_placeholder_download_lines_are_removed():
    from services.hr_ai_service import strip_placeholders
    chunks = ["Report ready.\n\n[Down", "load button: daily.xlsx]\n", "* Late: 7\n",
              "[Download Report](#)\n", "[1] see note\n", "Done"]
    out = "".join(strip_placeholders(chunks))
    assert "Download" not in out
    assert "* Late: 7" in out and "[1] see note" in out and out.endswith("Done")


def test_table_text():
    import pandas as pd
    out = table_text(pd.DataFrame({"A": [1, 2, 3], "B": ["x", "y|z", None]}), max_rows=2)
    assert out.splitlines()[0] == "| A | B |"
    assert "y/z" in out and "(+1 more rows not shown)" in out
