"""Defensive form filling (PLAN.md §12).

Rules, in order of importance:
  1. NEVER click submit. Not even a "review" button that might submit.
  2. NEVER guess a value. An unrecognized field is left blank and reported,
     so the human fills it during review.
  3. A field that isn't present is not an error — ATS forms vary per company.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

# Anything matching these is never clicked, as a defense-in-depth backstop
# against a filler accidentally targeting the submit control.
FORBIDDEN_CLICK_PATTERNS = ("submit", "apply now", "send application", "finish")

FILL_TIMEOUT_MS = 2_000


@dataclass
class FillReport:
    ats: str
    filled: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    uploaded: list[str] = field(default_factory=list)

    @property
    def needs_attention(self) -> bool:
        return bool(self.skipped)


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
             cover_letter: str | None = None) -> FillReport:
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


def _try_fill(page, selectors: tuple[str, ...], value: str) -> bool:
    for selector in selectors:
        try:
            element = page.query_selector(selector)
            if element is None:
                continue
            element.fill(value, timeout=FILL_TIMEOUT_MS)
            return True
        except Exception:
            continue
    return False


def _try_upload(page, selectors: tuple[str, ...], path: Path) -> bool:
    if not path.exists():
        return False
    for selector in selectors:
        try:
            element = page.query_selector(selector)
            if element is None:
                continue
            element.set_input_files(str(path), timeout=FILL_TIMEOUT_MS)
            return True
        except Exception:
            continue
    return False
