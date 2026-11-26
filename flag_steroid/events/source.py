"""Where experiment events live. Flagsmith-DB mode only (D31): Flagsmith's own `experimentation_sdkexperimentationevent`
table, read through FLAGSMITH_DATABASE_URL. Column names match Flagsmith's model; `timestamp` is the SDK time,
`collected_at` the server time. Tests point TABLE at a mimic table in the steroid DB."""
from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncEngine

from .. import db

TABLE = "experimentation_sdkexperimentationevent"


def engine() -> AsyncEngine:
    eng = db.flagsmith_engine()
    if eng is None:
        raise RuntimeError("FLAGSMITH_DATABASE_URL is not set; the experiment checks read Flagsmith's events table directly")
    return eng
