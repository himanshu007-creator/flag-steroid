"""Prune Flagsmith's events table, which Flagsmith never prunes (no delete path anywhere in the API).
Safe by construction: never the first exposure of an (identifier, feature, value), never anything inside a running experiment's window,
never anything newer than keep_days. Dry-run by default. Batches of 5000 by id."""
from __future__ import annotations

from sqlalchemy import text

from .. import db
from ..events import source

RUNNING = ("select feature_id, started_at, coalesce(ended_at, now()) as ended_at, (select name from fs_feature f where f.id = x.feature_id) as feature "
           "from fs_experiment x where status in ('running', 'paused') and started_at is not null")


async def plan(keep_days: int = 30) -> dict:
    windows = await db.fetch_all(RUNNING)
    eng = source.engine()
    t = source.TABLE
    guard = " and not (" + " or ".join(f"(e.feature_name = :f{i} and e.timestamp >= :s{i} and e.timestamp < :e{i})" for i in range(len(windows))) + ")" if windows else ""
    params = {f"f{i}": w["feature"] for i, w in enumerate(windows)} | {f"s{i}": w["started_at"] for i, w in enumerate(windows)} | {f"e{i}": w["ended_at"] for i, w in enumerate(windows)}
    dup_sql = (f"select e.id from {t} e join (select min(id) as keep, environment_key, feature_name, identifier, coalesce(value,'') as value from {t} "
               f"where event = '$flag_exposure' group by 2,3,4,5 having count(*) > 1) d on e.event = '$flag_exposure' and e.environment_key = d.environment_key "
               f"and e.feature_name = d.feature_name and e.identifier = d.identifier and coalesce(e.value,'') = d.value and e.id <> d.keep where true{guard}")
    old_sql = f"select e.id from {t} e where e.timestamp < now() - make_interval(days => :days){guard}"
    dups = [r["id"] for r in await db.fetch_all(dup_sql, eng, **params)]
    olds = [r["id"] for r in await db.fetch_all(old_sql, eng, days=keep_days, **params)]
    ids = sorted(set(dups) | set(olds))
    return {"duplicate_exposures": len(dups), "older_than_days": len(olds), "total_rows": len(ids), "estimated_mb": round(len(ids) * 350 / 1e6, 2),
            "protected_windows": [{"feature": w["feature"], "from": w["started_at"], "to": w["ended_at"]} for w in windows], "ids": ids}


async def execute(ids: list[int]) -> int:
    eng = source.engine()
    n = 0
    async with eng.begin() as conn:
        for i in range(0, len(ids), 5000):
            res = await conn.execute(text(f"delete from {source.TABLE} where id = any(:ids)"), {"ids": ids[i:i + 5000]})
            n += res.rowcount or 0
    return n
