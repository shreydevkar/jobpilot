"""Render a tailored resume JSON into a docx.

Deliberately NOT a .docx.j2 template (that would need docxtpl, a dependency the
plan forbids). python-docx builds the document directly, which also lets us
guarantee the ATS-parseability properties strength_score checks for: one column,
no tables, no text boxes, no images, standard section headers.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.shared import Inches, Pt

from jobpilot.tailor import quality_check
from jobpilot.textutil import flatten_skills

PROJECT_ROOT = Path(__file__).resolve().parents[3]
RESUME_BASE_PATH = PROJECT_ROOT / "data" / "resume_base.json"
GENERATED_DIR = PROJECT_ROOT / "resumes" / "generated"

# Section headers an ATS parser recognizes. Don't get creative here.
SECTION_EDUCATION = "EDUCATION"
SECTION_EXPERIENCE = "EXPERIENCE"
SECTION_PROJECTS = "PROJECTS"
SECTION_LEADERSHIP = "LEADERSHIP & AWARDS"
SECTION_SKILLS = "SKILLS"

# Sections whose bullets the tailor step may rewrite and reorder.
BULLET_SECTIONS = ("experience", "projects", "leadership")

_SLUG_RE = re.compile(r"[^a-z0-9]+")

# --- One-page budget -------------------------------------------------------
# A resume that spills onto page 2 is a resume whose second page is not read.
# python-docx cannot paginate (only Word can), so we model the layout the same
# way build() draws it and drop the weakest bullets until the model says it fits.
# The constants are measured against Word's own pagination of this template —
# see tests/test_one_page.py, which regenerates and re-checks the estimate.
PAGE_HEIGHT_PT = (11.0 - 0.5 - 0.5) * 72          # letter, 0.5in top/bottom margins
BODY_WIDTH_IN = 8.5 - 0.7 - 0.7                   # 0.7in left/right margins
BULLET_WIDTH_IN = BODY_WIDTH_IN - 0.5             # List Bullet indent + hanging glyph

BODY_PT = 10.0
LINE_HEIGHT_PT = BODY_PT * 1.20                   # Calibri 10pt, single spacing
CALIBRI_CHAR_WIDTH_EM = 0.50                      # avg advance width, lowercase-heavy prose

# Fixed vertical cost of each rendered element, in points (font + space_before/after
# as build() sets them).
COST_NAME = 16 * 1.2
COST_CONTACT = 9 * 1.2 + 4
COST_HEADING = 11 * 1.2 + 8 + 2
COST_ENTRY_HEADER = LINE_HEIGHT_PT
COST_ENTRY_SUBLINE = LINE_HEIGHT_PT + 2
COST_SKILL_LINE = LINE_HEIGHT_PT

# Leave a little slack: the model is an estimate, and a resume that lands at
# 99% of the page is one font-substitution away from spilling. 20pt (~1.6
# lines) because real output was observed spilling slightly at 12pt.
SAFETY_MARGIN_PT = 20.0


def _wrapped_lines(text: str, width_in: float, font_pt: float = BODY_PT) -> int:
    chars_per_line = max(1, int((width_in * 72) / (font_pt * CALIBRI_CHAR_WIDTH_EM)))
    return max(1, -(-len(text) // chars_per_line))  # ceil


def estimate_height_pt(resume: dict) -> float:
    """Model the height build() will render, in points."""
    height = COST_NAME + COST_CONTACT

    if resume.get("education"):
        height += COST_HEADING
        for edu in resume["education"]:
            height += COST_ENTRY_HEADER + COST_ENTRY_SUBLINE

    for section in BULLET_SECTIONS:
        entries = resume.get(section) or []
        if not entries:
            continue
        height += COST_HEADING
        for entry in entries:
            height += COST_ENTRY_HEADER
            # Experience renders a title line under the header; projects/leadership don't.
            if section == "experience":
                height += COST_ENTRY_SUBLINE
            for bullet in entry.get("bullets", []):
                height += _wrapped_lines(bullet["text"], BULLET_WIDTH_IN) * LINE_HEIGHT_PT

    skills = resume.get("skills") or {}
    if skills:
        height += COST_HEADING
        for label, group in skills.items():
            items = flatten_skills(group)
            if items:
                line = f"{label}: {', '.join(items)}"
                height += _wrapped_lines(line, BODY_WIDTH_IN) * COST_SKILL_LINE

    return height


def fits_one_page(resume: dict) -> bool:
    return estimate_height_pt(resume) <= PAGE_HEIGHT_PT - SAFETY_MARGIN_PT


def _entry_score(entry: dict, rank: dict[str, int]) -> int:
    return sum(rank.get(b.get("id", ""), 0) for b in entry.get("bullets", []))


def fit_to_one_page(resume: dict, rank: dict[str, int] | None = None) -> tuple[dict, list[str]]:
    """Trim the resume until it fits on one page.

    `rank` maps bullet id -> keyword score (higher = keep); unscored bullets rank 0.

    Order of sacrifice, each step only while still over budget:
      1. Whole LEADERSHIP entries, weakest first. Measured against Word, the real
         base resume is two pages even when every entry is cut to its lead bullet —
         eleven entry headers plus education and skills don't fit. Something
         structural has to go, and a leadership line is the least load-bearing
         thing on the page.
      2. Non-lead bullets, weakest keyword score first. An entry's FIRST bullet is
         never dropped (§2.4) — the resume must still say what the candidate did,
         not merely what the ATS wants to read.
      3. A re-add pass: put the best dropped bullets back while they still fit, so
         the space freed in step 1 goes to the strongest content rather than to
         white space.

    Experience and project entries are never removed wholesale — work history is
    the story the resume exists to tell.

    Returns (trimmed resume, dropped bullet ids).
    """
    rank = rank or {}
    trimmed = {**resume, **{s: [{**e, "bullets": list(e.get("bullets", []))}
                                for e in (resume.get(s) or [])]
                            for s in BULLET_SECTIONS if resume.get(s)}}
    dropped: list[str] = []

    # 1. Weakest leadership entries.
    while not fits_one_page(trimmed) and (trimmed.get("leadership") or []):
        weakest = min(trimmed["leadership"], key=lambda e: _entry_score(e, rank))
        trimmed["leadership"] = [e for e in trimmed["leadership"] if e is not weakest]
        dropped.extend(b.get("id", "?") for b in weakest.get("bullets", []))

    # 2. Weakest non-lead bullets.
    while not fits_one_page(trimmed):
        candidates = [
            (rank.get(bullet.get("id", ""), 0), -len(entry["bullets"]), section, ei, bi)
            for section in BULLET_SECTIONS
            for ei, entry in enumerate(trimmed.get(section) or [])
            for bi, bullet in enumerate(entry["bullets"])
            if bi > 0
        ]
        if not candidates:
            break  # every entry is down to its lead bullet; nothing left to cut
        # Lowest score first; ties broken toward the entry that still has the most
        # bullets, then toward the last bullet in it.
        _, _, section, ei, bi = min(candidates, key=lambda c: (c[0], c[1], -c[4]))
        removed = trimmed[section][ei]["bullets"].pop(bi)
        dropped.append(removed.get("id", "?"))

    # 3. Re-add the best of what we cut, if it now fits.
    if dropped:
        origin = {
            b["id"]: (section, ei, bi)
            for section in BULLET_SECTIONS
            for ei, entry in enumerate(resume.get(section) or [])
            for bi, b in enumerate(entry.get("bullets", []))
            if b.get("id")
        }
        # A dropped leadership entry stays dropped — re-adding one bullet of it
        # would resurrect the entry header too, which is what we were buying back.
        readd = sorted(
            (bid for bid in dropped if bid in origin and origin[bid][0] != "leadership"),
            key=lambda bid: rank.get(bid, 0), reverse=True,
        )
        for bid in readd:
            section, ei, bi = origin[bid]
            bullet = resume[section][ei]["bullets"][bi]
            entry = trimmed[section][ei]
            # Restore it to its original relative position among the survivors.
            position = sum(1 for b in entry["bullets"] if origin.get(b.get("id", ""), (0, 0, -1))[2] < bi)
            entry["bullets"].insert(position, bullet)
            if fits_one_page(trimmed):
                dropped.remove(bid)
            else:
                entry["bullets"].pop(position)  # didn't fit; put it back on the cutting-room floor

    return trimmed, dropped


class ResumeBuildError(RuntimeError):
    pass


def load_base(path: Path | None = None) -> dict:
    path = path or RESUME_BASE_PATH
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ResumeBuildError(f"missing {path.name}") from None
    except json.JSONDecodeError:
        raise ResumeBuildError(f"{path.name} is not valid JSON") from None


def slug(text: str) -> str:
    return _SLUG_RE.sub("-", text.lower()).strip("-")[:40]


def output_path(job: dict, base_dir: Path | None = None) -> Path:
    base_dir = base_dir or GENERATED_DIR
    return base_dir / f"{job['id']}-{slug(job['company'])}-{slug(job['title'])}.docx"


def _heading(doc: Document, text: str) -> None:
    """Section heading with a thin bottom border as the divider — a border on
    the heading itself costs no vertical space, where a separate empty
    paragraph did (a full ~14pt line under every section header). Borders,
    not tables or shapes: those would break ATS parsers."""
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(8)
    p.paragraph_format.space_after = Pt(2)
    run = p.add_run(text)
    run.bold = True
    run.font.size = Pt(11)

    pPr = p._p.get_or_add_pPr()
    borders = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), "6")
    bottom.set(qn("w:color"), "999999")
    borders.append(bottom)
    pPr.append(borders)


def _entry_header(doc: Document, left_bold: str, left_rest: str, right: str) -> None:
    """One line: bold name on the left, dates right-aligned via a tab stop."""
    from docx.enum.text import WD_TAB_ALIGNMENT

    p = doc.add_paragraph()
    p.paragraph_format.space_after = Pt(0)
    p.paragraph_format.tab_stops.add_tab_stop(Inches(7.0), WD_TAB_ALIGNMENT.RIGHT)
    run = p.add_run(left_bold)
    run.bold = True
    if left_rest:
        p.add_run(f" — {left_rest}").italic = True
    p.add_run("\t" + right)


def _bullets(doc: Document, bullets: list[dict]) -> None:
    for b in bullets:
        p = doc.add_paragraph(style="List Bullet")
        p.paragraph_format.space_after = Pt(0)
        p.paragraph_format.left_indent = Inches(0.25)
        p.add_run(b["text"])


# --- Skills ordering (§4) --------------------------------------------------

def _relevant(term: str, wanted: list[str]) -> bool:
    from jobpilot.tailor.keyword_coverage import contains

    return any(contains(term, w) or contains(w, term) for w in wanted)


def _sort_group(group, wanted: list[str]):
    """JD-relevant terms first, original order otherwise. Sorting happens *inside*
    each sub-group, which is what preserves the strong/working split (§4): a
    'working' skill can never be promoted above a 'strong' one, because they are
    never in the same list."""
    if isinstance(group, dict):
        return {k: _sort_group(v, wanted) for k, v in group.items()}
    if isinstance(group, list):
        return sorted(group, key=lambda term: not _relevant(str(term), wanted))
    return group


# Per skills group (e.g. "domains"), how many JD-IRRELEVANT items may render.
# JD-relevant items always survive, so keyword coverage never loses; this only
# stops the base resume's ever-growing skill vocabulary from eating the page
# one wrapped line at a time (each saved line buys back roughly one bullet).
MAX_IRRELEVANT_SKILLS_PER_GROUP = 8


def _trim_group(group, wanted: list[str], budget: dict):
    """Drop irrelevant items beyond the group's budget. Relevant items are
    never dropped. Recurses in sub-group order, so 'strong' items spend the
    budget before 'working' ones — the same priority the sort gives them."""
    if isinstance(group, dict):
        return {k: _trim_group(v, wanted, budget) for k, v in group.items()}
    if isinstance(group, list):
        kept = []
        for term in group:
            if _relevant(str(term), wanted):
                kept.append(term)
            elif budget["left"] > 0:
                kept.append(term)
                budget["left"] -= 1
        return kept
    return group


def reorder_skills(skills: dict, profile: dict) -> dict:
    """Per-job skills ordering and trimming. Never adds a skill — the base
    resume is ground truth and only the user edits it (§'What NOT to do').
    Ordering puts JD-relevant terms first; trimming caps how many irrelevant
    ones render for THIS job (the base resume keeps them all)."""
    wanted = list(profile.get("must_have") or []) + list(profile.get("important") or [])
    if not skills or not wanted:
        return skills
    # Trimming protects every bucket coverage_score counts — a term matching
    # only a nice-to-have must still never be dropped.
    keep = wanted + list(profile.get("nice_to_have") or []) + list(profile.get("ats_phrases") or [])
    out = {}
    for label, group in skills.items():
        budget = {"left": MAX_IRRELEVANT_SKILLS_PER_GROUP}
        out[label] = _trim_group(_sort_group(group, wanted), keep, budget)
    return out


def missing_skill_keywords(resume: dict, profile: dict) -> list[str]:
    """JD must-have/important terms that appear nowhere in the base resume.

    These are NOT added. They're reported so the user can decide whether a term
    is a skill they actually have and forgot to list.
    """
    from jobpilot.tailor.keyword_coverage import contains

    haystack = to_text(resume)
    wanted = list(profile.get("must_have") or []) + list(profile.get("important") or [])
    return [term for term in wanted if not contains(haystack, term)]


def log_missing_keywords(job: dict, terms: list[str]) -> None:
    """Append to logs/missing_keywords.jsonl for the weekly digest (§8)."""
    if not terms:
        return
    LOGS_DIR = PROJECT_ROOT / "logs"
    LOGS_DIR.mkdir(exist_ok=True)
    entry = {
        "at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "job_id": job.get("id"),
        "company": job.get("company"),
        "title": job.get("title"),
        "missing": terms,
    }
    with open(LOGS_DIR / "missing_keywords.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")


def build(resume: dict, job: dict, out_path: Path | None = None) -> Path:
    """Write the docx. Raises ResumeBuildError if placeholders remain (§11)."""
    check = quality_check.check_placeholders(resume)
    if not check.ok:
        raise ResumeBuildError(
            "resume_base.json still has placeholders — fill them in first:\n  "
            + "\n  ".join(check.reasons)
        )

    doc = Document()
    for section in doc.sections:
        section.top_margin = section.bottom_margin = Inches(0.5)
        section.left_margin = section.right_margin = Inches(0.7)

    style = doc.styles["Normal"]
    style.font.name = "Calibri"
    style.font.size = Pt(10)

    header = resume["header"]
    name_p = doc.add_paragraph()
    name_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    name_p.paragraph_format.space_after = Pt(0)
    name_run = name_p.add_run(header["name"])
    name_run.bold = True
    name_run.font.size = Pt(16)

    contact_p = doc.add_paragraph()
    contact_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    contact_p.paragraph_format.space_after = Pt(4)
    contact_p.add_run(header["contact_line"]).font.size = Pt(9)

    if resume.get("education"):
        _heading(doc, SECTION_EDUCATION)
        for edu in resume["education"]:
            _entry_header(doc, edu["school"], edu.get("location", ""), edu.get("dates", ""))
            p = doc.add_paragraph()
            p.paragraph_format.space_after = Pt(2)
            p.add_run(edu["degree"]).italic = True
            if edu.get("note"):
                p.add_run(f" | {edu['note']}")

    if resume.get("experience"):
        _heading(doc, SECTION_EXPERIENCE)
        for exp in resume["experience"]:
            _entry_header(doc, exp["company"], exp.get("location", ""), exp.get("dates", ""))
            p = doc.add_paragraph()
            p.paragraph_format.space_after = Pt(0)
            p.add_run(exp["title"]).italic = True
            _bullets(doc, exp.get("bullets", []))

    if resume.get("projects"):
        _heading(doc, SECTION_PROJECTS)
        for proj in resume["projects"]:
            _entry_header(doc, proj["name"], "", proj.get("dates", ""))
            _bullets(doc, proj.get("bullets", []))

    if resume.get("leadership"):
        _heading(doc, SECTION_LEADERSHIP)
        for entry in resume["leadership"]:
            _entry_header(doc, entry["org"], entry.get("role") or "", entry.get("dates", ""))
            _bullets(doc, entry.get("bullets", []))

    if resume.get("skills"):
        _heading(doc, SECTION_SKILLS)
        for label, group in resume["skills"].items():
            items = flatten_skills(group)
            if not items:
                continue
            p = doc.add_paragraph()
            p.paragraph_format.space_after = Pt(0)
            p.add_run(f"{label.replace('_', ' ').title()}: ").bold = True
            p.add_run(", ".join(items))

    out_path = out_path or output_path(job)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(out_path)
    return out_path


def to_text(resume: dict) -> str:
    """Plain-text projection of the resume, for the strength score and screener."""
    lines = [resume["header"]["name"], resume["header"]["contact_line"], ""]
    for edu in resume.get("education", []):
        lines.append(f"{edu['school']} - {edu['degree']} ({edu.get('dates','')}) {edu.get('note','')}")
    lines.append("")
    for section in BULLET_SECTIONS:
        for entry in resume.get(section, []):
            name = entry.get("company") or entry.get("name") or entry.get("org", "")
            title = entry.get("title") or entry.get("role") or ""
            lines.append(f"{name} {title} ({entry.get('dates','')})".strip())
            lines.extend(f"- {b['text']}" for b in entry.get("bullets", []))
            lines.append("")
    for label, group in (resume.get("skills") or {}).items():
        items = flatten_skills(group)
        if items:
            lines.append(f"{label.replace('_', ' ').title()}: {', '.join(items)}")
    return "\n".join(lines)
