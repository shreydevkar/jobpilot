"""Drive react-select comboboxes on application forms (PLAN.md §12).

Greenhouse ships no native <select>. Each dropdown is an `input[role=combobox]`
that reveals `div.select__option` nodes only once clicked, and commits its value
into a `.select__control` container.

The safety rule is the same as everywhere else in apply/: fill only what the
profile states, match only exactly, verify the value landed, and report anything
left blank. A wrong answer on a self-identification question is not a small bug.
"""

from __future__ import annotations

from dataclasses import dataclass

from jobpilot.apply import standard_questions

OPEN_TIMEOUT_MS = 2_000
MENU_SETTLE_MS = 300
VERIFY_SETTLE_MS = 250

# The visible text of a react-select combobox, once something is chosen.
_CONTROL_TEXT_JS = """
(el) => {
  const control = el.closest('[class*="select__control"]')
               || el.closest('[class*="select__value-container"]')
               || el.parentElement?.parentElement;
  return control ? control.innerText.replace(/\\s+/g, ' ').trim() : '';
}
"""

_LABEL_JS = """
(el) => {
  const ids = (el.getAttribute('aria-labelledby') || '').split(/\\s+/).filter(Boolean);
  for (const id of ids) {
    const n = document.getElementById(id);
    if (n && n.innerText.trim()) return n.innerText.replace(/\\s+/g, ' ').trim();
  }
  return el.getAttribute('aria-label') || '';
}
"""


@dataclass
class DropdownReport:
    answered: list[str]
    skipped: list[str]


def _label(element) -> str:
    try:
        return (element.evaluate(_LABEL_JS) or "").strip()
    except Exception:
        return ""


def _already_set(element) -> bool:
    try:
        text = element.evaluate(_CONTROL_TEXT_JS) or ""
    except Exception:
        return False
    return bool(text.strip()) and "select..." not in text.strip().lower()


def _open_options(page, element) -> list:
    try:
        element.click(timeout=OPEN_TIMEOUT_MS)
    except Exception:
        return []
    page.wait_for_timeout(MENU_SETTLE_MS)
    try:
        return page.query_selector_all("div.select__option")
    except Exception:
        return []


def _close(page) -> None:
    try:
        page.keyboard.press("Escape")
    except Exception:
        pass


def select(page, element, wanted: str) -> bool:
    """Choose `wanted` from this combobox, or leave it untouched. Verifies."""
    nodes = _open_options(page, element)
    if not nodes:
        return False

    texts = []
    for node in nodes:
        try:
            texts.append(node.inner_text().strip())
        except Exception:
            texts.append("")

    chosen = standard_questions.match_option(wanted, texts)
    if chosen is None:
        _close(page)
        return False

    try:
        nodes[texts.index(chosen)].click(timeout=OPEN_TIMEOUT_MS)
    except Exception:
        _close(page)
        return False

    page.wait_for_timeout(VERIFY_SETTLE_MS)
    try:
        landed = element.evaluate(_CONTROL_TEXT_JS) or ""
    except Exception:
        return False
    return standard_questions.normalize_option(chosen) in standard_questions.normalize_option(landed)


MAX_PASSES = 3


def _pass(page, profile: dict, report: DropdownReport, seen: set[str]) -> int:
    try:
        boxes = page.query_selector_all("input[role='combobox']")
    except Exception:
        return 0

    answered_now = 0
    for element in boxes:
        label = _label(element)
        if not label or label in seen or _already_set(element):
            continue

        resolved = standard_questions.answer_for(label, profile)
        if resolved is None:
            rule = standard_questions.rule_for(label)
            reason = (f"no value for {rule.section}.{rule.key} in profile.yaml"
                      if rule else "unrecognized question")
            seen.add(label)
            report.skipped.append(f"{label[:60]} ({reason})")
            continue

        wanted, source = resolved
        seen.add(label)
        if select(page, element, wanted):
            report.answered.append(f"{label[:60]} -> {wanted}")
            answered_now += 1
        else:
            report.skipped.append(
                f"{label[:60]} (no option matching {wanted!r} from {source})")

    return answered_now


def fill_all(page, profile: dict) -> DropdownReport:
    """Answer every dropdown the profile has an answer for. Never guesses.

    Re-scans after each pass: answering one question can reveal another. On the
    real Greenhouse EEO section, 'Please identify your race' does not exist in the
    DOM until 'Are you Hispanic/Latino?' has been answered.
    """
    report = DropdownReport(answered=[], skipped=[])
    seen: set[str] = set()
    for _ in range(MAX_PASSES):
        if _pass(page, profile, report, seen) == 0:
            break  # nothing new answered, so nothing new can appear
    return report
