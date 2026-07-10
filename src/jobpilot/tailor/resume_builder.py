"""Render a tailored resume JSON into a docx.

Deliberately NOT a .docx.j2 template (that would need docxtpl, a dependency the
plan forbids). python-docx builds the document directly, which also lets us
guarantee the ATS-parseability properties strength_score checks for: one column,
no tables, no text boxes, no images, standard section headers.
"""

from __future__ import annotations

import json
import re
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
    p = doc.add_paragraph()
    p.paragraph_format.space_before = Pt(8)
    p.paragraph_format.space_after = Pt(2)
    run = p.add_run(text)
    run.bold = True
    run.font.size = Pt(11)


def _rule(doc: Document) -> None:
    """A thin horizontal line, drawn as a bottom border on an empty paragraph —
    tables and shapes would break ATS parsers."""
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    p = doc.add_paragraph()
    p.paragraph_format.space_after = Pt(2)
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
        _rule(doc)
        for edu in resume["education"]:
            _entry_header(doc, edu["school"], edu.get("location", ""), edu.get("dates", ""))
            p = doc.add_paragraph()
            p.paragraph_format.space_after = Pt(2)
            p.add_run(edu["degree"]).italic = True
            if edu.get("note"):
                p.add_run(f" | {edu['note']}")

    if resume.get("experience"):
        _heading(doc, SECTION_EXPERIENCE)
        _rule(doc)
        for exp in resume["experience"]:
            _entry_header(doc, exp["company"], exp.get("location", ""), exp.get("dates", ""))
            p = doc.add_paragraph()
            p.paragraph_format.space_after = Pt(0)
            p.add_run(exp["title"]).italic = True
            _bullets(doc, exp.get("bullets", []))

    if resume.get("projects"):
        _heading(doc, SECTION_PROJECTS)
        _rule(doc)
        for proj in resume["projects"]:
            _entry_header(doc, proj["name"], "", proj.get("dates", ""))
            _bullets(doc, proj.get("bullets", []))

    if resume.get("leadership"):
        _heading(doc, SECTION_LEADERSHIP)
        _rule(doc)
        for entry in resume["leadership"]:
            _entry_header(doc, entry["org"], entry.get("role") or "", entry.get("dates", ""))
            _bullets(doc, entry.get("bullets", []))

    if resume.get("skills"):
        _heading(doc, SECTION_SKILLS)
        _rule(doc)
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
