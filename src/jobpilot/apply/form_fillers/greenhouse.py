"""Greenhouse. Two form generations are in the wild: the legacy
`job_application[...]` names and the current `job-boards.greenhouse.io` ids."""

from __future__ import annotations

from jobpilot.apply.form_fillers.base import FormFiller


class GreenhouseFiller(FormFiller):
    ats = "greenhouse"

    TEXT_FIELDS = {
        "first_name": ("#first_name", "input[name='job_application[first_name]']",
                       "input[autocomplete='given-name']"),
        "last_name": ("#last_name", "input[name='job_application[last_name]']",
                      "input[autocomplete='family-name']"),
        "email": ("#email", "input[name='job_application[email]']", "input[type='email']"),
        "phone": ("#phone", "input[name='job_application[phone]']", "input[type='tel']"),
        "linkedin": ("input[name*='linkedin' i]", "input[id*='linkedin' i]"),
        "github": ("input[name*='github' i]", "input[id*='github' i]"),
    }

    RESUME_FIELDS = ("input#resume", "input[type='file'][name*='resume' i]",
                     "input[type='file'][id*='resume' i]", "input[type='file']")

    COVER_LETTER_FIELDS = ("textarea#cover_letter_text", "textarea[name*='cover_letter' i]",
                           "textarea[id*='cover' i]")
