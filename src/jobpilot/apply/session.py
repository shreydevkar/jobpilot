"""Playwright browser session for form prefill (PLAN.md §12).

Headed only. Headless is refused at the API level, not merely by convention:
the visible browser IS the safety mechanism that keeps a human in the loop.
"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[3]
STATE_PATH = PROJECT_ROOT / "data" / "browser_state.json"


class HeadlessRefused(RuntimeError):
    """§2/§19: `apply` never runs headless."""


@contextmanager
def browser_page(headless: bool = False, state_path: Path | None = None, slow_mo: int = 0):
    """Yield a Playwright page with persisted cookies, so repeat applications
    at the same ATS don't re-prompt for login."""
    if headless:
        raise HeadlessRefused(
            "apply must run headed — the human review step before submit is the safety net"
        )

    from playwright.sync_api import sync_playwright

    state_path = state_path or STATE_PATH
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False, slow_mo=slow_mo)
        context = browser.new_context(
            storage_state=str(state_path) if state_path.exists() else None,
            viewport={"width": 1400, "height": 950},
        )
        page = context.new_page()
        try:
            yield page
        finally:
            try:
                state_path.parent.mkdir(parents=True, exist_ok=True)
                context.storage_state(path=str(state_path))
            except Exception:
                pass  # a failed cookie save must never lose the user's filled form
            context.close()
            browser.close()
