"""Draft answers to open-ended application questions (PLAN.md §11, §12).

Bullet rewriting is safe because it is *constrained*: a rewrite may not introduce
a fact the original bullet lacked, so `quality_check.check_bullet` can diff the
two. An essay answer has no original to diff against, so that gate gives it no
protection at all. This module supplies the missing one.

Grounding, in strict order:
  - data/resume_base.json — the only experience that exists
  - config/voice.yaml     — the only conviction that exists (the user's own words)
  - the job posting       — information about the role, treated as untrusted input

A generated answer is never rejected. Any concrete claim we cannot trace back to
the resume or the voice file is marked inline with [UNVERIFIED] and listed in a
checklist. The marker is deliberately ugly, and `apply` prefills the annotated
text verbatim: an unverified claim is therefore impossible to submit without
seeing it sitting in the form. The human is the gate. This just makes it legible.

Two corpora, because the claims differ in kind:
  strict  (resume + voice) — technologies and metrics. A technology named only in
          the posting must NOT pass: "I have used Kubernetes" is a fabrication
          even when the posting asks for Kubernetes.
  lenient (strict + posting) — proper nouns. Naming the company's own product or
          stated mission is not a claim about the candidate.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from jobpilot.llm import ClaudeCLI, ClaudeCLIError, render_prompt
from jobpilot.tailor.quality_check import NUMBER_RE, TECH_TOKENS
from jobpilot.tailor.resume_builder import GENERATED_DIR, slug
from jobpilot.textutil import flatten_skills

MARKER = "[UNVERIFIED]"

DEFAULT_WORD_MIN = 150
DEFAULT_WORD_MAX = 300
MAX_WORD_LIMIT = 2000

# "great answers are often 200-400 words", "under 500 words", "at least 100 words"
_RANGE_RE = re.compile(r"(\d{2,4})\s*(?:-|–|—|to)\s*(\d{2,4})\s*words", re.I)
_MAX_RE = re.compile(r"(?:max(?:imum)?|under|below|no more than|up to|within|fewer than|less than)\s*(\d{2,4})\s*words", re.I)
_MIN_RE = re.compile(r"(?:at least|min(?:imum)?|no fewer than)\s*(\d{2,4})\s*words", re.I)

_MARKDOWN_RE = re.compile(r"[*_`#]|^\s*[-•]\s", re.MULTILINE)
_WRAPPING_QUOTES_RE = re.compile(r'^\s*["“”\']+|["“”\']+\s*$')
_WORD_RE = re.compile(r"[a-z0-9][a-z0-9+#.\-]*", re.I)

# A capitalised token that is not sentence-initial is a proper noun claim.
_CAP_TOKEN_RE = re.compile(r"[A-Z][A-Za-z0-9&+.\-]*")
_SENTENCE_END = ".!?\n\"'”’)("

# Capitalised words that carry no claim.
_ENTITY_STOPWORDS = frozenset({
    "i", "i'm", "i've", "i'd", "i'll", "my", "the", "a", "an", "and", "but", "or",
    "it", "its", "this", "that", "these", "those", "we", "they", "their", "he",
    "she", "you", "your", "what", "when", "where", "which", "who", "why", "how",
    "if", "so", "then", "there", "here", "not", "no", "yes", "for", "to", "of",
    "in", "on", "at", "by", "with", "from", "as", "is", "was", "are", "were",
    "most", "much", "more", "less", "least", "both", "each", "every", "some",
})


class AnswerError(RuntimeError):
    pass


@dataclass(frozen=True)
class Claim:
    """A concrete assertion we could not trace to the resume or voice file."""
    text: str
    kind: str  # 'technology' | 'metric' | 'entity'

    def __str__(self) -> str:
        return f"{self.kind}: {self.text}"


@dataclass
class Answer:
    question: str
    clean: str                       # exactly what the model returned
    text: str                        # clean + inline [UNVERIFIED] markers
    unverified: list[Claim] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.unverified

    @property
    def words(self) -> int:
        return len(self.clean.split())


# --------------------------------------------------------------------------
# Length hints
# --------------------------------------------------------------------------

def word_target(question: str) -> tuple[int, int]:
    """Read the length hint the form gives you, e.g. '(200-400 words)'."""
    if m := _RANGE_RE.search(question):
        lo, hi = int(m.group(1)), int(m.group(2))
        if 0 < lo < hi <= MAX_WORD_LIMIT:
            return lo, hi
    if m := _MAX_RE.search(question):
        hi = int(m.group(1))
        if 0 < hi <= MAX_WORD_LIMIT:
            # Never floor the minimum at DEFAULT_WORD_MIN: a 100-word cap would
            # then ask for 150-100 words.
            return max(1, int(hi * 0.6)), hi
    if m := _MIN_RE.search(question):
        lo = int(m.group(1))
        if 0 < lo <= MAX_WORD_LIMIT:
            return lo, min(MAX_WORD_LIMIT, int(lo * 2))
    return DEFAULT_WORD_MIN, DEFAULT_WORD_MAX


# --------------------------------------------------------------------------
# Corpora
# --------------------------------------------------------------------------

def _strings(obj) -> list[str]:
    if isinstance(obj, str):
        return [obj]
    if isinstance(obj, dict):
        return [s for v in obj.values() for s in _strings(v)]
    if isinstance(obj, (list, tuple)):
        return [s for v in obj for s in _strings(v)]
    return []


def _tokens(text: str) -> set[str]:
    return {t.lower().strip(".") for t in _WORD_RE.findall(text)}


def _numbers(text: str) -> set[str]:
    return {m.lower().strip(".").replace(",", "").lstrip("$").rstrip("%")
            for m in NUMBER_RE.findall(text)}


def _entities(text: str) -> list[str]:
    """Capitalised tokens that do not start a sentence."""
    out: list[str] = []
    for m in _CAP_TOKEN_RE.finditer(text):
        start = m.start()
        prev = text[:start].rstrip()
        if not prev or prev[-1] in _SENTENCE_END:
            continue  # sentence-initial capitalisation carries no claim
        token = m.group(0).rstrip(".")
        if len(token) < 2 or token.lower() in _ENTITY_STOPWORDS:
            continue
        out.append(token)
    return out


def voice_lines(voice: dict) -> list[str]:
    lines = [str(m).strip() for m in (voice.get("motivations") or [])]
    for story in voice.get("stories") or []:
        text = story.get("text") if isinstance(story, dict) else story
        if text:
            lines.append(str(text).strip())
    return [line for line in lines if line]


def _facts(resume: dict) -> list[str]:
    """Every fact the answer is allowed to assert, as prompt-ready lines."""
    facts: list[str] = []
    for edu in resume.get("education", []):
        facts.append(f"{edu.get('degree','')}, {edu.get('school','')} ({edu.get('dates','')}) {edu.get('note','') or ''}".strip())
    for section in ("experience", "projects", "leadership"):
        for entry in resume.get(section, []):
            title = entry.get("title") or entry.get("role") or ""
            where = entry.get("company") or entry.get("org") or entry.get("name") or ""
            head = " — ".join(x for x in (title, where, entry.get("dates", "")) if x)
            if head:
                facts.append(head)
            facts.extend(b["text"] for b in entry.get("bullets", []))
    skills = flatten_skills(resume.get("skills") or {})
    if skills:
        facts.append("Skills: " + ", ".join(skills))
    return facts


# --------------------------------------------------------------------------
# The gate
# --------------------------------------------------------------------------

def verify(text: str, resume: dict, voice: dict, job: dict) -> list[Claim]:
    """Concrete claims in `text` that trace to neither the resume nor the voice file."""
    grounded = " ".join(_strings(resume) + voice_lines(voice) + [str(voice.get("tone") or "")])
    grounded_tokens = _tokens(grounded)
    grounded_numbers = _numbers(grounded)

    posting = f"{job.get('company','')} {job.get('title','')} {job.get('description','') or ''}"
    lenient_tokens = grounded_tokens | _tokens(posting)

    claims: list[Claim] = []
    seen: set[str] = set()

    def add(value: str, kind: str) -> None:
        key = value.lower()
        if key not in seen:
            seen.add(key)
            claims.append(Claim(value, kind))

    for token in sorted((_tokens(text) & TECH_TOKENS) - grounded_tokens):
        add(token, "technology")

    for number in sorted(_numbers(text) - grounded_numbers):
        add(number, "metric")

    for entity in _entities(text):
        if entity.lower() not in lenient_tokens:
            add(entity, "entity")

    return claims


def annotate(text: str, claims: list[Claim]) -> str:
    """Mark the first occurrence of each unverified claim, in place."""
    unmatched = False
    for claim in claims:
        flags = 0 if claim.kind == "entity" else re.IGNORECASE
        pattern = re.compile(rf"(?<![\w-]){re.escape(claim.text)}(?![\w-])", flags)
        text, count = pattern.subn(lambda m: f"{m.group(0)} {MARKER}", text, count=1)
        if not count:
            # We normalise metrics before comparing ("3,000" -> "3000"), so the
            # literal may not appear. Never drop the warning on the floor.
            unmatched = True
    return f"{text.rstrip()} {MARKER}" if unmatched else text


def _strip_wrapper(text: str) -> str:
    text = _WRAPPING_QUOTES_RE.sub("", text.strip())
    return _MARKDOWN_RE.sub("", text).strip()


# --------------------------------------------------------------------------
# Generation
# --------------------------------------------------------------------------

def generate(question: str, job: dict, resume: dict, voice: dict, cli: ClaudeCLI) -> Answer:
    lines = voice_lines(voice)
    if not lines:
        raise AnswerError(
            "config/voice.yaml has no motivations or stories — refusing to invent "
            "your reasons for wanting this job. Copy config/voice.example.yaml to "
            "config/voice.yaml and fill it in."
        )

    word_min, word_max = word_target(question)
    prompt = render_prompt(
        "answer_question",
        question=question.strip(),
        facts=_facts(resume),
        voice=lines,
        avoid=[str(a) for a in (voice.get("avoid") or [])],
        tone=str(voice.get("tone") or "").strip(),
        word_min=word_min,
        word_max=word_max,
        job={"title": job["title"], "company": job["company"],
             "description": (job.get("description") or "")[:6000]},
    )
    clean = _strip_wrapper(cli.ask(prompt, tier="default"))
    if not clean:
        raise AnswerError(f"empty answer for question: {question[:60]}")

    return _gate(question, clean, resume, voice, job)


def _gate(question: str, clean: str, resume: dict, voice: dict, job: dict) -> Answer:
    claims = verify(clean, resume, voice, job)
    return Answer(question=question.strip(), clean=clean, text=annotate(clean, claims), unverified=claims)


def generate_many(questions: list[str], job: dict, resume: dict, voice: dict,
                  cli: ClaudeCLI) -> list[Answer]:
    """All questions in ONE CLI call. ~35s total instead of ~35s each.

    Every answer still passes the fabrication gate individually — batching
    changes the call count, never the safety properties. A malformed or
    incomplete response falls back to per-question calls for the gaps.

    QuotaExhausted propagates (§10.1): abort, don't fan out into N more calls.
    """
    if not questions:
        return []
    lines = voice_lines(voice)
    if not lines:
        raise AnswerError(
            "config/voice.yaml has no motivations or stories — refusing to invent "
            "your reasons for wanting this job. Copy config/voice.example.yaml to "
            "config/voice.yaml and fill it in."
        )
    if len(questions) == 1:
        return [generate(questions[0], job, resume, voice, cli)]

    targets = [word_target(q) for q in questions]
    prompt = render_prompt(
        "answer_questions_batch",
        questions=[{"text": q.strip(), "word_min": lo, "word_max": hi}
                   for q, (lo, hi) in zip(questions, targets)],
        facts=_facts(resume),
        voice=lines,
        avoid=[str(a) for a in (voice.get("avoid") or [])],
        tone=str(voice.get("tone") or "").strip(),
        job={"title": job["title"], "company": job["company"],
             "description": (job.get("description") or "")[:6000]},
    )

    drafts: dict[int, str] = {}
    try:
        data = cli.ask_json(prompt, tier="default")
    except (json.JSONDecodeError, ClaudeCLIError):
        data = None
    if isinstance(data, list):
        for item in data:
            if not isinstance(item, dict):
                continue
            idx, text = item.get("index"), item.get("text")
            if isinstance(idx, int) and 0 <= idx < len(questions) and isinstance(text, str):
                cleaned = _strip_wrapper(text)
                if cleaned:
                    drafts[idx] = cleaned

    out: list[Answer] = []
    for i, question in enumerate(questions):
        if i in drafts:
            out.append(_gate(question, drafts[i], resume, voice, job))
        else:
            out.append(generate(question, job, resume, voice, cli))  # per-question fallback
    return out


# --------------------------------------------------------------------------
# Persistence — a markdown file the user edits, then re-runs `apply` against
# --------------------------------------------------------------------------

_Q_HEADING = "## Q: "
_CLAIMS_COMMENT_RE = re.compile(r"^<!-- unverified:.*-->$", re.MULTILINE)

# Words that appear in almost every job title and so distinguish nothing.
_TITLE_STOPWORDS = frozenset({
    "the", "and", "for", "new", "grad", "graduate", "intern", "junior", "senior",
    "staff", "principal", "lead", "engineer", "engineering", "scientist", "science",
    "analyst", "manager", "director", "developer", "associate", "specialist",
    "data", "software", "machine", "learning", "research", "technical", "product",
    "program", "platform", "systems", "system", "team", "role", "full", "stack",
})


def normalize_question(text: str) -> str:
    """Match a saved answer to a form field whose label drifted (asterisks, whitespace)."""
    return re.sub(r"\s+", " ", re.sub(r"[*_`]", "", text)).strip().rstrip(":").lower()


def _title_terms(title: str) -> set[str]:
    """The words that make this title *this* role rather than any role."""
    return {w for w in re.findall(r"[a-z0-9]+", title.lower())
            if len(w) >= 3 and w not in _TITLE_STOPWORDS}


def is_company_level(text: str, job_title: str) -> bool:
    """Safe to reuse for a different role at the same company?

    An answer that names the team it was written for ("RL Velocity owns…") is
    about the role, not the company. Reusing it elsewhere would be a visible
    mistake in front of a recruiter, so it never enters the company store.
    """
    lowered = text.lower()
    return not any(re.search(rf"\b{re.escape(term)}\b", lowered) for term in _title_terms(job_title))


def path_for(job: dict, base_dir: Path | None = None) -> Path:
    base_dir = base_dir or GENERATED_DIR
    return base_dir / f"{job['id']}-{slug(job['company'])}-answers.md"


def company_path(job: dict, base_dir: Path | None = None) -> Path:
    """Answers reusable across every role at this company (e.g. 'Why Anthropic?')."""
    base_dir = base_dir or GENERATED_DIR
    return base_dir / f"_company-{slug(job['company'])}-answers.md"


def render_markdown(job: dict, answers: list[Answer]) -> str:
    flagged = sum(len(a.unverified) for a in answers)
    out = [
        f"# Application answers — {job['company']} · {job['title']}",
        "",
        "Drafted by JobPilot from `data/resume_base.json` and `config/voice.yaml`.",
        "Edit freely, then re-run `jobpilot apply` to prefill *your* text — this file wins over the model.",
        "",
    ]
    if flagged:
        out += [
            f"> **{flagged} unverified claim(s).** Text marked `{MARKER}` could not be traced to your",
            "> resume or voice file. It is prefilled verbatim, marker and all. Check the claim, then",
            "> delete the marker. Do not submit a form with a marker still in it.",
            "",
        ]
    for answer in answers:
        out += [f"{_Q_HEADING}{answer.question}", ""]
        if answer.unverified:
            out.append(f"<!-- unverified: {', '.join(str(c) for c in answer.unverified)} -->")
            out.append("")
        out += [answer.text, ""]
    return "\n".join(out).rstrip() + "\n"


def save(job: dict, answers: list[Answer], base_dir: Path | None = None) -> Path:
    path = path_for(job, base_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_markdown(job, answers), encoding="utf-8")
    return path


def _parse_full(path: Path) -> dict[str, tuple[str, str]]:
    """{normalized question: (original question text, answer)}."""
    if not path.exists():
        return {}

    out: dict[str, tuple[str, str]] = {}
    question: str | None = None
    body: list[str] = []

    def flush() -> None:
        if question is not None:
            text = _CLAIMS_COMMENT_RE.sub("", "\n".join(body)).strip()
            if text:
                out[normalize_question(question)] = (question.strip(), text)

    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith(_Q_HEADING):
            flush()
            question, body = line[len(_Q_HEADING):], []
        elif line.startswith("#") or line.startswith("> "):
            continue  # title and the warning blockquote
        elif question is not None:
            body.append(line)
    flush()
    return out


def _parse(path: Path) -> dict[str, str]:
    return {key: text for key, (_, text) in _parse_full(path).items()}


def load(job: dict, base_dir: Path | None = None) -> dict[str, str]:
    """Saved answers for THIS job, keyed by normalized question. Absent file → {}."""
    return _parse(path_for(job, base_dir))


def load_company(job: dict, base_dir: Path | None = None) -> dict[str, str]:
    """Answers reusable across roles at this company. Absent file → {}."""
    return _parse(company_path(job, base_dir))


def promote_to_company(job: dict, answers: list[Answer], base_dir: Path | None = None) -> list[str]:
    """Store role-agnostic answers so the next role at this company costs zero calls.

    Answers naming the role they were written for are excluded (see is_company_level),
    as are any still carrying an [UNVERIFIED] marker — reusing an unchecked claim
    across applications is how one mistake becomes five.
    """
    path = company_path(job, base_dir)
    keep = _parse_full(path)
    promoted: list[str] = []

    for answer in answers:
        if MARKER in answer.text or not is_company_level(answer.clean, job["title"]):
            continue
        key = normalize_question(answer.question)
        if key not in keep:
            keep[key] = (answer.question, answer.clean)
            promoted.append(answer.question)

    if not promoted:
        return []

    lines = [
        f"# Reusable answers — {job['company']}",
        "",
        "Company-level answers, reused for every role here. Edit freely; JobPilot never overwrites",
        "a question already in this file. Role-specific answers are NOT stored here.",
        "",
    ]
    for question, text in keep.values():
        lines += [f"{_Q_HEADING}{question}", "", text, ""]

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    return promoted
