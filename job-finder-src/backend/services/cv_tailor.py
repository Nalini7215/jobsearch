"""
cv_tailor.py - tailor the CV to one job without inventing anything.

The model never writes a free-form CV. It returns a PLAN over your own material:
  * which of your existing bullets to keep, and in what order        (by index)
  * how to order your skills                                          (names must be in your profile)
  * a retargeted summary                                              (validated)
  * a few rewordings of single experience or project bullets          (validated)
  * the job's key terms, each typed technical / soft / domain and must / nice

Everything is then CHECKED IN CODE against your profile text. Anything that cannot be verified is thrown away
and the original wording is kept, so the result can only re-order, trim and re-phrase what is already true.

After the plan is applied, a deterministic BALANCING pass makes sure every job keyword you can evidence is
actually visible where a recruiter looks for it:
  * a keyword you evidence only in a bullet or project that the plan left out brings that bullet/project back
    (swapping out a kept bullet that shows no job keyword when the page is full),
  * a technical or domain keyword you evidence goes into the Skills section too (it is never added there unless
    an individual line of your profile shows it),
  * soft skills are never put in the Skills list; they must be SHOWN in an experience or project bullet, and a
    rewording may only introduce a soft skill into a role or project that evidences it (in its own bullets or in
    the `soft_skills` list you declare for that role/project in candidate_profile.json).

Finally the CV is scored against the job's keywords: where each keyword appears (summary / experience / projects /
skills), a JD match % before and after tailoring, and the best score your evidence allows.

Rules enforced:
  - every role, company, date and degree is copied from your profile untouched (no role is ever dropped; each keeps >= 1 bullet)
  - a reworded bullet / the summary may only contain numbers that appear in your profile text, and only
    technology-like names (LangGraph, PyTorch, GPT-4, C++, AWS...) that appear in your profile text
  - a keyword counts as evidenced only if ONE line of your profile shows it (not words scattered across the profile)
  - a skill is shown only if your profile shows it
"""

import contextvars
import copy
import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import fit_scorer
from .synonyms import Matcher, DEFAULT as _DEFAULT_MATCHER

PROMPT_VERSION = "t2"
MAX_BULLETS_TOTAL = 14      # one-page limits (the default)
MAX_SKILLS = 24
MAX_PROJECTS = 4
MAX_REWRITES = 6


@dataclass(frozen=True)
class Limits:
    bullets: int
    skills: int
    projects: int
    rewrites: int


LIMITS = {1: Limits(MAX_BULLETS_TOTAL, MAX_SKILLS, MAX_PROJECTS, MAX_REWRITES),
          2: Limits(bullets=24, skills=40, projects=7, rewrites=8)}
_ACTIVE_LIMITS: contextvars.ContextVar = contextvars.ContextVar("cv_limits", default=LIMITS[1])
_ACTIVE_MATCHER: contextvars.ContextVar = contextvars.ContextVar("cv_matcher", default=_DEFAULT_MATCHER)


def _lim() -> Limits:
    return _ACTIVE_LIMITS.get()


def _m(text: str, term: str) -> bool:
    """Does `text` show `term`? Spelling variants, synonyms and one-way implications count (see synonyms.py)."""
    return _ACTIVE_MATCHER.get().mentions(text, term)


def cv_pages(candidate: Optional[dict]) -> int:
    """1 or 2, from candidate_profile.json -> candidate.cv_settings.pages (default 1)."""
    try:
        n = int(((candidate or {}).get("cv_settings") or {}).get("pages") or 1)
    except (TypeError, ValueError):
        n = 1
    return 2 if n >= 2 else 1


def matcher_for(master_or_candidate: Optional[dict]) -> Matcher:
    """Built-in synonyms plus the profile's own `synonyms` / `implies`."""
    return Matcher.from_candidate(master_or_candidate or {})
MAX_JD_CHARS = 6000
_PLACEHOLDER_LINKS = ("janedoe", "example.com", "yourname", "your-name", "username")

KINDS = ("technical", "soft", "domain")
IMPORTANCE_WEIGHT = {"must": 3, "nice": 1}
# credit a keyword earns by where it is visible: shown in a bullet beats merely listed
STATUS_VALUE = {"Demonstrated": 1.0, "Listed only": 0.6, "Not shown": 0.0, "Gap": 0.0}
SECTIONS = ("summary", "experience", "projects", "skills")
_SOFT_HINTS = ("communicat", "stakeholder", "leadership", "lead ", "teamwork", "team work", "collaborat", "mentor",
               "ownership", "problem solving", "problem-solving", "presentation", "present ", "negotiat", "adaptab",
               "attention to detail", "time management", "written", "verbal", "interpersonal", "influenc", "initiative",
               "curiosity", "self-motivat", "organis", "organiz", "prioritis", "prioritiz", "critical thinking",
               "decision making", "decision-making", "customer focus", "client facing", "client-facing")


class TailorUnavailable(RuntimeError):
    """The model could not produce a usable plan; the master CV is used unchanged."""


@dataclass
class TailoredCV:
    cv: Dict[str, Any]
    changes: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    keywords: List[Dict[str, Any]] = field(default_factory=list)   # {term, kind, importance, evidenced, before, after, sections, status}
    tailored: bool = True
    scores: Dict[str, Any] = field(default_factory=dict)          # {before, after, ceiling, balance...}
    suggestions: List[str] = field(default_factory=list)           # things only YOU can fix (wording, real gaps)


# ─── master CV from the profile ───────────────────────────────────────────────
def _split_timeline(text: str):
    parts = re.split(r"\s*[–—-]\s*|\s+to\s+", str(text or "").strip(), maxsplit=1)
    return (parts[0].strip(), parts[1].strip() if len(parts) > 1 else "Present")


def _str_list(v: Any) -> List[str]:
    if isinstance(v, str):
        return [s.strip() for s in v.split(",") if s.strip()]
    return [str(x).strip() for x in (v or []) if str(x).strip()]


# keys that travel with the master CV as evidence / settings but are never printed and never written to cv.json
_HIDDEN = ("alt_summaries", "summary_source", "synonyms", "implies")


def _summary_options(candidate: dict) -> List[Dict[str, Any]]:
    """candidate.summaries: [{"for": ["ai security", "red team"], "text": "..."}, ...] (invalid entries ignored)."""
    out = []
    for i, s in enumerate(candidate.get("summaries") or []):
        if isinstance(s, dict) and str(s.get("text") or "").strip():
            terms = s.get("for") or s.get("match") or []
            terms = [terms] if isinstance(terms, str) else [str(t) for t in terms if str(t).strip()]
            out.append({"for": terms, "text": str(s["text"]).strip(), "name": str(s.get("name") or (terms[0] if terms else f"summary {i + 1}"))})
    return out


def pick_summary(candidate: dict, title: str = "", jd_text: str = "", matcher: Optional[Matcher] = None) -> Tuple[str, str]:
    """
    The summary that fits this job best, and where it came from.

    Each entry in `summaries` lists the job phrases it is `for` (whole phrase, synonyms count). A phrase in the job
    TITLE scores 3, in the description 1.
    The highest score wins (ties: the earlier entry). With no match, or no `summaries`, `experience_summary` is used.
    """
    default = str(candidate.get("experience_summary") or candidate.get("summary") or "")
    opts = _summary_options(candidate)
    if not opts or not (title or jd_text):
        return default, "experience_summary"
    mt = matcher or Matcher.from_candidate(candidate)
    best, best_score = None, 0
    for o in opts:
        score = sum(3 * mt.mentions_phrase(title or "", t) + mt.mentions_phrase(jd_text or "", t) for t in o["for"])
        if score > best_score:
            best, best_score = o, score
    if best is None:
        return default, "experience_summary"
    return best["text"], f"your '{best['name']}' summary"


def master_cv_from_profile(candidate: dict, title: str = "", jd_text: str = "") -> Dict[str, Any]:
    """The un-tailored CV: exactly the profile's content in CV shape (this is what tailoring starts from).

    `soft_skills` on a role or project is carried along as EVIDENCE only; it is never printed on the CV.
    With a job `title` / `jd_text`, the best-fitting entry of `summaries` becomes the starting summary; all your
    summaries count as your own wording (evidence) either way.
    """
    links = [str(candidate[k]) for k in ("linkedin", "github", "portfolio")
             if candidate.get(k) and not any(p in str(candidate[k]).lower() for p in _PLACEHOLDER_LINKS)]
    phone = str(candidate.get("phone") or "")
    skills: List[str] = []
    for key in ("core_skills", "skills"):
        v = candidate.get(key)
        if isinstance(v, list):
            skills += [str(s) for s in v]
        elif isinstance(v, dict):
            for k, vals in v.items():
                skills += [str(x) for x in vals] if isinstance(vals, list) else []
    for vals in (candidate.get("skill_categories") or {}).values():
        skills += [str(x) for x in vals]

    experience = []
    for e in candidate.get("work_experience") or candidate.get("experience") or []:
        if not isinstance(e, dict):
            continue
        start, end = (e.get("start_date"), e.get("end_date") or "Present") if e.get("start_date") else _split_timeline(e.get("timeline"))
        experience.append({"company": e.get("company", ""), "role": e.get("role") or e.get("title", ""),
                           "start_date": start, "end_date": end,
                           "technologies": ", ".join(map(str, e.get("technologies") or [])),
                           "description": [str(b) for b in fit_scorer._bullets(e)],
                           "soft_skills": _str_list(e.get("soft_skills"))})
    education = []
    for e in candidate.get("education") or []:
        if isinstance(e, dict):
            start, end = _split_timeline(e.get("timeline")) if e.get("timeline") else (e.get("start_date", ""), e.get("graduation_date", ""))
            education.append({"institution": e.get("institution", ""), "degree": e.get("degree", ""), "field_of_study": "",
                              "start_date": start, "graduation_date": end})
    projects = []
    for p in candidate.get("projects") or []:
        if isinstance(p, dict):
            desc = p.get("description")
            projects.append({"title": p.get("title", ""), "technologies": [str(t) for t in p.get("technologies") or []],
                             "description": [str(d) for d in desc] if isinstance(desc, list) else ([str(desc)] if desc else []),
                             "soft_skills": _str_list(p.get("soft_skills"))})
    summary, source = pick_summary(candidate, title, jd_text)
    alt = [o["text"] for o in _summary_options(candidate)]
    default = str(candidate.get("experience_summary") or candidate.get("summary") or "")
    if default:
        alt.append(default)
    cv = {
        "name": candidate.get("name", ""), "email": candidate.get("email", ""),
        "phone": "" if phone.strip().lower() in ("", "not provided") else phone, "links": links,
        "summary": summary,
        "experience": experience, "education": education, "projects": projects,
        "skills": list(dict.fromkeys(skills)),
    }
    extra = {"alt_summaries": [a for a in dict.fromkeys(alt) if a != summary], "summary_source": source,
             "synonyms": candidate.get("synonyms") if isinstance(candidate.get("synonyms"), list) else [],
             "implies": candidate.get("implies") if isinstance(candidate.get("implies"), dict) else {}}
    cv.update({k: v for k, v in extra.items() if v})
    return cv


def printable(cv: Dict[str, Any]) -> Dict[str, Any]:
    """The CV without evidence-only / settings keys (what goes into cv.json)."""
    return {k: v for k, v in cv.items() if k not in _HIDDEN}


def cv_text(cv: Dict[str, Any]) -> str:
    """Everything an ATS parser would read from the CV (declared soft_skills are evidence only, not printed)."""
    parts = [cv.get("summary", ""), " ".join(cv.get("skills") or [])]
    for e in cv.get("experience", []):
        parts += [e.get("company", ""), e.get("role", ""), e.get("technologies", "")] + list(e.get("description", []))
    for p in cv.get("projects", []):
        parts += [p.get("title", ""), " ".join(p.get("technologies", []))] + list(p.get("description", []))
    for e in cv.get("education", []):
        parts += [e.get("institution", ""), e.get("degree", "")]
    return "\n".join(str(x) for x in parts if x)


def evidence_units(cv: Dict[str, Any]) -> List[str]:
    """Each separate line of evidence in the profile. A keyword is evidenced only if ONE of these shows it."""
    units = [cv.get("summary", "")] + list(cv.get("alt_summaries") or []) + list(cv.get("skills") or [])
    for e in cv.get("experience", []):
        units += [e.get("role", "")] + [t.strip() for t in str(e.get("technologies", "")).split(",")]
        units += list(e.get("description", [])) + list(e.get("soft_skills", []) or [])
    for p in cv.get("projects", []):
        units += [p.get("title", "")] + list(p.get("technologies", [])) + list(p.get("description", [])) + list(p.get("soft_skills", []) or [])
    for e in cv.get("education", []):
        units += [e.get("degree", "")]
    return [str(u) for u in units if str(u).strip()]


def evidence_text(cv: Dict[str, Any]) -> str:
    """The words the profile may be re-phrased with: visible CV text plus declared soft skills."""
    soft = [s for e in cv.get("experience", []) for s in e.get("soft_skills", []) or []]
    soft += [s for p in cv.get("projects", []) for s in p.get("soft_skills", []) or []]
    soft += list(cv.get("alt_summaries") or [])
    return cv_text(cv) + ("\n" + "\n".join(soft) if soft else "")


def _evidenced(units: List[str], term: str) -> bool:
    return any(_m(u, term) for u in units)


# ─── verification helpers ─────────────────────────────────────────────────────
_NUM = re.compile(r"\d[\d,.]*%?")
_TECH = re.compile(r"\b(?:[A-Z]{2,}[A-Za-z0-9]*|[A-Za-z]+[A-Z][A-Za-z0-9]+|[A-Za-z]+[0-9][A-Za-z0-9.\-]*|[A-Za-z0-9]+(?:\+\+|#))")


def _numbers(text: str) -> set:
    return {n.strip(".,") for n in _NUM.findall(text or "") if len(n.strip(".,")) >= 1}


def _has_word(text_lower: str, token: str) -> bool:
    return re.search(rf"(?<![a-z0-9]){re.escape(token.lower())}(?![a-z0-9])", text_lower) is not None


def _unsupported(new_text: str, allowed_text: str) -> List[str]:
    """Numbers / technology-like names in `new_text` that do not appear in `allowed_text`."""
    low = allowed_text.lower()
    bad = [n for n in sorted(_numbers(new_text)) if n not in _numbers(allowed_text)]
    for tok in _TECH.findall(new_text):
        if not _has_word(low, tok):
            bad.append(tok)
    return list(dict.fromkeys(bad))


_FLUFF = ("highly motivated", "passionate", "proven ability", "proven track record", "results-driven", "results driven",
          "fast-paced", "dynamic", "leveraging", "synergy", "self-starter", "team player", "hard-working", "hardworking",
          "detail-oriented", "go-getter", "think outside", "driving adoption", "cross-disciplinary", "cross-functional",
          "high-impact", "world-class", "cutting-edge")
# neutral long words a faithful rewording may use even if the profile never spells them out
_NEUTRAL = {"across", "through", "within", "between", "toward", "towards", "around", "during", "building", "builds", "designed",
            "designing", "developed", "developing", "engineer", "engineering", "experience", "experienced", "systems", "production",
            "applied", "focused", "strong", "background", "ability", "projects", "product", "research", "software", "solutions",
            "machine", "learning", "models", "analysis", "delivered", "delivering", "scalable", "enterprise", "improved", "improving"}


def _stem(word: str) -> str:
    return re.sub(r"[^a-z]", "", word.lower())[:5]


def _vocab(text: str) -> set:
    return {_stem(w) for w in re.findall(r"[A-Za-z][A-Za-z\-']+", text or "")}


def _off_vocabulary(new_text: str, allowed_text: str) -> List[str]:
    """Longer words in `new_text` that the profile never uses (a sign the model added wording of its own)."""
    allowed = _vocab(allowed_text)
    bad = []
    for w in re.findall(r"[A-Za-z][A-Za-z\-']{5,}", new_text or ""):
        if w.lower() in _NEUTRAL or _stem(w) in allowed:
            continue
        bad.append(w)
    return list(dict.fromkeys(bad))


def _problems_with_prose(new_text: str, allowed_text: str, unevidenced_keywords: List[str], original: Optional[str] = None) -> List[str]:
    """Everything wrong with a model-written summary / rewording. Empty list = acceptable."""
    probs: List[str] = []
    low = new_text.lower()
    probs += [f"filler '{f}'" for f in _FLUFF if f in low]
    off = _off_vocabulary(new_text, allowed_text)
    if off:
        probs.append("wording not in your profile: " + ", ".join(off[:6]))
    probs += [f"mentions '{k}' which your profile does not evidence" for k in unevidenced_keywords if _m(low, k)]
    probs += [f"adds {x}" for x in _unsupported(new_text, allowed_text)]
    if original is not None:
        lost = [n for n in sorted(_numbers(original)) if n not in _numbers(new_text)]
        if lost:
            probs.append("drops the numbers " + ", ".join(lost))
    return probs


def _soft_skill_problems(new_text: str, original: str, own_text: str, soft_terms: List[str]) -> List[str]:
    """A rewording may only bring in a soft skill that THIS role / project evidences (its bullets or declared soft_skills)."""
    low, orig_low, own_low = new_text.lower(), original.lower(), own_text.lower()
    return [f"adds the soft skill '{t}' which this role/project does not show" for t in soft_terms
            if _m(low, t) and not _m(orig_low, t) and not _m(own_low, t)]


# ─── keywords from the plan ───────────────────────────────────────────────────
def guess_kind(term: str) -> str:
    low = f" {term.lower()} "
    return "soft" if any(h in low for h in _SOFT_HINTS) else "technical"


def parse_keywords(raw: Any) -> List[Dict[str, str]]:
    """Plan keywords as [{term, kind, importance}]. Accepts plain strings (older plans) or objects."""
    out: Dict[str, Dict[str, str]] = {}
    for k in raw or []:
        if isinstance(k, dict):
            term = str(k.get("term") or "").strip()
            kind = str(k.get("kind") or "").strip().lower()
            imp = str(k.get("importance") or "").strip().lower()
        else:
            term, kind, imp = str(k or "").strip(), "", ""
        if not term or term.lower() in out:
            continue
        out[term.lower()] = {"term": term, "kind": kind if kind in KINDS else guess_kind(term),
                             "importance": imp if imp in IMPORTANCE_WEIGHT else "must"}
    return list(out.values())[:20]


# ─── the plan ─────────────────────────────────────────────────────────────────
def _schema():
    from pydantic import BaseModel

    class ExpPlan(BaseModel):
        exp_index: int
        keep: List[int]

    class Rewrite(BaseModel):
        section: str          # "experience" | "project"
        exp_index: int        # role index, or project index when section == "project"
        bullet_index: int
        new_text: str

    class Keyword(BaseModel):
        term: str
        kind: str             # technical | soft | domain
        importance: str       # must | nice

    class TailorPlan(BaseModel):
        summary: str
        experience: List[ExpPlan]
        rewrites: List[Rewrite]
        project_order: List[int]
        skills: List[str]
        keywords: List[Keyword]

    return TailorPlan


def _default_llm(prompt: str) -> str:
    return fit_scorer._default_llm(prompt, _schema())


def _numbered(cv: Dict[str, Any]) -> str:
    out = []
    for i, e in enumerate(cv["experience"]):
        out.append(f"[exp {i}] {e['role']} at {e['company']} ({e['start_date']} - {e['end_date']})")
        out += [f"    ({j}) {b}" for j, b in enumerate(e["description"])]
        if e.get("soft_skills"):
            out.append("    soft skills this role shows: " + ", ".join(e["soft_skills"]))
    out.append("PROJECTS:")
    for i, p in enumerate(cv["projects"]):
        tech = f" [{', '.join(p.get('technologies') or [])}]" if p.get("technologies") else ""
        out.append(f"[proj {i}] {p['title']}{tech}")
        out += [f"    ({j}) {d}" for j, d in enumerate(p["description"])]
        if p.get("soft_skills"):
            out.append("    soft skills this project shows: " + ", ".join(p["soft_skills"]))
    out.append("SKILLS: " + ", ".join(cv["skills"]))
    return "\n".join(out)


def _build_prompt(master: Dict[str, Any], jd_text: str, title: str, company: str, level: Optional[str], feedback: str = "") -> str:
    seeking = f"The candidate is applying for a {level}-level role. " if level and level != "any" else ""
    return f"""You tailor a CV to ONE job by choosing, ordering and lightly re-phrasing the candidate's EXISTING material. {seeking}
You may NOT add experience, skills, tools, employers, numbers or claims that are not already in the CV below.
Aim for a BALANCED CV: the job's technical requirements should be visible in the experience bullets, the projects AND the
skills list; the soft skills the job asks for should be SHOWN in experience/project bullets (never just listed).

Return JSON:
- keywords: the 10-15 most important requirements THIS JOB asks for (whether or not the candidate has them), each as
  {{"term": short skill/tool/term as the job writes it, "kind": "technical" (tools, languages, methods) | "soft"
  (communication, stakeholder management, leadership, collaboration...) | "domain" (industry/field knowledge such as
  risk management, AI governance, financial services), "importance": "must" (required) | "nice" (preferred)}}.
- summary: a 2-3 sentence professional summary (max 55 words) aimed at this job, built ONLY from facts in the CV. Lead
  with the candidate's strongest evidence for the job's MUST-have technical requirements, and mention one soft skill
  only if a role or project shows it. Reuse the CV's own words. No first person, no numbers or tool names that are not in
  the CV, and NO filler such as "highly motivated", "passionate", "proven", "dynamic", "leveraging", "fast-paced". Do not
  call the candidate a "student" unless the CV says so. Do not mention job keywords the candidate has no evidence for.
- experience: for EVERY role (exp_index 0..N) the list `keep` of bullet indices to show, most relevant to the job first.
  Keep at least 1 bullet per role. Prefer bullets that show a must-have requirement; drop bullets irrelevant to this job.
- rewrites: optional, at most {_lim().rewrites}. Re-phrase ONE existing bullet so the job's relevant terms come first.
  section "experience" uses (exp_index = role, bullet_index); section "project" uses (exp_index = project index,
  bullet_index). The rewrite must stay exactly as true and specific: KEEP every number and tool name of the original, use
  only words already in the CV, add no new claim. You MAY surface a soft skill (e.g. "stakeholder", "mentored") only in a
  role or project listed as showing it. When in doubt, do not rewrite.
- project_order: indices of the projects most relevant to this job, best first (max {_lim().projects}); omit irrelevant ones.
- skills: the CV's skills reordered so the ones this job asks for come first. Use only skills from the SKILLS list.

JOB: {title} at {company}
JOB DESCRIPTION:
{jd_text[:MAX_JD_CHARS]}

CANDIDATE CV (numbers in brackets are the indices to use):
{_numbered(master)}
{feedback}"""


def _call_plan(master, jd_text, title, company, level, llm, feedback=""):
    try:
        raw = (llm or _default_llm)(_build_prompt(master, jd_text, title, company, level, feedback))
        plan = json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", str(raw).strip()))
        if not isinstance(plan, dict):
            raise ValueError("plan is not a JSON object")
        return plan
    except Exception as e:
        raise TailorUnavailable(f"tailoring failed: {type(e).__name__}: {str(e)[:120]}") from e


def tailor_cv(master: Dict[str, Any], jd_text: str, title: str = "", company: str = "", level: Optional[str] = None,
              llm: Optional[Callable[[str], str]] = None, pages: int = 1) -> TailoredCV:
    """
    Return the CV tailored to the job, or raise TailorUnavailable. Every claim is verified in code. If the model's first
    plan has parts that fail verification, it is asked ONCE to fix them (told exactly what was wrong); whatever still fails
    is dropped and your original wording is kept. `pages` (1 or 2) sets how many bullets / projects / skills fit.
    """
    if len((jd_text or "").strip()) < 100:
        raise TailorUnavailable("job description too short to tailor to")
    t_lim = _ACTIVE_LIMITS.set(LIMITS[2 if pages and int(pages) >= 2 else 1])
    t_mt = _ACTIVE_MATCHER.set(matcher_for(master))
    try:
        result = _tailor(master, jd_text, title, company, level, llm)
    finally:
        _ACTIVE_LIMITS.reset(t_lim)
        _ACTIVE_MATCHER.reset(t_mt)
    result.cv = printable(result.cv)
    if master.get("summary_source") and master["summary_source"] != "experience_summary":
        result.changes.insert(0, f"SUMMARY started from {master['summary_source']} (the best fit for this job).")
    result.scores["pages"] = 2 if pages and int(pages) >= 2 else 1
    return result


def _tailor(master, jd_text, title, company, level, llm) -> "TailoredCV":
    plan = _call_plan(master, jd_text, title, company, level, llm)
    result, problems = _apply_plan(master, plan)
    if problems:
        feedback = ("\nYOUR PREVIOUS PLAN HAD THESE PROBLEMS; fix them (or omit that part):\n" + "\n".join(f"- {p}" for p in problems))
        try:
            plan2 = _call_plan(master, jd_text, title, company, level, llm, feedback)
            result2, problems2 = _apply_plan(master, plan2)
            if len(problems2) < len(problems):
                result, problems = result2, problems2
        except TailorUnavailable:
            pass
    return result


def _apply_plan(master: Dict[str, Any], plan: Dict[str, Any]):
    """Verify `plan` against the profile and build the tailored CV. Returns (TailoredCV, list of problems found)."""
    base_text = evidence_text(master)
    units = evidence_units(master)
    cv = copy.deepcopy(master)
    changes: List[str] = []
    warnings: List[str] = []

    kw_items = parse_keywords(plan.get("keywords"))
    for k in kw_items:
        k["evidenced"] = _evidenced(units, k["term"])
    unevidenced = [k["term"] for k in kw_items if not k["evidenced"]]
    soft_terms = [k["term"] for k in kw_items if k["kind"] == "soft" and k["evidenced"]]

    # ── summary ──
    problems: List[str] = []                      # fed back to the model once, so it can fix them
    new_sum = str(plan.get("summary") or "").strip()
    words = len(new_sum.split())
    sum_probs = _problems_with_prose(new_sum, base_text, unevidenced) if new_sum else []
    headline = _numbers(master["summary"])
    if new_sum and headline and not (headline & _numbers(new_sum)):
        sum_probs.append("drops the proof point in your original summary (" + ", ".join(sorted(headline)) + ")")   # keep the strongest evidence
    if not new_sum or words < 12 or words > 70:
        warnings.append(f"Model summary rejected (length {words} words); kept your original summary.")
        problems.append(f"summary has {words} words; it must be 12-70")
    elif sum_probs:
        warnings.append(f"Model summary rejected ({'; '.join(sum_probs[:4])}); kept your original summary.")
        problems.append("summary: " + "; ".join(sum_probs[:4]))
    elif new_sum != master["summary"]:
        cv["summary"] = new_sum
        changes.append(f"SUMMARY rewritten for this job.\n    before: {master['summary']}\n    after:  {new_sum}")

    # ── collect rewrites (experience + project bullets), capped ──
    rewrites: Dict[Tuple[str, int, int], str] = {}
    for r in plan.get("rewrites") or []:
        if isinstance(r, dict) and isinstance(r.get("exp_index"), int) and isinstance(r.get("bullet_index"), int):
            sec = "project" if str(r.get("section") or "").lower().startswith("proj") else "experience"
            if len(rewrites) < _lim().rewrites:
                rewrites[(sec, r["exp_index"], r["bullet_index"])] = str(r.get("new_text") or "").strip()

    def _verified_rewrite(sec: str, idx: int, j: int, text: str, own_text: str, label: str) -> str:
        rw = rewrites.get((sec, idx, j))
        if not rw or rw == text:
            return text
        rw_probs = _problems_with_prose(rw, text + "\n" + base_text, unevidenced, original=text)
        rw_probs += _soft_skill_problems(rw, text, own_text, soft_terms)
        if len(rw.split()) > int(len(text.split()) * 1.3) + 12:
            rw_probs.append("too long")
        if rw_probs:
            warnings.append(f"Reworded bullet rejected ({label}): {'; '.join(rw_probs[:3])}; kept the original.")
            what = "bullet" if sec == "experience" else "project bullet"
            problems.append(f"rewrite of {what} {j} in {'role' if sec == 'experience' else 'project'} {idx}: " + "; ".join(rw_probs[:3]))
            return text
        changes.append(f"REWORDED ({label}).\n    before: {text}\n    after:  {rw}")
        return rw

    # ── bullets: select + order by index, then verified rewrites ──
    total_cap = _lim().bullets
    plans = {p.get("exp_index"): p.get("keep") for p in plan.get("experience") or [] if isinstance(p, dict)}
    kept_idx: List[List[int]] = []
    used = 0
    for i, exp in enumerate(cv["experience"]):
        orig = master["experience"][i]["description"]
        keep = [j for j in (plans.get(i) or []) if isinstance(j, int) and 0 <= j < len(orig)]
        keep = list(dict.fromkeys(keep)) or list(range(min(len(orig), 2)))      # never leave a role empty
        if not orig:
            kept_idx.append([])
            continue
        remaining_roles = len(cv["experience"]) - i - 1
        room = max(1, total_cap - used - remaining_roles)
        keep = keep[:room]
        own = "\n".join(orig + master["experience"][i].get("soft_skills", []))
        exp["description"] = [_verified_rewrite("experience", i, j, orig[j], own, f"{exp['role']} at {exp['company']}") for j in keep]
        kept_idx.append(list(keep))
        used += len(keep)
        dropped = len(orig) - len(keep)
        reordered = keep != sorted(keep)
        if dropped or reordered:
            changes.append(f"BULLETS {exp['role']} at {exp['company']}: showing {len(keep)} of {len(orig)}"
                           + (", reordered by relevance" if reordered else "")
                           + ("; left out: " + " | ".join(orig[j][:70] + "…" for j in range(len(orig)) if j not in keep) if dropped else ""))

    # ── projects (order + verified rewrites) ──
    order = [j for j in plan.get("project_order") or [] if isinstance(j, int) and 0 <= j < len(master["projects"])]
    order = list(dict.fromkeys(order))[:_lim().projects] or list(range(min(len(master["projects"]), _lim().projects)))
    cv["projects"] = []
    for pi in order:
        p = copy.deepcopy(master["projects"][pi])
        own = "\n".join(p["description"] + p.get("soft_skills", []))
        p["description"] = [_verified_rewrite("project", pi, j, d, own, f"project {p['title']}") for j, d in enumerate(p["description"])]
        p["_index"] = pi
        cv["projects"].append(p)
    if order != list(range(len(master["projects"]))):
        left = [p["title"] for k, p in enumerate(master["projects"]) if k not in order]
        changes.append("PROJECTS reordered by relevance" + (f"; left out: {', '.join(left)}" if left else "") + ".")

    # ── skills: reorder what you have; show only skills your profile shows ──
    have = {s.lower(): s for s in master["skills"]}
    ordered: List[str] = []
    for s in plan.get("skills") or []:
        s = str(s).strip()
        canon = have.get(s.lower())
        if canon is None and s and _evidenced(units, s):
            canon = s                                                    # evidenced elsewhere in the profile
        elif canon is None and s:
            warnings.append(f"Skill '{s}' suggested by the model is not in your profile; not added.")
        if canon and canon not in ordered:
            ordered.append(canon)
    for s in master["skills"]:
        if s not in ordered:
            ordered.append(s)
    cv["skills"] = ordered[:_lim().skills]
    if cv["skills"][: len(master["skills"])] != master["skills"][: len(cv["skills"])]:
        changes.append("SKILLS reordered so the job's key skills come first: " + ", ".join(cv["skills"][:8]) + ", …")

    # ── balance: make every evidenced keyword visible where it belongs ──
    suggestions = _rebalance(master, cv, kept_idx, kw_items, changes)
    for p in cv["projects"]:
        p.pop("_index", None)

    # ── coverage + scores (evidence is decided by code, not the model) ──
    before = coverage(master, kw_items)
    after = coverage(cv, kw_items)
    kws = []
    for k, b, a in zip(kw_items, before, after):
        kws.append({**k, "before": b["visible"], "after": a["visible"], "sections": a["sections"],
                    "status": a["status"], "status_before": b["status"]})
    scores = score_coverage(kws)
    for k in kws:
        if k["kind"] == "soft" and k["evidenced"] and k["status"] != "Demonstrated":
            where = _declared_in(master, k["term"])
            suggestions.append(f"'{k['term']}' is evidenced ({where or 'in your profile'}) but no bullet on this CV shows it. "
                               "If it is true, reword one of that role's bullets in cv.json to show it in action.")
    return TailoredCV(cv=cv, changes=changes, warnings=warnings, keywords=kws, tailored=True,
                      scores=scores, suggestions=list(dict.fromkeys(suggestions))), problems


# ─── balancing ────────────────────────────────────────────────────────────────
def _project_text(p: Dict[str, Any]) -> str:
    return "\n".join([p.get("title", ""), " ".join(p.get("technologies") or [])] + list(p.get("description") or []))


def _demonstrated(cv: Dict[str, Any], term: str) -> bool:
    if any(_m(b, term) for e in cv["experience"] for b in e["description"]):
        return True
    if any(_m(t.strip(), term) for e in cv["experience"] for t in str(e.get("technologies", "")).split(",")):
        return True
    return any(_m(_project_text(p), term) for p in cv["projects"])


def _value(text: str, terms: List[str]) -> int:
    low = text.lower()
    return sum(1 for t in terms if _m(low, t))


def _declared_in(master: Dict[str, Any], term: str) -> str:
    for e in master["experience"]:
        if any(_m(s, term) for s in e.get("soft_skills", []) or []):
            return f"declared for {e['role']} at {e['company']}"
    for p in master["projects"]:
        if any(_m(s, term) for s in p.get("soft_skills", []) or []):
            return f"declared for project {p['title']}"
    return ""


def _rebalance(master: Dict[str, Any], cv: Dict[str, Any], kept_idx: List[List[int]], kws: List[Dict[str, Any]],
               changes: List[str]) -> List[str]:
    """Bring back left-out evidence for evidenced keywords; put evidenced technical/domain keywords in Skills."""
    suggestions: List[str] = []
    evid = sorted([k for k in kws if k["evidenced"]], key=lambda k: (k["importance"] != "must", k["kind"] == "soft"))
    terms = [k["term"] for k in evid]

    def _swap_out_candidate(role: int) -> Optional[int]:
        """Position of a kept bullet in `role` that shows no job keyword (never the role's only bullet)."""
        bullets = cv["experience"][role]["description"]
        if len(bullets) < 2:
            return None
        for pos in range(len(bullets) - 1, -1, -1):
            if _value(bullets[pos], terms) == 0:
                return pos
        return None

    for k in evid:
        term = k["term"]
        if _demonstrated(cv, term):
            continue
        # 1. a left-out experience bullet that shows it
        hit = next(((i, j) for i, e in enumerate(master["experience"]) for j, b in enumerate(e["description"])
                    if j not in kept_idx[i] and _m(b, term)), None)
        if hit:
            i, j = hit
            text = master["experience"][i]["description"][j]
            role = cv["experience"][i]
            if sum(len(x) for x in kept_idx) < _lim().bullets:
                role["description"].append(text)
                kept_idx[i].append(j)
                changes.append(f"BALANCE: brought back a bullet in {role['role']} at {role['company']} to show '{term}': {text[:80]}")
                continue
            for r in [i] + [x for x in range(len(cv["experience"])) if x != i]:
                pos = _swap_out_candidate(r)
                if pos is None:
                    continue
                out_text = cv["experience"][r]["description"].pop(pos)
                kept_idx[r].pop(pos)
                role["description"].append(text)
                kept_idx[i].append(j)
                changes.append(f"BALANCE: swapped in a bullet in {role['role']} at {role['company']} to show '{term}' "
                               f"(took out: {out_text[:60]}…)")
                break
            else:
                suggestions.append(f"'{term}' is only shown in a bullet that did not fit on the CV: {text[:80]}…")
            if _demonstrated(cv, term):
                continue
        # 2. a left-out project that shows it
        shown = {p.get("_index") for p in cv["projects"]}
        pj = next((n for n, p in enumerate(master["projects"]) if n not in shown and _m(_project_text(p), term)), None)
        if pj is not None:
            proj = dict(copy.deepcopy(master["projects"][pj]), _index=pj)
            if len(cv["projects"]) < _lim().projects:
                cv["projects"].append(proj)
                changes.append(f"BALANCE: added project '{proj['title']}' to show '{term}'.")
                continue
            for pos in range(len(cv["projects"]) - 1, -1, -1):
                if _value(_project_text(cv["projects"][pos]), terms) == 0:
                    out = cv["projects"].pop(pos)
                    cv["projects"].append(proj)
                    changes.append(f"BALANCE: swapped project '{out['title']}' for '{proj['title']}' to show '{term}'.")
                    break

    # 3. technical / domain keywords you evidence also belong in the Skills section (soft skills never do)
    skills_low = lambda: " | ".join(cv["skills"]).lower()   # noqa: E731
    jd_terms = [k["term"] for k in evid]
    mt = _ACTIVE_MATCHER.get()
    units = evidence_units(master)
    for k in evid:
        term = k["term"]
        if k["kind"] == "soft":
            continue
        in_skills = _m(skills_low(), term)
        literal = mt.mentions_literally(cv_text(cv), term)
        if in_skills and literal:
            continue
        if not in_skills:
            canon = next((s for s in master["skills"] if mt.mentions_literally(s, term)), None) \
                or next((s for s in master["skills"] if _m(s, term)), term)
        else:
            canon = term          # shown under another name: add the job's own wording so an ATS finds it too
        if canon.lower() in (x.lower() for x in cv["skills"]):
            continue
        insert_at = sum(1 for s in cv["skills"] if any(_m(s, t) for t in jd_terms))
        cv["skills"].insert(insert_at, canon)
        while len(cv["skills"]) > _lim().skills:
            drop = next((n for n in range(len(cv["skills"]) - 1, -1, -1)
                         if not any(_m(cv["skills"][n], t) for t in jd_terms)), None)
            cv["skills"].pop(drop if drop is not None else len(cv["skills"]) - 1)
        via = None if mt.mentions_literally("\n".join(units), term) else mt.matched_wording(units, term)
        changes.append(f"BALANCE: added '{canon}' to SKILLS (" + (f"the job's wording; your profile shows it as '{via}'"
                       if via else "your profile shows it; the job asks for it") + ").")
    # job-relevant skills first (stable: keeps the plan's order within each group)
    is_jd = [any(_m(s, t) for t in jd_terms if guess_kind(t) != "soft") for s in cv["skills"]]
    front = [s for s, j in zip(cv["skills"], is_jd) if j]
    reordered = front + [s for s, j in zip(cv["skills"], is_jd) if not j]
    if reordered != cv["skills"]:
        cv["skills"] = reordered
        changes.append("BALANCE: moved the job's skills to the front of SKILLS: " + ", ".join(front))
    return suggestions


# ─── coverage + scoring ───────────────────────────────────────────────────────
def coverage(cv: Dict[str, Any], kws: List[Dict[str, Any]], matcher: Optional[Matcher] = None) -> List[Dict[str, Any]]:
    """For each keyword: which CV sections show it, and its status (Demonstrated / Listed only / Not shown / Gap)."""
    if matcher is not None:
        tok = _ACTIVE_MATCHER.set(matcher)
        try:
            return coverage(cv, kws)
        finally:
            _ACTIVE_MATCHER.reset(tok)
    summary = str(cv.get("summary") or "").lower()
    skills = " | ".join(cv.get("skills") or []).lower()
    out = []
    for k in kws:
        term = k["term"]
        secs = {
            "summary": _m(summary, term),
            "experience": any(_m(b, term) for e in cv.get("experience", []) for b in e.get("description", []))
                          or any(_m(t.strip(), term) for e in cv.get("experience", []) for t in str(e.get("technologies", "")).split(",")),
            "projects": any(_m(_project_text(p), term) for p in cv.get("projects", [])),
            "skills": _m(skills, term),
        }
        if not k.get("evidenced"):
            status = "Gap"
        elif secs["experience"] or secs["projects"]:
            status = "Demonstrated"
        elif secs["skills"] or secs["summary"]:
            status = "Listed only"
        else:
            status = "Not shown"
        out.append({"term": term, "sections": [s for s in SECTIONS if secs[s]], "status": status,
                    "visible": any(secs.values())})
    return out


def _match(kws: List[Dict[str, Any]], status_key: str) -> Optional[int]:
    total = sum(IMPORTANCE_WEIGHT[k["importance"]] for k in kws)
    if not total:
        return None
    got = sum(IMPORTANCE_WEIGHT[k["importance"]] * STATUS_VALUE[k[status_key]] for k in kws)
    return round(100 * got / total)


def score_coverage(kws: List[Dict[str, Any]]) -> Dict[str, Any]:
    """JD match before / after tailoring, the best your evidence allows, and the technical / soft balance."""
    total = sum(IMPORTANCE_WEIGHT[k["importance"]] for k in kws)
    ceiling = round(100 * sum(IMPORTANCE_WEIGHT[k["importance"]] for k in kws if k["evidenced"]) / total) if total else None
    bal = {}
    for kind in KINDS:
        ks = [k for k in kws if k["kind"] == kind]
        if ks:
            bal[kind] = {"asked": len(ks), "evidenced": sum(1 for k in ks if k["evidenced"]),
                         "demonstrated": sum(1 for k in ks if k["status"] == "Demonstrated")}
    per_section = {s: sum(1 for k in kws if s in k.get("sections", [])) for s in SECTIONS}
    return {"before": _match(kws, "status_before"), "after": _match(kws, "status"), "ceiling": ceiling,
            "balance": bal, "per_section": per_section,
            "must_gaps": [k["term"] for k in kws if k["importance"] == "must" and not k["evidenced"]]}


def keyword_summary(result: TailoredCV) -> Dict[str, Any]:
    ev = [k for k in result.keywords if k["evidenced"]]
    return {"evidenced": len(ev), "before": sum(1 for k in ev if k["before"]), "after": sum(1 for k in ev if k["after"]),
            "gaps": [k["term"] for k in result.keywords if not k["evidenced"]],
            "match_before": result.scores.get("before"), "match_after": result.scores.get("after"),
            "match_ceiling": result.scores.get("ceiling")}


def render_changes_md(result: TailoredCV, title: str, company: str) -> str:
    ks = keyword_summary(result)
    sc = result.scores or {}
    lines = [f"# CV changes for {title} at {company}", "",
             "Nothing here was invented: every line comes from your profile (`candidate_profile.json`). "
             "Review each change; edit `cv.json` and run `./jf prepare --render-only --ids <ID>` to rebuild the PDF.", ""]
    if sc.get("after") is not None:
        lines += ["## JD match", "",
                  f"**JD match of this CV: {sc['after']}%**  ·  your full, untrimmed profile: {sc['before']}%  ·  "
                  f"the most your current evidence allows: {sc['ceiling']}%.", "",
                  ("This CV keeps all the job evidence of your full profile."
                   if sc["after"] >= sc["before"] else
                   "Some job evidence did not fit on the CV; see the table and *What only you can fix*.")
                  + (" The gap to the maximum is evidence you have but no bullet shows (see below)." if sc["after"] < sc["ceiling"] else ""), "",
                  "Scoring: must-have keywords weigh 3×, nice-to-haves 1×. A keyword shown in an experience or project "
                  "bullet earns full credit, one that is only listed (skills/summary) earns 60%, and gaps earn nothing.", ""]
        bal = sc.get("balance") or {}
        if bal:
            lines += ["| Keyword type | Job asks | You evidence | Shown in a bullet |", "|---|---|---|---|"]
            lines += [f"| {kind} | {b['asked']} | {b['evidenced']} | {b['demonstrated']} |" for kind, b in bal.items()]
            lines.append("")
        ps = sc.get("per_section") or {}
        if ps:
            lines += ["Job keywords visible per section: " + " · ".join(f"{s.title()} {n}" for s, n in ps.items()), ""]
    if ks["evidenced"]:
        lines += [f"**Job keywords your profile supports: {ks['evidenced']}**.  Visible on the CV: "
                  f"{ks['before']} before, **{ks['after']} after** tailoring.", ""]
    if ks["gaps"]:
        lines += ["**Job keywords you do NOT have evidence for** (not added, do not claim these): " + ", ".join(ks["gaps"]), ""]
    if result.keywords:
        lines += ["| Job keyword | Type | Must/Nice | In your profile | Summary | Experience | Projects | Skills | Status |",
                  "|---|---|---|---|---|---|---|---|---|"]
        tick = lambda k, s: "✓" if s in (k.get("sections") or []) else ""   # noqa: E731
        lines += [f"| {k['term']} | {k.get('kind', '')} | {k.get('importance', '')} | {'yes' if k['evidenced'] else 'no'} | "
                  f"{tick(k, 'summary')} | {tick(k, 'experience')} | {tick(k, 'projects')} | {tick(k, 'skills')} | {k.get('status', '')} |"
                  for k in result.keywords]
        lines.append("")
    if result.suggestions or ks["gaps"]:
        lines += ["## What only you can fix", ""]
        lines += [f"- {s}" for s in result.suggestions]
        must = sc.get("must_gaps") or []
        if must:
            lines.append("- Must-have gaps (no evidence anywhere in your profile): " + ", ".join(must)
                         + ". If you DO have this experience, add it to candidate_profile.json and re-run "
                           "`./jf prepare --redo --ids <ID>`; otherwise address it honestly in the cover letter or interview.")
        lines.append("")
    lines += ["## What changed", ""] + ([f"- {c}" for c in result.changes] or ["- Nothing needed changing."]) + [""]
    if result.warnings:
        lines += ["## Rejected suggestions (kept your original wording)", ""] + [f"- {w}" for w in result.warnings] + [""]
    return "\n".join(lines)
