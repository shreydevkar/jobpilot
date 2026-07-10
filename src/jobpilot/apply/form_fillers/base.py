"""Defensive form filling (PLAN.md §12).

Rules, in order of importance:
  1. NEVER click submit. Not even a "review" button that might submit.
  2. NEVER guess a value. An unrecognized field is left blank and reported,
     so the human fills it during review.
  3. A field that isn't present is not an error — ATS forms vary per company.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

# Anything matching these is never clicked, as a defense-in-depth backstop
# against a filler accidentally targeting the submit control.
FORBIDDEN_CLICK_PATTERNS = ("submit", "apply now", "send application", "finish")

FILL_TIMEOUT_MS = 2_000

# A React form re-renders after hydration and silently discards a value written
# too early, so every write is read back. Retries re-query: hydration detaches
# the old element handles.
FILL_ATTEMPTS = 5
SETTLE_MS = 400
# Verifying the instant after writing proves nothing: the re-render lands later.
# Every apparent success is re-checked once the page has had a moment.
VERIFY_SETTLE_MS = 250

_NON_ALNUM = re.compile(r"\W+")


@dataclass
class FillReport:
    ats: str
    filled: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    uploaded: list[str] = field(default_factory=list)
    answered: list[str] = field(default_factory=list)
    unverified: list[str] = field(default_factory=list)
    answers_path: Path | None = None
    promoted: list[str] = field(default_factory=list)

    @property
    def needs_attention(self) -> bool:
        return bool(self.skipped or self.unverified)


class FormFiller:
    ats: str = "unknown"

    # Subclasses provide ordered selector candidates per logical field.
    TEXT_FIELDS: dict[str, tuple[str, ...]] = {}
    RESUME_FIELDS: tuple[str, ...] = ()
    COVER_LETTER_FIELDS: tuple[str, ...] = ()

    def values(self, profile: dict) -> dict[str, str]:
        """Map profile.yaml onto this ATS's logical field names."""
        name = profile.get("name", "")
        first, _, last = name.partition(" ")
        return {
            "first_name": first,
            "last_name": last or first,
            "full_name": name,
            "email": profile.get("email", ""),
            "phone": str(profile.get("phone", "")),
            "location": profile.get("location", ""),
            "linkedin": _url(profile.get("linkedin")),
            "github": _url(profile.get("github")),
        }

    def fill(self, page, profile: dict, resume_path: Path | None = None,
             cover_letter: str | None = None, scan_unhandled: bool = True) -> FillReport:
        """Set scan_unhandled=False when the caller will fill open-ended answers
        afterwards and wants to scan for leftovers once, at the end."""
        report = FillReport(ats=self.ats)
        values = self.values(profile)

        for logical, selectors in self.TEXT_FIELDS.items():
            value = values.get(logical, "")
            if not value:
                report.skipped.append(f"{logical} (no value in profile.yaml)")
                continue
            if _try_fill(page, selectors, value):
                report.filled.append(logical)
            else:
                report.skipped.append(f"{logical} (field not found)")

        if resume_path and self.RESUME_FIELDS:
            if _try_upload(page, self.RESUME_FIELDS, resume_path):
                report.uploaded.append("resume")
            else:
                report.skipped.append("resume upload (field not found)")

        if cover_letter and self.COVER_LETTER_FIELDS:
            if _try_fill(page, self.COVER_LETTER_FIELDS, cover_letter):
                report.filled.append("cover_letter")
            else:
                report.skipped.append("cover_letter (field not found)")

        if scan_unhandled:
            report.skipped.extend(self.unhandled_questions(page))
        return report

    def unhandled_questions(self, page) -> list[str]:
        """Required inputs we didn't touch — the human must answer them.
        We never guess: a wrong answer on an application is worse than a blank."""
        found: list[str] = []
        try:
            required = page.query_selector_all(
                "input[required], select[required], textarea[required], "
                "input[aria-required='true'], select[aria-required='true']"
            )
        except Exception:
            return found

        for element in required:
            try:
                if element.get_attribute("type") in ("hidden", "file"):
                    continue
                if (element.input_value() or "").strip():
                    continue
                label = (
                    element.get_attribute("aria-label")
                    or element.get_attribute("name")
                    or element.get_attribute("id")
                    or "unnamed field"
                )
                found.append(f"unanswered required question: {label}")
            except Exception:
                continue
        return found


def _url(value: str | None) -> str:
    if not value:
        return ""
    return value if value.startswith("http") else f"https://{value}"


def _query(page, selector: str):
    try:
        return page.query_selector(selector)
    except Exception:
        return None


def _read_value(page, selectors: tuple[str, ...]) -> str | None:
    for selector in selectors:
        element = _query(page, selector)
        if element is None:
            continue
        try:
            return element.input_value() or ""
        except Exception:  # handle detached by a re-render
            continue
    return None


def _same(actual: str, expected: str) -> bool:
    """Did our value land? Widgets reformat as they please (a phone field turns
    '+1-555-555-0123' into '+15555550123'), so compare on alphanumerics."""
    if not actual.strip():
        return False
    a, e = _NON_ALNUM.sub("", actual).lower(), _NON_ALNUM.sub("", expected).lower()
    return a == e or e in a or a in e


def _try_fill(page, selectors: tuple[str, ...], value: str) -> bool:
    """Fill, then VERIFY the value survived.

    A fill that didn't raise is not a fill that stuck: job-boards.greenhouse.io
    attaches its inputs ~45ms after domcontentloaded and hydrates ~500ms later,
    discarding anything written in between. Reporting that write as 'filled' is
    how a form reaches the human looking done while being empty.
    """
    for _ in range(FILL_ATTEMPTS):
        for selector in selectors:
            element = _query(page, selector)
            if element is None:
                continue
            try:
                element.fill(value, timeout=FILL_TIMEOUT_MS)
            except Exception:
                continue

        current = _read_value(page, selectors)
        if current is None:
            return False  # no such field on this form; not an error
        if _same(current, value):
            # Confirm it survives the re-render before believing it.
            page.wait_for_timeout(VERIFY_SETTLE_MS)
            settled = _read_value(page, selectors)
            if settled is not None and _same(settled, value):
                return True
        page.wait_for_timeout(SETTLE_MS)

    return False


def _upload_landed(page, selectors: tuple[str, ...], filename: str) -> bool:
    for selector in selectors:
        element = _query(page, selector)
        if element is None:
            continue
        try:
            if element.evaluate("e => e.files.length") > 0:
                return True
        except Exception:
            continue
    # Greenhouse replaces the file input with a filename chip once it accepts.
    try:
        return filename in page.inner_text("body")
    except Exception:
        return False


def _try_upload(page, selectors: tuple[str, ...], path: Path) -> bool:
    if not path.exists():
        return False
    for _ in range(FILL_ATTEMPTS):
        for selector in selectors:
            element = _query(page, selector)
            if element is None:
                continue
            try:
                element.set_input_files(str(path), timeout=FILL_TIMEOUT_MS)
            except Exception:
                continue

        if _upload_landed(page, selectors, path.name):
            page.wait_for_timeout(VERIFY_SETTLE_MS)
            if _upload_landed(page, selectors, path.name):
                return True
        page.wait_for_timeout(SETTLE_MS)

    return False
