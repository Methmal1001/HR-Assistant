"""The importable n8n workflow files: up to date with the catalog, well-formed, no secrets."""

import json
import re
from pathlib import Path

import pytest

from automation import build_workflows as builder
from services import automation_catalog as catalog

ROOT = Path(__file__).resolve().parent.parent
FILES = sorted((ROOT / "automation" / "n8n" / "workflows").glob("*.json"))


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def test_one_file_per_catalog_workflow_and_up_to_date():
    assert [p.name for p in FILES] == [f"{i:02d}_{w.key}.json" for i, w in enumerate(catalog.WORKFLOWS, 1)]
    for path, wf in zip(FILES, catalog.WORKFLOWS):
        expected = builder.connectivity_flow(wf) if wf.system else builder.standard_flow(wf)
        assert load(path) == json.loads(json.dumps(expected)), f"{path.name} is outdated: run automation/build_workflows.py"


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.stem)
def test_workflow_structure(path):
    data = load(path)
    wf = catalog.WORKFLOW_BY_NAME[data["name"]]
    names = [n["name"] for n in data["nodes"]]
    assert len(names) == len(set(names))
    assert data["settings"]["timezone"] == "Asia/Colombo" and data["active"] is False
    for src, outs in data["connections"].items():
        assert src in names
        for branch in outs["main"]:
            for link in branch:
                assert link["node"] in names
    types = {n["type"] for n in data["nodes"]}
    hooks = [n for n in data["nodes"] if n["type"] == "n8n-nodes-base.webhook"]
    if wf.webhook:
        [hook] = hooks
        assert hook["parameters"]["path"] == wf.webhook_path
        assert hook["parameters"]["authentication"] == "headerAuth" and hook["credentials"]["httpHeaderAuth"]
    crons = sorted(n["parameters"]["rule"]["interval"][0]["expression"] for n in data["nodes"]
                   if n["type"] == "n8n-nodes-base.scheduleTrigger")
    assert crons == sorted(s.cron for s in wf.schedules)
    for n in data["nodes"]:
        if n["type"] == "n8n-nodes-base.httpRequest":
            assert n["parameters"]["authentication"] == "genericCredentialType"
            assert n["credentials"]["httpHeaderAuth"]["name"] == "HR Assistant Automation API"
            assert n["parameters"]["url"].startswith("={{ $env.HR_ASSISTANT_API_URL }}")
    if not wf.system:
        assert {"n8n-nodes-base.emailSend", "n8n-nodes-base.stopAndError"} <= types
        assert "Register run" in names and "Record result" in names and "Record failure" in names
        get_node = builder.SPEC[wf.key][1]
        data_nodes = [n for n in data["nodes"] if n["name"] in (get_node, "Download report")]
        for n in data_nodes:  # data requests always state which data mode they expect
            headers = n["parameters"]["headerParameters"]["parameters"]
            assert {"name": "X-HR-Expected-Mode", "value": "={{ $env.HR_ASSISTANT_DATA_MODE }}"} in headers


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.stem)
def test_no_credentials_or_personal_data_in_files(path):
    text = path.read_text(encoding="utf-8")
    assert not re.search(r"Bearer\s+[A-Za-z0-9]", text)
    assert not re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[a-z]{2,}", text)  # no e-mail addresses
    assert not re.search(r"\bEMP\d{3,}\b", text)
    for key in ("password", "apiKey", "secret\"", "token\""):
        assert f'"{key}' not in text


def test_failure_branch_records_and_fails_the_execution():
    data = load(FILES[2])  # leave notifications (event driven)
    conn = data["connections"]
    assert [l["node"] for l in conn["Record failure"]["main"][0]] == ["Release events for retry"]
    assert [l["node"] for l in conn["Release events for retry"]["main"][0]] == ["Stop and mark as failed"]
    assert any(l["node"] == "Describe failure" for l in conn["Register run"]["main"][1])
