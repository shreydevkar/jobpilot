"""Find the open-ended questions on an application form.

These are the free-text boxes an ATS puts under the resume upload — "Why do you
want to work at X?", "Tell us about something you built." They are the fields
`form_fillers` deliberately leaves blank, because §12 forbids guessing.

A drafted answer the human reviews is not a guess, so `apply` fills these from
tailor/answers.py. Everything here is best-effort and defensive: an unreadable
label yields no question rather than a wrong one.
"""

from __future__ import annotations

from dataclasses import dataclass

# Handled by COVER_LETTER_FIELDS on the filler; not an open-ended question.
import re

_COVER_LETTER_HINTS = ("cover letter", "coverletter", "cover_letter")

# Labels shorter than this are placeholders; longer are page text swept up by a
# bad ancestor lookup.
MIN_LABEL_CHARS = 12
MAX_LABEL_CHARS = 600

# Catch-all boxes, not questions. Drafting an essay into "Additional Information"
# produces a near-duplicate of the real answer, because both are generated from
# the same voice.yaml. Leave them for the human.
_GENERIC_LABEL_RE = re.compile(
    r"^\W*(additional (information|info|details|comments)?|anything else"
    r"|other( information)?|comments?|notes?|optional|misc(ellaneous)?)\b",
    re.I,
)

# A real open-ended prompt either asks a question or issues an instruction.
# Everything else is a text box we have no business filling.
_QUESTION_RE = re.compile(
    r"\?|^\W*(why|how|what|when|where|which|who|tell us|tell me|describe|explain"
    r"|share|walk (us|me)|give (us|me)|in your own words|please describe)\b",
    re.I,
)

_LABEL_JS = """
(el) => {
  const clean = (s) => (s || '').replace(/\\s+/g, ' ').trim();

  // A form's word-count hint ("often 200-400 words") usually lives in a
  // description element, not the label. Losing it loses the length target.
  const described = () => {
    const ids = (el.getAttribute('aria-describedby') || '').split(/\\s+/).filter(Boolean);
    let out = ids.map((id) => {
      const n = document.getElementById(id);
      return n ? clean(n.innerText) : '';
    });
    if (el.id) {
      const d = document.getElementById(el.id + '-description');
      if (d) out.push(clean(d.innerText));
    }
    return out.filter(Boolean).join(' ');
  };

  const label = (() => {
    if (el.getAttribute('aria-label')) return clean(el.getAttribute('aria-label'));
    if (el.id) {
      const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (l) return clean(l.innerText);
    }
    const ancestor = el.closest('label');
    if (ancestor) return clean(ancestor.innerText);
    let sib = el.previousElementSibling;
    while (sib) {
      const t = clean(sib.innerText);
      if (t) return t;
      sib = sib.previousElementSibling;
    }
    const parent = el.parentElement;
    if (parent) {
      const l = parent.querySelector('label');
      if (l) return clean(l.innerText);
    }
    return clean(el.getAttribute('placeholder'));
  })();

  const desc = described();
  return desc && !label.includes(desc) ? `${label} ${desc}` : label;
}
"""


@dataclass
class FormQuestion:
    text: str
    element: object  # Playwright ElementHandle

    def __str__(self) -> str:
        return self.text


def _label_for(element) -> str:
    try:
        return (element.evaluate(_LABEL_JS) or "").strip()
    except Exception:
        return ""


def _already_answered(element) -> bool:
    try:
        return bool((element.input_value() or "").strip())
    except Exception:
        return False


def is_open_ended_question(label: str) -> bool:
    """Does this label ask something, as opposed to offering a spare text box?"""
    if not (MIN_LABEL_CHARS <= len(label) <= MAX_LABEL_CHARS):
        return False
    lowered = label.lower()
    if any(hint in lowered for hint in _COVER_LETTER_HINTS):
        return False
    if _GENERIC_LABEL_RE.match(label):
        return False
    return bool(_QUESTION_RE.search(label))


def extract(page) -> list[FormQuestion]:
    """Empty free-text boxes that actually ask a question, in DOM order."""
    try:
        elements = page.query_selector_all("textarea")
    except Exception:
        return []

    questions: list[FormQuestion] = []
    seen: set[str] = set()
    for element in elements:
        if _already_answered(element):
            continue
        label = _label_for(element)
        if not is_open_ended_question(label):
            continue
        lowered = label.lower()
        if lowered in seen:
            continue
        seen.add(lowered)
        questions.append(FormQuestion(text=label, element=element))
    return questions
