"""
synonyms.py - "the same skill, written differently".

Job ads and CVs rarely use identical words: "adversarial testing" vs "red teaming", "LLMs" vs "large language
models", "threat modelling" vs "threat-modeled". This module decides when two wordings are the same evidence.

Three layers, all conservative (a wrong synonym would let a CV claim something you did not show):

  1. SPELLING: case, hyphens ("red-team" = "red team"), UK/US spelling ("modelling" = "modeling",
     "organisation" = "organization"), and a trailing plural on the last word.
  2. SYNONYMS (two-way): curated groups of terms that mean the same thing, plus any groups you add in
     candidate_profile.json under "synonyms": [["adversarial testing", "red teaming"], ...].
  3. IMPLIES (one-way): a specific tool proves the general skill, never the reverse. "GitHub Actions" is evidence of
     "CI/CD", but "CI/CD" is not evidence of "GitHub Actions". Add your own under "implies": {"Semgrep": ["SAST"]}.
"""

import re
from typing import Dict, Iterable, List, Optional, Set

# two-way: every member is the same skill
BUILTIN_GROUPS: List[List[str]] = [
    ["red teaming", "red-teaming", "red team testing", "red-team testing", "adversarial testing", "ai red teaming"],
    ["llm", "large language model"],
    ["threat modelling", "threat modeled", "threat model"],
    ["prompt injection", "prompt-injection attack"],
    ["jailbreak", "jailbreaking"],
    ["rag", "retrieval-augmented generation", "retrieval augmented generation"],
    ["ai agent", "llm agent", "agentic ai", "agentic system"],
    ["multi-agent system", "multi agent system", "multiagent system"],
    ["llm guardrails", "ai guardrails", "llm guardrail", "guardrails"],
    ["llm evaluation", "llm evals", "ai evaluation", "ai evals", "model evaluation"],
    ["owasp top 10 for llm applications", "owasp llm top 10", "owasp top 10 for llms", "owasp top 10 for llm"],
    ["nist ai rmf", "nist ai risk management framework"],
    ["iso/iec 42001", "iso 42001", "iso iec 42001"],
    ["eu ai act", "european ai act", "eu artificial intelligence act"],
    ["role-based access control", "rbac", "role-based access"],
    ["pii", "personally identifiable information"],
    ["data leakage prevention", "data loss prevention", "dlp"],
    ["model context protocol", "mcp"],
    ["post-quantum cryptography", "pqc"],
    ["natural language processing", "nlp"],
    ["application security", "appsec"],
    ["static application security testing", "sast", "static analysis"],
    ["fine-tuning", "fine tuning", "finetuning"],
    ["kubernetes", "k8s"],
    ["ci/cd", "continuous integration and delivery", "continuous integration/continuous delivery", "ci cd"],
    ["containerization", "containerisation", "containerized services", "containers"],
    ["observability", "telemetry and monitoring"],
    ["stakeholder communication", "communicating with stakeholders", "stakeholder engagement",
     "presented to stakeholders", "presenting to stakeholders", "findings to stakeholders"],
    ["communication", "communicating", "communicate"],
    ["presentation", "presenting", "presented", "pitched", "pitching"],
    ["mentoring", "mentored", "mentor", "mentorship"],
    ["collaboration", "collaborated", "collaborating", "collaborative"],
    ["problem solving", "problem-solving"],
]

# one-way: the key (specific) is evidence of each value (general), never the reverse
BUILTIN_IMPLIES: Dict[str, List[str]] = {
    "github actions": ["ci/cd", "continuous integration"],
    "gitlab ci": ["ci/cd", "continuous integration"],
    "jenkins": ["ci/cd", "continuous integration"],
    "docker": ["containerization"],
    "kubernetes": ["containerization", "container orchestration"],
    "semgrep": ["static application security testing"],
    "lora": ["fine-tuning"],
    "langgraph": ["ai agent", "agent orchestration"],
    "langchain": ["llm frameworks"],
    "google adk": ["ai agent"],
    "pyrit": ["red teaming"],
    "garak": ["red teaming", "llm vulnerability scanning"],
    "promptfoo": ["red teaming", "llm evaluation"],
    "deepeval": ["llm evaluation"],
    "inspect": ["llm evaluation"],
    "llm-as-a-judge": ["llm evaluation"],
    "nemo guardrails": ["llm guardrails"],
    "llama guard": ["llm guardrails"],
    "opentelemetry": ["observability"],
    "arize": ["observability"],
    "arize phoenix": ["observability"],
    "aws": ["cloud"], "gcp": ["cloud"], "azure": ["cloud"], "google cloud": ["cloud"],
    "pytorch": ["deep learning"], "tensorflow": ["deep learning"],
    "fastapi": ["rest api", "api development"], "spring boot": ["rest api", "api development"],
    "stride": ["threat modelling"], "mitre atlas": ["threat modelling"],
    "ml-dsa": ["post-quantum cryptography"],
}

_UK_US = [
    (r"modell(ing|ed|er|ers)\b", r"model\1"),
    (r"isation(s?)\b", r"ization\1"),
    (r"([a-z]{3,})is(e|ed|es|ing)\b", r"\1iz\2"),
    (r"([a-z]{3,})yse(d|s)?\b", r"\1yze\2"),
    (r"behaviour", "behavior"),
    (r"defence", "defense"),
    (r"licence", "license"),
]
_EXCEPT_ISE = {"enterprise", "expertise", "advise", "advised", "advising", "otherwise", "exercise", "exercised", "promise",
               "premise", "precise", "concise", "rise", "raise", "raised", "raising", "noise", "wise", "devise", "revise",
               "revised", "supervise", "supervised", "supervising", "compromise", "compromised", "surprise", "franchise",
               "merchandise", "televise", "disguise", "improvise", "comprise", "comprised", "arise", "praise", "cruise",
               "chastise", "excise", "incise", "despise", "surmise", "practise", "practised"}


def norm(text: str) -> str:
    """Lower-case, hyphens/underscores to spaces, UK spelling to US, collapsed whitespace."""
    s = str(text or "").lower().replace("‐", "-").replace("–", "-")
    s = re.sub(r"(?<=[a-z0-9])[-_](?=[a-z0-9])", " ", s)

    def _uk(m: "re.Match") -> str:
        word = m.group(0)
        return word if word in _EXCEPT_ISE else _UK_ONE(word)

    s = re.sub(r"[a-z]+", _uk, s)
    return re.sub(r"\s+", " ", s).strip()


def _UK_ONE(word: str) -> str:
    for pat, rep in _UK_US:
        word = re.sub(pat, rep, word)
    return word


def _plural_forms(term: str) -> List[str]:
    """'llm' -> ['llm', 'llms']; 'guardrails' -> ['guardrails', 'guardrail'] (last word only)."""
    words = term.split(" ")
    last = words[-1]
    out = [term]
    if len(last) > 2 and not re.search(r"[^a-z]", last):
        if last.endswith("s") and not last.endswith("ss"):
            out.append(" ".join(words[:-1] + [last[:-1]]))
        else:
            out.append(" ".join(words[:-1] + [last + "s"]))
    return out


class Matcher:
    """Decides whether a piece of text shows a skill, allowing spelling variants, synonyms and one-way implications."""

    def __init__(self, groups: Optional[Iterable[Iterable[str]]] = None, implies: Optional[Dict[str, Iterable[str]]] = None,
                 builtin: bool = True):
        self._group_of: Dict[str, int] = {}
        self._groups: List[Set[str]] = []
        self._first: List[str] = []                 # the group's main name (its first member)
        for g in (BUILTIN_GROUPS if builtin else []) + [list(x) for x in (groups or []) if x]:
            self._add_group([norm(t) for t in g if str(t).strip()])
        self._implied_by: Dict[str, Set[str]] = {}
        for specific, generals in list((BUILTIN_IMPLIES if builtin else {}).items()) + list((implies or {}).items()):
            for general in generals or []:
                for gk in self._family(norm(general)):
                    self._implied_by.setdefault(gk, set()).add(norm(specific))
        self._cache: Dict[str, List[str]] = {}

    @classmethod
    def from_candidate(cls, candidate: Optional[dict]) -> "Matcher":
        c = candidate or {}
        groups = c.get("synonyms") if isinstance(c.get("synonyms"), list) else []
        implies = c.get("implies") if isinstance(c.get("implies"), dict) else {}
        return cls(groups=[g for g in groups if isinstance(g, list)], implies=implies)

    def _add_group(self, members: List[str]) -> None:
        members = [m for m in dict.fromkeys(members) if m]
        if len(members) < 2:
            return
        hit = {self._group_of[f] for m in members for f in _plural_forms(m) if f in self._group_of}
        if hit:                                     # merge with existing groups that share a member
            idx = min(hit)
            for other in sorted(hit - {idx}, reverse=True):
                self._groups[idx] |= self._groups[other]
                self._groups[other] = set()
                self._first[other] = ""
            self._groups[idx] |= set(members)
        else:
            idx = len(self._groups)
            self._groups.append(set(members))
            self._first.append(members[0])
        for m in self._groups[idx]:
            for f in _plural_forms(m):
                self._group_of[f] = idx

    def _family(self, term_norm: str) -> Set[str]:
        """The term, its plural/singular and its two-way synonyms (all normalised)."""
        out = set(_plural_forms(term_norm))
        for f in list(out):
            if f in self._group_of:
                out |= self._groups[self._group_of[f]]
        return out

    def expansions(self, term: str) -> List[str]:
        """Every wording that counts as evidence of `term` (normalised), most literal first."""
        key = norm(term)
        if key in self._cache:
            return self._cache[key]
        fam = self._family(key)
        more: Set[str] = set()
        for f in fam:
            for specific in self._implied_by.get(f, ()):
                more |= self._family(specific)
        ordered = [key] + sorted(fam - {key}) + sorted(more - fam)
        ordered += sorted(self._phrase_swaps(key) - set(ordered))
        out = []
        for t in ordered:
            out += _plural_forms(t)
        self._cache[key] = list(dict.fromkeys(out))
        return self._cache[key]

    def _phrase_swaps(self, key: str) -> Set[str]:
        """'llm security' -> 'large language model security': swap a two-way synonym that sits INSIDE a longer term."""
        out: Set[str] = set()
        words = key.split(" ")
        if len(words) < 2 or len(words) > 6:
            return out
        for i in range(len(words)):
            for j in range(i + 1, min(len(words), i + 4) + 1):
                if j - i == len(words):
                    continue                      # the whole term is handled by _family
                part = " ".join(words[i:j])
                if part not in self._group_of:
                    continue
                for alt in self._groups[self._group_of[part]]:
                    if alt != part:
                        out.add(" ".join(words[:i] + [alt] + words[j:]))
        return out

    def canonical(self, term: str) -> str:
        """A stable key for a skill: the same for all its two-way synonyms."""
        key = norm(term)
        for f in _plural_forms(key):
            if f in self._group_of:
                return self._first[self._group_of[f]]
        return key

    def mentions(self, text: str, term: str) -> bool:
        """True if `text` shows `term` in any accepted wording (all words of a wording present as whole words)."""
        from .resume_audit import _mentions
        t = norm(text)
        for e in self.expansions(term):
            if _mentions(t, e):
                return True
        return False

    def mentions_phrase(self, text: str, term: str) -> bool:
        """Like `mentions`, but the words must appear together, in order ("ai engineer" is not in "AI Security Engineer")."""
        t = " " + re.sub(r"[^a-z0-9+#/]+", " ", norm(text)) + " "
        for e in self.expansions(term):
            phrase = re.sub(r"[^a-z0-9+#/]+", " ", e).strip()
            if phrase and f" {phrase} " in t:
                return True
        return False

    def mentions_literally(self, text: str, term: str) -> bool:
        """Spelling variants only (no synonyms): does the text use the job's own wording?"""
        from .resume_audit import _mentions
        t = norm(text)
        return any(_mentions(t, f) for f in _plural_forms(norm(term)))

    def matched_wording(self, texts: Iterable[str], term: str) -> Optional[str]:
        """The first accepted wording of `term` found in any of `texts` (normalised), for change logs."""
        from .resume_audit import _mentions
        normed = [norm(x) for x in texts]
        for e in self.expansions(term):
            if any(_mentions(t, e) for t in normed):
                return e
        return None


DEFAULT = Matcher()
