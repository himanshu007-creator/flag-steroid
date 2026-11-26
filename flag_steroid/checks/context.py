"""Everything a check needs about one experiment, loaded once from the mirrored Flagsmith config."""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy.ext.asyncio import AsyncEngine

from .. import db
from ..events import source

CONTROL = "control"  # Flagsmith's key for the non-MV arm (exposures carry value "control"); verified in spike notes §4


@dataclass(slots=True)
class ExperimentContext:
    id: int
    name: str
    status: str
    environment_id: int
    env_key: str
    feature_id: int
    feature: str
    started_at: datetime | None
    ended_at: datetime | None
    metric_events: list[str]
    mv_options: list[dict]                      # fs_mv_option rows
    split: dict[str, float] = field(default_factory=dict)  # variant key -> expected share (0..1), control included
    rollout_percentage: float = 100.0
    events_engine: AsyncEngine | None = None
    events_table: str = source.TABLE

    @property
    def window_end(self) -> datetime:
        return self.ended_at or datetime.now(UTC)

    def eng(self) -> AsyncEngine:
        return self.events_engine or source.engine()


def split_from_rollout(rollout: dict | None, mv_options: list[dict]) -> tuple[dict[str, float], float]:
    """Expected variant shares inside the rollout: MV allocations by option key, control = remainder."""
    if not rollout:
        return {}, 100.0
    keys = {o["id"]: (o.get("key") or f"option-{o['id']}") for o in mv_options}
    shares: dict[str, float] = {}
    for v in rollout.get("multivariate_feature_state_values") or []:
        shares[keys.get(v["multivariate_feature_option"], f"option-{v['multivariate_feature_option']}")] = float(v["percentage_allocation"]) / 100
    shares[CONTROL] = max(0.0, 1 - sum(shares.values()))
    return shares, float(rollout.get("rollout_percentage") or 100)


async def load(experiment: int | str) -> ExperimentContext:
    where = "x.id = :key" if str(experiment).isdigit() else "lower(x.name) = lower(:key)"
    row = await db.fetch_one(
        f"select x.*, e.api_key, f.name as feature_name from fs_experiment x join fs_environment e on e.id = x.environment_id "
        f"join fs_feature f on f.id = x.feature_id where {where}", key=int(experiment) if str(experiment).isdigit() else experiment)
    if not row:
        raise LookupError(f"experiment {experiment!r} not found; run `steroid sync` or check the name/id")
    mv = await db.fetch_all("select * from fs_mv_option where feature_id = :f order by id", f=row["feature_id"])
    metrics = row["metrics"] if isinstance(row["metrics"], list) else json.loads(row["metrics"] or "[]")
    ids = [m["metric"] if isinstance(m.get("metric"), int) else (m.get("metric") or {}).get("id") for m in metrics]
    events = [r["event"] for r in await db.fetch_all("select event from fs_metric where id = any(:ids)", ids=[i for i in ids if i])] if ids else []
    rollout = row["rollout"] if isinstance(row["rollout"], dict) else json.loads(row["rollout"] or "null")
    split, pct = split_from_rollout(rollout, mv)
    return ExperimentContext(id=row["id"], name=row["name"], status=row["status"], environment_id=row["environment_id"], env_key=row["api_key"],
                             feature_id=row["feature_id"], feature=row["feature_name"], started_at=row["started_at"], ended_at=row["ended_at"],
                             metric_events=events, mv_options=mv, split=split, rollout_percentage=pct)
