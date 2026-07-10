"""The same dropdowns on every application form (PLAN.md §12).

Greenhouse renders these as react-select comboboxes, not native <select>: an
`input[role=combobox]` labelled via aria-labelledby, whose menu of
`div.select__option` appears only after a click.

Two rules govern everything here:

1. **Never guess.** A dropdown is filled only when `profile.yaml` states an
   answer AND that answer exactly matches an option the form actually offers.
   No configured value, or no matching option, means the field is left blank and
   reported. §12: a wrong answer on an application is worse than a blank one.

2. **Nothing is inferred about the person.** Work authorization, veteran status,
   and disability status are facts JobPilot cannot deduce and must not assume.
   They come from config or they do not get answered. The EEO fields ship empty.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Read from the live Anthropic form, 2026-07-09. Kept here so a config value can
# be checked against reality before a browser ever opens.
KNOWN_OPTIONS = {
    "gender": ("Male", "Female", "Decline To Self Identify"),
    "hispanic_ethnicity": ("Yes", "No", "Decline To Self Identify"),
    "veteran_status": (
        "I am not a protected veteran",
        "I identify as one or more of the classifications of a protected veteran",
        "I don't wish to answer",
    ),
    "disability_status": (
        "Yes, I have a disability, or have had one in the past",
        "No, I do not have a disability and have not had one in the past",
        "I do not want to answer",
    ),
}


@dataclass(frozen=True)
class Rule:
    key: str
    section: str          # which profile.yaml block holds the answer
    pattern: re.Pattern


# Order matters: the sponsorship patterns are checked before the broader
# authorization one, because "require employment visa sponsorship" also contains
# the word "work".
RULES: tuple[Rule, ...] = (
    Rule("ai_policy_understood", "application_answers",
         re.compile(r"ai\s+policy", re.I)),
    Rule("requires_sponsorship", "application_answers",
         re.compile(r"require\s+(employment\s+)?visa\s+sponsorship|require\s+sponsorship", re.I)),
    Rule("authorized_to_work_us", "application_answers",
         re.compile(r"legally\s+authoriz|authorized\s+to\s+work", re.I)),
    Rule("open_to_in_person", "application_answers",
         re.compile(r"in.person|in\s+one\s+of\s+our\s+offices", re.I)),
    Rule("open_to_relocation", "application_answers",
         re.compile(r"open\s+to\s+relocation", re.I)),
    Rule("interviewed_recently", "application_answers",
         re.compile(r"interviewed.*(past|last)\s+\d+\s+months?", re.I)),
    Rule("interviewed_before", "application_answers",
         re.compile(r"ever\s+interviewed", re.I)),

    Rule("gender", "eeo", re.compile(r"^\s*gender\b", re.I)),
    # Checked before the broader race rule: this field's label is also about ethnicity.
    Rule("hispanic_ethnicity", "eeo", re.compile(r"hispanic|latino", re.I)),
    Rule("race_ethnicity", "eeo", re.compile(r"\brace\b", re.I)),
    Rule("veteran_status", "eeo", re.compile(r"veteran", re.I)),
    Rule("disability_status", "eeo", re.compile(r"disability", re.I)),
)


def rule_for(label: str) -> Rule | None:
    for rule in RULES:
        if rule.pattern.search(label):
            return rule
    return None


def answer_for(label: str, profile: dict) -> tuple[str, str] | None:
    """(configured answer, config path) for this question, or None to leave blank."""
    rule = rule_for(label)
    if rule is None:
        return None
    value = (profile.get(rule.section) or {}).get(rule.key)
    if value is None or str(value).strip() == "":
        return None
    return str(value).strip(), f"{rule.section}.{rule.key}"


def normalize_option(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", "", text)).strip().lower()


def match_option(wanted: str, options: list[str]) -> str | None:
    """Exact (normalized) match only. A near-match on a self-identification
    question is a wrong answer, not a helpful one."""
    target = normalize_option(wanted)
    for option in options:
        if normalize_option(option) == target:
            return option
    return None
