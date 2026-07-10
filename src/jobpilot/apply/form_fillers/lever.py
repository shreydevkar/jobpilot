"""Lever. Uses a single full-name field and `urls[...]` inputs for profiles."""

from __future__ import annotations

from jobpilot.apply.form_fillers.base import FormFiller


class LeverFiller(FormFiller):
    ats = "lever"

    TEXT_FIELDS = {
        "full_name": ("input[name='name']", "input#name"),
        "email": ("input[name='email']", "input#email", "input[type='email']"),
        "phone": ("input[name='phone']", "input#phone", "input[type='tel']"),
        "location": ("input[name='location']", "input#location"),
        "linkedin": ("input[name='urls[LinkedIn]']", "input[name*='linkedin' i]"),
        "github": ("input[name='urls[GitHub]']", "input[name*='github' i]"),
    }

    RESUME_FIELDS = ("input[name='resume']", "input[type='file'][name*='resume' i]",
                     "input[type='file']")

    COVER_LETTER_FIELDS = ("textarea[name='comments']", "textarea[name*='cover' i]")
