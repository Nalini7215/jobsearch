"""Offline tests: JD-matched, balanced tailoring (typed keywords, soft skills only where evidenced, coverage + scores)."""

import copy
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from backend.services import cv_tailor as ct  # noqa: E402

PROFILE = {
    "name": "Test Person", "email": "t@example.org",
    "experience_summary": "Backend engineer building secure APIs in Python for 40+ internal services at a large bank.",
    "education": [{"institution": "UCL", "degree": "MSc Information Security", "timeline": "Sep 2026 - Present"}],
    "work_experience": [
        {"company": "Bank", "role": "Software Engineer", "timeline": "Jan 2024 – Aug 2026", "technologies": ["Python", "FastAPI"],
         "highlights": ["Built secure REST APIs in Python serving 40+ internal services",
                        "Presented technology risk findings to stakeholders in monthly reviews",
                        "Ran threat modelling workshops for 6 product teams",
                        "Kept the team wiki tidy",
                        "Migrated CI pipelines to GitHub Actions"],
         "soft_skills": ["stakeholder communication", "mentoring"]},
        {"company": "Startup", "role": "Intern", "timeline": "Jun 2023 – Dec 2023", "technologies": ["Java"],
         "highlights": ["Wrote unit tests in Java", "Organised the office party"]},
    ],
    "projects": [
        {"title": "Chess engine", "technologies": ["C++"], "description": "Alpha-beta search engine"},
        {"title": "Notes app", "technologies": ["React"], "description": "Personal notes app"},
        {"title": "RAG security testbed", "technologies": ["LangChain", "Python"],
         "description": ["Tested prompt injection attacks against a RAG pipeline", "Measured guardrail bypass rates"],
         "soft_skills": ["collaboration"]},
    ],
    "core_skills": ["Python", "FastAPI", "Java", "C++", "React", "LangChain", "Threat Modelling", "GitHub Actions"],
}
JD = ("AI Security Engineer. Must have Python, threat modelling and prompt injection testing experience. You will present "
      "findings to stakeholders and mentor junior engineers. Kubernetes is a plus. Knowledge of AI governance required. " * 3)

KEYWORDS = [
    {"term": "Python", "kind": "technical", "importance": "must"},
    {"term": "threat modelling", "kind": "technical", "importance": "must"},
    {"term": "prompt injection", "kind": "technical", "importance": "must"},
    {"term": "stakeholders", "kind": "soft", "importance": "must"},
    {"term": "mentoring", "kind": "soft", "importance": "nice"},
    {"term": "Kubernetes", "kind": "technical", "importance": "nice"},
    {"term": "AI governance", "kind": "domain", "importance": "must"},
]


def plan(**over):
    base = {
        "summary": "Backend engineer building secure APIs in Python for 40+ internal services, with threat modelling for product teams.",
        "experience": [{"exp_index": 0, "keep": [0, 3]}, {"exp_index": 1, "keep": [0]}],   # leaves out threat modelling + stakeholders
        "rewrites": [], "project_order": [0, 1], "skills": ["Python", "FastAPI"],          # leaves out the RAG project
        "keywords": KEYWORDS,
    }
    base.update(over)
    return json.dumps(base)


def tailor(profile=PROFILE, **over):
    return ct.tailor_cv(ct.master_cv_from_profile(profile), JD, "AI Security Engineer", "Acme", None, llm=lambda p: plan(**over))


def kw(result, term):
    return next(k for k in result.keywords if k["term"].lower() == term.lower())


def test_typed_keywords_are_parsed_and_old_string_keywords_still_work():
    items = ct.parse_keywords(["Python", "stakeholder management", {"term": "AI governance", "kind": "domain", "importance": "nice"},
                               {"term": "python", "kind": "soft"}])
    assert [i["term"] for i in items] == ["Python", "stakeholder management", "AI governance"]          # de-duplicated
    assert items[0]["kind"] == "technical" and items[1]["kind"] == "soft" and items[1]["importance"] == "must"
    assert items[2] == {"term": "AI governance", "kind": "domain", "importance": "nice"}


def test_left_out_evidence_is_brought_back_for_must_have_keywords():
    r = tailor()
    bullets = r.cv["experience"][0]["description"]
    assert any("threat modelling" in b.lower() for b in bullets)                     # bullet 2 came back
    assert any("stakeholders" in b.lower() for b in bullets)                         # bullet 1 came back (soft skill shown)
    assert "RAG security testbed" in [p["title"] for p in r.cv["projects"]]          # project added for prompt injection
    assert kw(r, "prompt injection")["status"] == "Demonstrated" and "projects" in kw(r, "prompt injection")["sections"]
    assert any(c.startswith("BALANCE") for c in r.changes)


def test_when_the_page_is_full_a_bullet_with_no_job_keyword_is_swapped_out():
    p = copy.deepcopy(PROFILE)
    p["work_experience"][0]["highlights"] += [f"Filler task number {n}" for n in range(12)]
    keep0 = [0, 3] + list(range(5, 17))                                              # 14 bullets: page full
    r = tailor(profile=p, experience=[{"exp_index": 0, "keep": keep0[:13]}, {"exp_index": 1, "keep": [0]}])
    bullets = r.cv["experience"][0]["description"]
    assert sum(len(e["description"]) for e in r.cv["experience"]) <= ct.MAX_BULLETS_TOTAL
    assert any("threat modelling" in b.lower() for b in bullets)
    assert any("swapped in" in c for c in r.changes)
    assert "Built secure REST APIs in Python serving 40+ internal services" in bullets   # a keyword bullet is never swapped out


def test_evidenced_technical_keywords_join_the_skills_section_but_soft_skills_never_do():
    r = tailor(skills=["Python"])
    low = [s.lower() for s in r.cv["skills"]]
    assert "threat modelling" in low and low.index("threat modelling") < low.index("java")   # job skills first
    assert not any("stakeholder" in s or "mentor" in s for s in low)
    assert "kubernetes" not in low and "ai governance" not in low                          # no evidence: never added
    assert len(r.cv["skills"]) <= ct.MAX_SKILLS


def test_a_soft_skill_can_only_be_introduced_where_the_role_evidences_it():
    bad ="Wrote unit tests in Java, mentoring other interns"                         # Intern role declares no mentoring
    r = tailor(rewrites=[{"section": "experience", "exp_index": 1, "bullet_index": 0, "new_text": bad}])
    assert bad not in r.cv["experience"][1]["description"]
    assert any("does not show" in w for w in r.warnings)


def test_declared_soft_skill_rewording_is_accepted():
    ok = "Built secure REST APIs in Python serving 40+ internal services; mentoring"
    r = tailor(rewrites=[{"section": "experience", "exp_index": 0, "bullet_index": 0, "new_text": ok}])
    assert ok in r.cv["experience"][0]["description"]
    assert any(c.startswith("REWORDED") for c in r.changes)


def test_project_bullets_can_be_reworded_and_are_verified():
    ok = "Tested prompt injection attacks against a RAG pipeline using LangChain"
    r = tailor(project_order=[2, 0], rewrites=[{"section": "project", "exp_index": 2, "bullet_index": 0, "new_text": ok}])
    rag = next(p for p in r.cv["projects"] if p["title"] == "RAG security testbed")
    assert ok in rag["description"]
    bad = "Tested prompt injection attacks against 500 RAG pipelines on Kubernetes"
    r = tailor(project_order=[2, 0], rewrites=[{"section": "project", "exp_index": 2, "bullet_index": 0, "new_text": bad}])
    rag = next(p for p in r.cv["projects"] if p["title"] == "RAG security testbed")
    assert bad not in rag["description"] and any("project RAG security testbed" in w for w in r.warnings)


def test_rewrites_are_capped():
    many = [{"section": "experience", "exp_index": 0, "bullet_index": 0, "new_text": f"x{n}"} for n in range(20)]
    r = tailor(rewrites=many)
    assert len([w for w in r.warnings if "Reworded bullet rejected" in w]) <= ct.MAX_REWRITES


def test_scattered_words_do_not_count_as_evidence():
    # 'AI' and 'governance' never appear together on one line of the profile
    p = copy.deepcopy(PROFILE)
    p["projects"][2]["description"].append("Wrote AI test harnesses")
    p["work_experience"][0]["highlights"].append("Followed the bank's data governance rules")
    r = tailor(profile=p)
    assert not kw(r, "AI governance")["evidenced"] and kw(r, "AI governance")["status"] == "Gap"


def test_scores_before_after_and_ceiling():
    r = tailor()
    s = r.scores
    assert s["after"] >= s["before"] and s["after"] <= s["ceiling"] <= 100
    # gaps: Kubernetes (nice=1) + AI governance (must=3) of total 3+3+3+3+1+1+3 = 17 -> ceiling 13/17
    assert s["ceiling"] == round(100 * 13 / 17)
    assert set(s["must_gaps"]) == {"AI governance"}
    assert s["balance"]["soft"]["asked"] == 2 and s["balance"]["technical"]["asked"] == 4
    assert s["per_section"]["experience"] >= 2


def test_soft_skill_evidenced_only_by_declaration_gets_a_suggestion_not_a_fake_claim():
    r = tailor()
    m = kw(r, "mentoring")
    assert m["evidenced"] and m["status"] in ("Not shown", "Listed only")
    assert any("mentoring" in s and "declared for Software Engineer at Bank" in s for s in r.suggestions)
    assert "mentoring" not in ct.cv_text(r.cv).lower()


def test_changes_md_shows_match_table_and_what_only_you_can_fix():
    r = tailor()
    md = ct.render_changes_md(r, "AI Security Engineer", "Acme")
    assert "## JD match" in md and f"JD match of this CV: {r.scores['after']}%" in md
    assert "| Job keyword | Type | Must/Nice |" in md and "| prompt injection | technical | must | yes |" in md
    assert "## What only you can fix" in md and "AI governance" in md
    assert "Nothing here was invented" in md


def test_soft_skills_are_evidence_only_and_never_printed():
    from backend.services import application_pack as ap
    m = ct.master_cv_from_profile(PROFILE)
    assert m["experience"][0]["soft_skills"] == ["stakeholder communication", "mentoring"]
    html = ap.render_cv_html(m)
    assert "stakeholder communication" not in html and "mentoring" not in html


# ─── the pack shows the score ─────────────────────────────────────────────────
def test_pack_review_manifest_and_result_carry_the_jd_match(tmp_path, monkeypatch):
    from backend.services import application_pack as ap

    def render(html_text, path):
        with open(path, "wb") as f:
            f.write(b"%PDF-1.4 stub")
        return True
    monkeypatch.setattr(ap, "_render_pdf", render)
    monkeypatch.setattr(ap.fit_scorer, "analyze_fit", lambda *a, **k: (_ for _ in ()).throw(ap.fit_scorer.FitUnavailable("offline")))
    row = {"ID": 3, "Company": "Acme", "Job Role": "AI Security Engineer", "Job URL": "https://acme.io/jobs/3"}
    res = ap.build_pack(row, PROFILE, JD, base_dir=str(tmp_path), llm=lambda p: plan(), cover_letter="never")
    assert res.cv_match is not None and res.cv_match <= res.cv_match_ceiling
    review = open(os.path.join(res.folder, "REVIEW.md")).read()
    assert f"JD match of this CV: {res.cv_match}%" in review and "Must-have gaps: AI governance" in review
    manifest = json.load(open(os.path.join(res.folder, "manifest.json")))
    assert manifest["jd_match"]["after"] == res.cv_match
    cv = json.load(open(os.path.join(res.folder, "cv.json")))
    assert any("threat modelling" in b.lower() for b in cv["experience"][0]["description"])
