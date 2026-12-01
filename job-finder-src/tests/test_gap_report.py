"""Offline tests: the cross-job gap report (`job-finder gaps`)."""

import argparse
import json
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.services import gap_report as gr  # noqa: E402

ROWS = [
    {"ID": 1, "Company": "Acme", "ATS %": 72, "Scored By": "AI", "Status": "New",
     "Missing Skills": "Strong experience with Kubernetes, AI governance frameworks", "Matched Skills": "Python, Threat modelling (partial)"},
    {"ID": 2, "Company": "Beta", "ATS %": 41, "Scored By": "AI", "Status": "New",
     "Missing Skills": "Kubernetes experience, 3+ years of Go", "Matched Skills": "Python"},
    {"ID": 3, "Company": "Gamma", "ATS %": 65, "Scored By": "Keyword", "Status": "Applied",
     "Missing Skills": "kubernetes, Knowledge of AI governance frameworks", "Matched Skills": ""},
    {"ID": 4, "Company": "Delta", "ATS %": 88, "Scored By": "AI", "Status": "New",
     "Missing Skills": "", "Matched Skills": "Python, Threat modelling (partial)"},
    {"ID": 5, "Company": "Empty", "Status": "New"},                                     # never scored
]


def test_labels_are_normalised_to_one_key():
    for raw in ("Strong experience with Kubernetes", "Kubernetes experience", "kubernetes", "3+ years of Kubernetes",
                "Hands-on experience in Kubernetes.", "2-4 years experience with Kubernetes"):
        assert gr.normalize_label(raw) == "kubernetes", raw
    assert gr.normalize_label("Knowledge of AI governance frameworks") == "ai governance frameworks"
    assert gr.normalize_label("Ability to communicate risk to stakeholders") == "communicate risk to stakeholders"


def test_counts_near_misses_partials_and_unscored_rows():
    rep = gr.aggregate(ROWS)
    assert rep["jobs"] == 5 and rep["scored"] == 4 and rep["scored_by"] == {"AI": 3, "Keyword": 1}
    top = rep["gaps"][0]
    assert top.key == "kubernetes" and top.missing == 3 and top.near_miss == 2          # Acme 72, Gamma 65 (Beta 41 is not near)
    assert top.companies == ["Acme", "Beta", "Gamma"] and top.label == "Kubernetes"      # the skill, as postings spell it
    gov = next(g for g in rep["gaps"] if g.key == "ai governance frameworks")
    assert gov.missing == 2 and gov.near_miss == 2
    tm = next(g for g in rep["gaps"] if g.label.lower() == "threat modelling")
    assert tm.partial == 2 and tm.missing == 0
    assert [g.key for g in rep["gaps"]].index("go") > [g.key for g in rep["gaps"]].index("ai governance frameworks")


def test_tools_inside_long_labels_are_counted_on_their_own():
    rep = gr.aggregate([{"Company": "X", "ATS %": 60, "Missing Skills": "Experience deploying with Docker and Kubernetes"}])
    tools = {g.label.lower(): g for g in rep["tools"]}
    assert "docker" in tools and "kubernetes" in tools and tools["docker"].near_miss == 1
    assert {g.label for g in rep["tools"]} >= {"Docker", "Kubernetes"}


def test_gaps_your_profile_now_shows_are_flagged():
    rep = gr.aggregate(ROWS, evidence_units=["Deployed services on Kubernetes clusters", "Python"])
    k8s = next(g for g in rep["gaps"] if g.key == "kubernetes")
    gov = next(g for g in rep["gaps"] if g.key == "ai governance frameworks")
    assert k8s.in_profile is True and gov.in_profile is False
    md = gr.render_markdown(rep, "ai-security")
    assert "Your profile now shows" in md and "Kubernetes" in md


def test_status_filter_and_markdown():
    rep = gr.aggregate(ROWS, statuses=["New"])
    assert rep["jobs"] == 4 and next(g for g in rep["gaps"] if g.key == "kubernetes").missing == 2
    md = gr.render_markdown(rep, "ai-security", top=2)
    assert md.startswith("# Gap report: ai-security") and "| 1 | " in md and "| 3 | " not in md.split("## Named")[0]
    assert "No scored jobs" in gr.render_markdown(gr.aggregate([]), "empty")


def test_split_list_accepts_old_and_new_cell_formats():
    assert gr.split_list("a, b;c\nd") == ["a", "b", "c", "d"] and gr.split_list(None) == [] and gr.split_list(["x", " "]) == ["x"]


# ─── the command ──────────────────────────────────────────────────────────────
@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("JOB_FINDER_ROOT", str(tmp_path))
    from backend.services import searches
    from backend.services.excel_tracker import ExcelTracker
    s, _ = searches.get_or_create("ai-security-graduate", topics=["ai security"], level="graduate")
    ExcelTracker(s.scanned).add_jobs([dict(r, **{"Job Role": f"Role {r['ID']}", "Location": "London",
                                                 "Job URL": f"https://x.io/{r['ID']}"}) for r in ROWS])
    searches.set_current(s.name)
    from job_finder.commands import gaps
    monkeypatch.setattr(gaps, "_profile_units", lambda: ["Python", "Threat modelling workshops"])
    return s


def _args(**kw):
    base = dict(all=False, top=25, status="all", out=None, json=False, search=None)
    base.update(kw)
    return argparse.Namespace(**base)


def test_command_writes_the_report_into_the_search_folder(workspace, capsys):
    from job_finder.commands import gaps
    gaps.run(_args())
    path = os.path.join(workspace.folder, "gaps_report.md")
    assert os.path.isfile(path)
    md = open(path).read()
    assert "Gap report: ai-security-graduate" in md and "Kubernetes" in md
    out = capsys.readouterr().out
    assert "Most common gaps across 4 job(s)" in out


def test_command_json_and_all_searches(workspace, capsys):
    from job_finder.commands import gaps
    gaps.run(_args(json=True, all=True))
    data = json.loads(capsys.readouterr().out)
    assert data["search"] == "all searches" and data["scored"] == 4
    assert data["gaps"][0]["gap"] and data["gaps"][0]["missing_in"] == 3
    tm = next(g for g in data["gaps"] if g["gap"].lower().startswith("threat modelling"))
    assert tm["in_profile_now"] is True and tm["partial_in"] == 2
