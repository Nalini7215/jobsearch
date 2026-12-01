"""
gap_report.py - which skills are you missing across ALL the jobs you scanned?

Every scored row in a search's scanned_jobs.xlsx carries `Missing Skills` (must-have requirements you have no
evidence for) and `Matched Skills` (where "(partial)" marks weaker evidence). This module aggregates them:

  * free-text requirement labels are normalised ("Strong experience with Kubernetes", "Kubernetes experience",
    "3+ years of Kubernetes" -> kubernetes) and counted once per job,
  * a gap missing in a job you otherwise fit reasonably well (ATS 50-79) counts as a NEAR MISS: closing it is what
    would move that job into the "apply" pile,
  * named tools/technologies inside long labels ("Experience with Docker and Kubernetes") are also counted on their
    own, using the scorer's skill taxonomy,
  * each gap is checked against your CURRENT profile: if your profile now shows it, the jobs were scored before you
    added it (re-score them) or the job wants more than your profile says.

Nothing here calls an LLM: it is plain counting over what `scan` already wrote.
"""

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional

NEAR_MISS = (50, 79)
_LEAD = re.compile(
    r"^(?:(?:strong|solid|good|excellent|proven|deep|hands[- ]on|demonstrable|demonstrated|practical|working|basic|"
    r"some|prior|previous|professional|commercial|relevant|extensive|advanced|familiarity|exposure)\s+)+", re.I)
_OF = re.compile(r"^(?:experience|knowledge|understanding|familiarity|proficiency|expertise|background|skills?|"
                 r"competence|exposure|track record)\s+(?:with|in|of|using|on|across)\s+", re.I)
_ABILITY = re.compile(r"^(?:ability|able|willingness)\s+to\s+", re.I)
_YEARS = re.compile(r"^\d+\s*\+?\s*(?:-\s*\d+\s*)?(?:years?|yrs?)\s*(?:of\s+)?(?:experience\s+(?:with|in)\s+)?", re.I)
_TAIL = re.compile(r"\s+(?:experience|knowledge|skills?|expertise|proficiency|background|understanding)$", re.I)
_PARTIAL = re.compile(r"\s*\(partial\)\s*$", re.I)


def normalize_label(label: str) -> str:
    """A stable key for a free-text requirement label (lower-case, filler stripped)."""
    s = re.sub(r"\s+", " ", str(label or "")).strip().strip(".;:,-").strip()
    for _ in range(3):
        before = s
        s = _YEARS.sub("", s)
        s = _LEAD.sub("", s)
        s = _OF.sub("", s)
        s = _ABILITY.sub("", s)
        s = _TAIL.sub("", s)
        s = s.strip().strip(".;:,-").strip()
        if s == before:
            break
    return s.lower()


def display_label(key: str, wordings: Counter) -> str:
    """How to show a gap: the key as the postings spell it ("Kubernetes", not "Strong experience with kubernetes")."""
    spellings: Counter = Counter()
    for raw, n in wordings.items():
        i = raw.lower().find(key)
        if i >= 0 and key:
            spellings[raw[i:i + len(key)]] += n
    if not spellings:
        return wordings.most_common(1)[0][0] if wordings else key
    return sorted(spellings.items(), key=lambda kv: (-kv[1], kv[0].islower(), kv[0]))[0][0]


def split_list(cell: Any) -> List[str]:
    """Excel list cells are comma-separated (older files: '; ' or newlines)."""
    if cell in (None, ""):
        return []
    if isinstance(cell, (list, tuple)):
        return [str(x).strip() for x in cell if str(x).strip()]
    return [p.strip() for p in re.split(r"[,;\n]", str(cell)) if p.strip()]


def _to_int(v: Any) -> Optional[int]:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


@dataclass
class Gap:
    key: str
    label: str
    missing: int = 0                        # jobs where it is a missing must-have
    partial: int = 0                        # jobs where your evidence is only partial
    near_miss: int = 0                      # of the `missing` jobs, how many you otherwise fit (ATS 50-79)
    companies: List[str] = field(default_factory=list)
    in_profile: Optional[bool] = None       # does your CURRENT profile show it?

    @property
    def weight(self) -> float:
        return self.missing + 0.5 * self.partial

    def as_dict(self, total: int) -> Dict[str, Any]:
        return {"gap": self.label, "missing_in": self.missing, "partial_in": self.partial, "near_miss": self.near_miss,
                "pct_of_jobs": round(100 * self.missing / total) if total else 0, "companies": self.companies[:5],
                "in_profile_now": self.in_profile}


def _taxonomy(text: str) -> List[str]:
    try:
        from .ats_scorer import _extract_taxonomy_skills
    except Exception:  # pragma: no cover - taxonomy is optional
        return []
    try:
        return sorted(_extract_taxonomy_skills(text))
    except Exception:
        return []


def aggregate(rows: Iterable[Dict[str, Any]], evidence_units: Optional[List[str]] = None,
              statuses: Optional[Iterable[str]] = None, matcher: Optional[Any] = None) -> Dict[str, Any]:
    """Aggregate gaps over tracker rows. `evidence_units` (lines of your profile) marks gaps your profile now shows.
    Synonyms ("LLMs" / "large language models") are counted as one gap; `matcher` adds your profile's own synonyms."""
    from .synonyms import DEFAULT
    mt = matcher or DEFAULT
    want = {s.lower() for s in statuses} if statuses else None
    gaps: Dict[str, Gap] = {}
    tools: Dict[str, Gap] = {}
    labels: Dict[str, Counter] = defaultdict(Counter)
    raw_all: Counter = Counter()
    total = scored = 0
    by_engine: Counter = Counter()

    def _bump(store: Dict[str, Gap], key: str, label: str, kind: str, ats: Optional[int], company: str):
        g = store.setdefault(key, Gap(key=key, label=label))
        if kind == "missing":
            g.missing += 1
            if ats is not None and NEAR_MISS[0] <= ats <= NEAR_MISS[1]:
                g.near_miss += 1
            if company and company not in g.companies:
                g.companies.append(company)
        else:
            g.partial += 1

    for r in rows:
        if want and str(r.get("Status") or "").lower() not in want:
            continue
        total += 1
        missing = split_list(r.get("Missing Skills"))
        partial = [_PARTIAL.sub("", m) for m in split_list(r.get("Matched Skills")) if _PARTIAL.search(m)]
        if not missing and not partial and _to_int(r.get("ATS %")) is None:
            continue
        scored += 1
        by_engine[str(r.get("Scored By") or "unknown")] += 1
        ats, company = _to_int(r.get("ATS %")), str(r.get("Company") or "").strip()
        seen_g, seen_t = set(), set()
        for kind, items in (("missing", missing), ("partial", partial)):
            for raw in items:
                label_key = normalize_label(raw)
                if not label_key:
                    continue
                key = mt.canonical(label_key)
                if (key, kind) in seen_g:
                    continue
                seen_g.add((key, kind))
                labels[key][display_label(label_key, Counter({raw.strip(): 1}))] += 1
                raw_all[raw.strip()] += 1
                _bump(gaps, key, raw.strip(), kind, ats, company)
                for tool in _taxonomy(raw):
                    if (tool, kind) in seen_t:
                        continue
                    seen_t.add((tool, kind))
                    _bump(tools, tool.lower(), tool, kind, ats, company)

    for key, g in gaps.items():                       # display the skill itself, cased as the postings write it
        g.label = sorted(labels[key].items(), key=lambda kv: (-kv[1], kv[0].islower(), len(kv[0]), kv[0]))[0][0]
    for key, g in tools.items():
        g.label = display_label(key, raw_all)
    if evidence_units is not None:
        for g in list(gaps.values()) + list(tools.values()):
            g.in_profile = any(mt.mentions(u, g.label) or mt.mentions(u, g.key) for u in evidence_units)

    order = lambda g: (-g.weight, -g.near_miss, g.label.lower())   # noqa: E731
    return {"jobs": total, "scored": scored, "scored_by": dict(by_engine),
            "gaps": sorted(gaps.values(), key=order), "tools": sorted(tools.values(), key=order)}


def render_markdown(report: Dict[str, Any], search_name: str, top: int = 25) -> str:
    total = report["scored"]
    lines = [f"# Gap report: {search_name}", "",
             f"Built from **{total} scored job(s)** (scored by: " + ", ".join(f"{k} {v}" for k, v in report["scored_by"].items()) + ").",
             "", "A gap counts once per job. **Missing** = a must-have you show no evidence for; **Partial** = weaker evidence; "
             f"**Near miss** = jobs you otherwise fit (ATS {NEAR_MISS[0]}-{NEAR_MISS[1]}%) that this gap holds back. "
             "Start with gaps that are common AND near misses.", ""]
    if not total:
        return "\n".join(lines + ["No scored jobs yet: run `./jf scan` first.", ""])

    def table(items: List[Gap], what: str):
        out = [f"| # | {what} | Missing in | % of jobs | Near miss | Partial in | In your profile now? | Example companies |",
               "|---|---|---|---|---|---|---|---|"]
        for n, g in enumerate(items[:top], 1):
            d = g.as_dict(total)
            prof = {True: "yes: re-check", False: "no", None: "-"}[g.in_profile]
            out.append(f"| {n} | {g.label} | {d['missing_in']} | {d['pct_of_jobs']}% | {d['near_miss']} | {d['partial_in']} | "
                       f"{prof} | {', '.join(d['companies'][:3])} |")
        return out + [""]

    lines += ["## Requirements you are missing most often", ""] + table(report["gaps"], "Requirement")
    if report["tools"]:
        lines += ["## Named tools & technologies inside those requirements", ""] + table(report["tools"], "Tool / technology")
    stale = [g.label for g in report["gaps"][:top] if g.in_profile]
    lines += ["## What to do with this", "",
              "- **Real gaps, common and near-miss:** pick 1-2 to learn and prove with a small project, then add the project "
              "(with its bullets) to `candidate_profile.json`.",
              "- **Gaps you do have but never wrote down:** add a bullet that shows them to the right role in "
              "`candidate_profile.json`; the next scan and every tailored CV will use it.",
              "- **Rare gaps:** ignore; they belong to a few specific employers.", ""]
    if stale:
        lines += ["**Your profile now shows** " + ", ".join(stale) + ". Those jobs were scored on an older profile, or "
                  "they ask for more than your profile shows; re-score with `./jf scan` (new postings) or check the job's "
                  "`fit_analysis.md`.", ""]
    return "\n".join(lines)
