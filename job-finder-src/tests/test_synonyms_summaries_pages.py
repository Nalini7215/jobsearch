"""Offline tests: synonym matching, per-role summaries and the 2-page CV option."""

import copy
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.services import cv_tailor as ct  # noqa: E402
from backend.services import synonyms as sy  # noqa: E402

M = sy.Matcher()


# ─── synonyms ─────────────────────────────────────────────────────────────────
def test_spelling_hyphens_and_plurals():
    assert sy.norm("Threat-Modelled") == sy.norm("threat modeled")
    assert sy.norm("organisation") == sy.norm("organization") and sy.norm("enterprise") == "enterprise"
    assert M.mentions("Ran red-team testing every sprint", "red team testing")
    assert M.mentions("Built LLMs into apps", "LLM") and M.mentions("Built an LLM gateway", "LLMs")


def test_two_way_synonyms():
    assert M.mentions("Ran red-team testing with PyRIT", "adversarial testing")
    assert M.mentions("adversarial testing of chatbots", "red teaming")
    assert M.mentions("Owned large language model security reviews", "LLM security")      # synonym inside a phrase
    assert M.mentions("Threat-modelled the platform against MITRE ATLAS", "threat modelling")
    assert M.mentions("Deployed on K8s", "Kubernetes")


def test_one_way_implications_never_reverse():
    assert M.mentions("Pipelines in GitHub Actions", "CI/CD")
    assert not M.mentions("Maintained CI/CD pipelines", "GitHub Actions")
    assert M.mentions("Fine-tuned with LoRA", "fine-tuning") and not M.mentions("did fine-tuning", "LoRA")
    assert M.mentions("Scanned code with Semgrep", "SAST") and not M.mentions("ran SAST", "Semgrep")


def test_no_false_friends():
    assert not M.mentions("Benchmarked ML-DSA signatures", "machine learning")
    assert not M.mentions("Built REST APIs", "red teaming")
    assert not M.mentions("Managed stakeholders", "stakeholder communication")          # management != communication


def test_profile_synonyms_and_implies_are_added():
    mt = sy.Matcher.from_candidate({"synonyms": [["model risk", "AI model risk management"]],
                                    "implies": {"Splunk": ["SIEM"]}})
    assert mt.mentions("Owned AI model risk management reviews", "model risk")
    assert mt.mentions("Built Splunk dashboards", "SIEM") and not mt.mentions("ran a SIEM", "Splunk")
    assert mt.canonical("AI model risk management") == mt.canonical("model risk")


def test_literal_check_ignores_synonyms():
    assert M.mentions("red-team testing", "adversarial testing")
    assert not M.mentions_literally("red-team testing", "adversarial testing")
    assert M.mentions_literally("Threat-Modeling", "threat modelling")                    # spelling still counts
    assert not M.mentions_literally("Threat-modelled", "threat modelling")              # a different word form is a synonym


# ─── tailoring with synonyms ──────────────────────────────────────────────────
PROFILE = {
    "name": "T", "email": "t@example.org",
    "experience_summary": "Engineer building secure agentic systems in Python for 40+ internal services.",
    "summaries": [
        {"name": "ai security", "for": ["security", "red team", "governance"],
         "text": "Security engineer who red-team tested agentic systems in Python for 40+ internal services."},
        {"name": "ai engineer", "for": ["ai engineer", "llm engineer", "applied ai", "machine learning engineer"],
         "text": "AI engineer building agentic systems in Python with LangGraph for 40+ internal services."},
    ],
    "work_experience": [
        {"company": "Bank", "role": "Engineer", "timeline": "2024 – 2026", "technologies": ["Python", "LangGraph"],
         "highlights": ["Ran red-team testing of agentic systems with PyRIT across 40+ internal services",
                        "Built agents in LangGraph with tool calling",
                        "Set up pipelines in GitHub Actions"] + [f"Routine task number {n}" for n in range(20)]},
    ],
    "projects": [{"title": f"Project {n}", "technologies": ["Python"], "description": [f"Did project thing {n}"]} for n in range(8)],
    "core_skills": ["Python", "LangGraph", "PyRIT"] + [f"Skill{n}" for n in range(40)],
}
JD = "Applied AI Engineer. Must have adversarial testing, CI/CD and LangGraph. Python required. " * 4


def plan(**over):
    base = {"summary": "", "experience": [{"exp_index": 0, "keep": [1]}], "rewrites": [], "project_order": [0],
            "skills": ["Python"],
            "keywords": [{"term": "adversarial testing", "kind": "technical", "importance": "must"},
                         {"term": "CI/CD", "kind": "technical", "importance": "must"},
                         {"term": "LangGraph", "kind": "technical", "importance": "must"},
                         {"term": "GitHub Actions", "kind": "technical", "importance": "nice"},
                         {"term": "Kubernetes", "kind": "technical", "importance": "nice"}]}
    base.update(over)
    return json.dumps(base)


def tailor(profile=PROFILE, title="Applied AI Engineer", pages=1, **over):
    m = ct.master_cv_from_profile(profile, title, JD)
    return ct.tailor_cv(m, JD, title, "Acme", None, llm=lambda p: plan(**over), pages=pages)


def kw(r, term):
    return next(k for k in r.keywords if k["term"] == term)


def test_a_synonym_counts_as_evidence_and_the_jobs_wording_joins_skills():
    r = tailor()
    adv = kw(r, "adversarial testing")
    assert adv["evidenced"] and adv["status"] == "Demonstrated"                  # the red-team bullet came back
    assert any("red-team testing" in b for b in r.cv["experience"][0]["description"])
    assert "adversarial testing" in r.cv["skills"]                                # the job's own wording, for the ATS
    assert any("adversarial testing" in c and "your profile shows it as" in c for c in r.changes)
    assert kw(r, "CI/CD")["evidenced"] and "CI/CD" in r.cv["skills"]               # GitHub Actions proves CI/CD
    assert not kw(r, "Kubernetes")["evidenced"] and "Kubernetes" not in r.cv["skills"]


# ─── per-role summaries ───────────────────────────────────────────────────────
def test_pick_summary_by_title_then_description():
    assert ct.pick_summary(PROFILE, "LLM Engineer", "")[1] == "your 'ai engineer' summary"
    assert ct.pick_summary(PROFILE, "AI Red Team Specialist", "")[1] == "your 'ai security' summary"
    assert ct.pick_summary(PROFILE, "Analyst", "This role covers AI governance and security reviews.")[1] == "your 'ai security' summary"
    assert ct.pick_summary(PROFILE, "AI Security Engineer", "")[1] == "your 'ai security' summary"   # not 'ai engineer'
    text, src = ct.pick_summary(PROFILE, "Barista", "Make coffee.")
    assert src == "experience_summary" and text == PROFILE["experience_summary"]
    assert ct.pick_summary({"experience_summary": "x"}, "LLM Engineer", "")[1] == "experience_summary"


def test_the_chosen_summary_is_the_start_and_the_fallback():
    r = tailor(summary="")                                                         # model gives nothing usable
    assert r.cv["summary"].startswith("AI engineer building agentic systems")
    assert r.changes[0].startswith("SUMMARY started from your 'ai engineer' summary")
    r = tailor(title="AI Security Engineer, Red Team")
    assert r.cv["summary"].startswith("Security engineer who red-team tested")


def test_all_summaries_count_as_your_wording_and_never_reach_cv_json():
    # the model may reuse words from ANY of your summaries (they are yours)
    s = "AI engineer who red-team tested agentic systems in Python with LangGraph for 40+ internal services."
    r = tailor(summary=s)
    assert r.cv["summary"] == s
    for k in ("alt_summaries", "summary_source", "synonyms", "implies"):
        assert k not in r.cv
    m = ct.master_cv_from_profile(PROFILE, "LLM Engineer", JD)
    assert len(m["alt_summaries"]) == 2
    assert ct.printable(m).keys() == ct.printable(ct.master_cv_from_profile({**PROFILE, "summaries": []})).keys()


# ─── 2 pages ──────────────────────────────────────────────────────────────────
def test_cv_pages_setting():
    assert ct.cv_pages({}) == 1 and ct.cv_pages({"cv_settings": {"pages": 2}}) == 2
    assert ct.cv_pages({"cv_settings": {"pages": "2"}}) == 2 and ct.cv_pages({"cv_settings": {"pages": "x"}}) == 1
    assert ct.cv_pages({"cv_settings": {"pages": 5}}) == 2


def test_two_pages_raise_every_limit_and_reset_afterwards():
    keep = list(range(23))
    one = tailor(experience=[{"exp_index": 0, "keep": keep}], project_order=list(range(8)), skills=PROFILE["core_skills"])
    two = tailor(experience=[{"exp_index": 0, "keep": keep}], project_order=list(range(8)), skills=PROFILE["core_skills"], pages=2)
    b1, b2 = len(one.cv["experience"][0]["description"]), len(two.cv["experience"][0]["description"])
    assert b1 <= ct.LIMITS[1].bullets < b2 <= ct.LIMITS[2].bullets
    assert len(one.cv["projects"]) <= ct.LIMITS[1].projects < len(two.cv["projects"]) <= ct.LIMITS[2].projects
    assert len(one.cv["skills"]) <= ct.LIMITS[1].skills < len(two.cv["skills"]) <= ct.LIMITS[2].skills
    assert two.scores["pages"] == 2 and one.scores["pages"] == 1
    assert ct._lim() == ct.LIMITS[1]                                              # the setting does not leak


def test_pdf_render_stops_at_the_page_limit(monkeypatch):
    from backend.services import application_pack as ap
    calls = []
    pages_by_step = iter([3, 2, 1, 1])

    def fake_render(html, path):
        calls.append(html)
        return True
    monkeypatch.setattr(ap, "_render_pdf", fake_render)
    monkeypatch.setattr(ap, "pdf_facts", lambda path: {"pages": next(pages_by_step), "text_chars": 2000})
    assert ap.render_cv_pdf("<style></style>", "x.pdf", max_pages=2) and len(calls) == 2       # 3 pages -> tighten -> 2: done
    pages_by_step = iter([2, 1])
    monkeypatch.setattr(ap, "pdf_facts", lambda path: {"pages": next(pages_by_step), "text_chars": 2000})
    calls.clear()
    assert ap.render_cv_pdf("<style></style>", "x.pdf") and len(calls) == 2                     # default: one page


def test_pack_uses_pages_and_summary(tmp_path, monkeypatch):
    from backend.services import application_pack as ap
    monkeypatch.setattr(ap, "_render_pdf", lambda h, p: open(p, "wb").write(b"%PDF-1.4") or True)
    monkeypatch.setattr(ap, "pdf_facts", lambda path: {"pages": 2, "text_chars": 2000})
    monkeypatch.setattr(ap.fit_scorer, "analyze_fit", lambda *a, **k: (_ for _ in ()).throw(ap.fit_scorer.FitUnavailable("offline")))
    prof = dict(copy.deepcopy(PROFILE), cv_settings={"pages": 2})
    row = {"ID": 9, "Company": "Acme", "Job Role": "Applied AI Engineer", "Job URL": "https://acme.io/9"}
    res = ap.build_pack(row, prof, JD, base_dir=str(tmp_path), llm=lambda p: plan(), cover_letter="never")
    review = open(os.path.join(res.folder, "REVIEW.md")).read()
    assert res.max_pages == 2 and "pages (your setting" not in review                          # 2 pages is fine
    cv = json.load(open(os.path.join(res.folder, "cv.json")))
    assert cv["summary"].startswith("AI engineer") and "alt_summaries" not in cv
    res1 = ap.build_pack(dict(row, ID=10), PROFILE, JD, base_dir=str(tmp_path), llm=lambda p: plan(), cover_letter="never")
    assert "cv.pdf is 2 pages (your setting: 1)" in open(os.path.join(res1.folder, "REVIEW.md")).read()


# ─── gap report merges synonyms ───────────────────────────────────────────────
def test_gap_report_merges_synonyms_and_uses_profile_synonyms():
    from backend.services import gap_report as gr
    rows = [{"Company": "A", "ATS %": 60, "Missing Skills": "Experience with large language models"},
            {"Company": "B", "ATS %": 70, "Missing Skills": "LLMs"},
            {"Company": "C", "ATS %": 30, "Missing Skills": "Adversarial testing"}]
    rep = gr.aggregate(rows, evidence_units=["Ran red-team testing with PyRIT"])
    llm = next(g for g in rep["gaps"] if g.missing == 2)
    assert llm.near_miss == 2 and llm.label in ("LLMs", "large language models")
    adv = next(g for g in rep["gaps"] if g.label == "Adversarial testing")
    assert adv.in_profile is True                                                   # you DO show it, as red-team testing
