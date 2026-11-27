"""Flagsmith's experiment results query, reproduced exactly so our numbers reconcile with theirs (spike notes §10):
- window: started_at <= timestamp < coalesce(ended_at, now())
- per identity: variant = the single distinct coalesce(value,''); more than one → quarantined (excluded_identities)
- conversions: metric events for the same identifier with timestamp >= first_exposure, inside the window; count → sum = events
Everything else flag-steroid reports (orphans, pre-exposure, wrong case, duplicates) is what this query silently drops."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine

from .. import db
from ..events import source

RESULTS_SQL = """
with w as (
  select cast(:started as timestamptz) as t0, coalesce(cast(:ended as timestamptz), now()) as t1
),
exposures as (
  select identifier,
         case when count(distinct coalesce(value, '')) = 1 then min(coalesce(value, '')) else '' end as variant,
         case when count(distinct coalesce(value, '')) > 1 then 1 else 0 end as quarantined,
         min(e.timestamp) as first_exposure
  from {table} e, w
  where e.environment_key = :env_key and e.event = '$flag_exposure' and e.feature_name = :feature
    and e.timestamp >= w.t0 and e.timestamp < w.t1
  group by identifier
),
conversions as (
  select x.identifier, count(m.id) as n
  from exposures x
  left join {table} m on m.identifier = x.identifier and m.environment_key = :env_key and m.event = any(:metric_events)
       and m.timestamp >= x.first_exposure and m.timestamp >= (select t0 from w) and m.timestamp < (select t1 from w)
  where x.quarantined = 0
  group by x.identifier
)
select x.variant, count(*) as n, coalesce(sum(c.n), 0) as sum, sum(x.quarantined) as quarantined, count(*) filter (where c.n > 0) as converters
from exposures x left join conversions c on c.identifier = x.identifier
group by x.variant order by x.variant
"""


async def results(env_key: str, feature: str, metric_events: list[str], started_at: datetime, ended_at: datetime | None,
                  eng: AsyncEngine | None = None, table: str | None = None) -> dict[str, Any]:
    """Returns {"variants": {variant: {"n": identities, "sum": conversions}}, "excluded_identities": int}."""
    rows = await db.fetch_all(RESULTS_SQL.format(table=table or source.TABLE), eng or source.engine(), env_key=env_key, feature=feature,
                              metric_events=metric_events, started=started_at, ended=ended_at)
    out: dict[str, Any] = {"variants": {}, "excluded_identities": 0}
    for r in rows:
        if r["quarantined"]:
            out["excluded_identities"] += int(r["quarantined"])
        else:
            out["variants"][r["variant"]] = {"n": int(r["n"]), "sum": int(r["sum"]), "converters": int(r["converters"] or 0)}
    return out
