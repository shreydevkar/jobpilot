"""Ashby. Fields carry `_systemfield_*` names; the form is React-rendered, so
values must be typed into the live inputs rather than set on the DOM."""

from __future__ import annotations

from jobpilot.apply.form_fillers.base import FormFiller


class AshbyFiller(FormFiller):
    ats = "ashby"

    TEXT_FIELDS = {
        "full_name": ("input[name='_systemfield_name']", "input[id*='name' i]"),
        "email": ("input[name='_systemfield_email']", "input[type='email']"),
        "phone": ("input[name='_systemfield_phone']", "input[type='tel']"),
        "linkedin": ("input[name*='linkedin' i]",),
        "github": ("input[name*='github' i]",),
    }

    RESUME_FIELDS = ("input[type='file'][name*='resume' i]", "input[type='file']")

    COVER_LETTER_FIELDS = ("textarea[name*='cover' i]", "textarea")
