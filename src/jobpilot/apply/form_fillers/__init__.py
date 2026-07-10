from __future__ import annotations

from jobpilot.apply import ats_detector
from jobpilot.apply.form_fillers.base import FillReport, FormFiller


def get_filler(url: str) -> FormFiller | None:
    from jobpilot.apply.form_fillers.ashby import AshbyFiller
    from jobpilot.apply.form_fillers.greenhouse import GreenhouseFiller
    from jobpilot.apply.form_fillers.lever import LeverFiller

    return {
        ats_detector.GREENHOUSE: GreenhouseFiller,
        ats_detector.LEVER: LeverFiller,
        ats_detector.ASHBY: AshbyFiller,
    }.get(ats_detector.detect(url), lambda: None)()


__all__ = ["FormFiller", "FillReport", "get_filler"]
