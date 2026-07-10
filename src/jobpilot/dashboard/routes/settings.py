from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse

from jobpilot import config_writer
from jobpilot.config import ConfigError, load_profile, load_scoring_weights, load_sources
from jobpilot.dashboard.app import templates

router = APIRouter()


def _context(request: Request, message: str = "", tone: str = "") -> dict:
    return {
        "active_page": "settings",
        "today": date.today().strftime("%b %d, %Y"),
        "profile": load_profile(),
        "sources": load_sources(),
        "weights": load_scoring_weights(),
        "message": message,
        "tone": tone,
    }


@router.get("/settings", response_class=HTMLResponse)
def settings(request: Request):
    return templates.TemplateResponse(request, "settings.html", _context(request))


@router.post("/settings/profile", response_class=HTMLResponse)
async def save_profile(request: Request):
    form = await request.form()

    def csv_list(key: str) -> list[str]:
        return [v.strip() for v in (form.get(key) or "").split(",") if v.strip()]

    updates = {
        "name": form.get("name", ""),
        "email": form.get("email", ""),
        "phone": form.get("phone", ""),
        "location": form.get("location", ""),
        "linkedin": form.get("linkedin", ""),
        "github": form.get("github", ""),
        "requires_sponsorship": form.get("requires_sponsorship") == "on",
        "preferred_locations": csv_list("preferred_locations"),
        "exclusions": csv_list("exclusions"),
    }
    try:
        path = config_writer.update_profile(updates)
    except ConfigError as exc:
        return templates.TemplateResponse(request, "settings.html", _context(request, str(exc), "error"))

    return templates.TemplateResponse(
        request, "settings.html", _context(request, f"Saved to {path.name} (backup written).", "success")
    )


@router.post("/settings/sources", response_class=HTMLResponse)
async def save_sources(request: Request):
    form = await request.form()
    current = load_sources()

    enabled = {name: (form.get(f"enabled__{name}") == "on") for name in current}
    companies = {
        name: [c.strip() for c in (form.get(f"companies__{name}") or "").split(",") if c.strip()]
        for name in current
        if "companies" in current[name]
    }
    try:
        path = config_writer.update_sources(enabled, companies)
    except ConfigError as exc:
        return templates.TemplateResponse(request, "settings.html", _context(request, str(exc), "error"))

    return templates.TemplateResponse(
        request, "settings.html", _context(request, f"Saved to {path.name} (backup written).", "success")
    )


@router.post("/settings/weights", response_class=HTMLResponse)
async def save_weights(request: Request):
    form = await request.form()
    current = load_scoring_weights()

    updated: dict[str, dict[str, float]] = {}
    for track, factors in current.items():
        updated[track] = {}
        for factor in factors:
            raw = form.get(f"{track}__{factor}")
            try:
                updated[track][factor] = float(raw)
            except (TypeError, ValueError):
                updated[track][factor] = factors[factor]

    try:
        path = config_writer.update_scoring_weights(updated)
    except ConfigError as exc:
        return templates.TemplateResponse(request, "settings.html", _context(request, str(exc), "error"))

    return templates.TemplateResponse(
        request,
        "settings.html",
        _context(request, f"Saved to {path.name}. Re-run `jobpilot score --rescore-all` to apply.", "success"),
    )
