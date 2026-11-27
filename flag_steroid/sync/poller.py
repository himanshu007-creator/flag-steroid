"""Mirror the bits of Flagsmith config we join against (envs, features, MV options, segments, experiments, metrics)."""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime

import httpx

from .. import db
from ..config import settings
from .flagsmith_api import Flagsmith

log = logging.getLogger("steroid.sync")


async def sync_once(api: Flagsmith | None = None) -> dict[str, int]:
    own = api is None
    api = api or Flagsmith()
    now = datetime.now(UTC)
    counts = {"environments": 0, "features": 0, "mv_options": 0, "segments": 0, "experiments": 0, "metrics": 0}
    try:
        for org in await api.organisations():
            for p in await api.projects(org["id"]):
                envs = await api.environments(p["id"])
                for e in envs:
                    await db.execute("insert into fs_environment (id, api_key, name, project_id, project_name, synced_at) values "
                                     "(:id,:api_key,:name,:project_id,:project_name,:now) on conflict (id) do update set api_key=excluded.api_key, "
                                     "name=excluded.name, project_name=excluded.project_name, synced_at=excluded.synced_at",
                                     id=e["id"], api_key=e["api_key"], name=e["name"], project_id=p["id"], project_name=p["name"], now=now)
                    counts["environments"] += 1
                for f in await api.features(p["id"]):
                    await db.execute("insert into fs_feature (id, project_id, name, type, default_enabled, initial_value, created_at, synced_at) values "
                                     "(:id,:project_id,:name,:type,:default_enabled,:initial_value,cast(:created_at as timestamptz),:now) on conflict (id) do update set "
                                     "name=excluded.name, type=excluded.type, default_enabled=excluded.default_enabled, initial_value=excluded.initial_value, synced_at=excluded.synced_at",
                                     id=f["id"], project_id=p["id"], name=f["name"], type=f.get("type"), default_enabled=f.get("default_enabled"),
                                     initial_value=None if f.get("initial_value") is None else str(f["initial_value"]), created_at=f.get("created_date"), now=now)
                    counts["features"] += 1
                    if f.get("type") == "MULTIVARIATE":
                        for o in await api.mv_options(p["id"], f["id"]):
                            await db.execute("insert into fs_mv_option (id, feature_id, key, string_value, integer_value, boolean_value, default_percentage_allocation) "
                                             "values (:id,:feature_id,:key,:string_value,:integer_value,:boolean_value,:dpa) on conflict (id) do update set key=excluded.key, "
                                             "string_value=excluded.string_value, integer_value=excluded.integer_value, boolean_value=excluded.boolean_value, "
                                             "default_percentage_allocation=excluded.default_percentage_allocation",
                                             id=o["id"], feature_id=f["id"], key=o.get("key"), string_value=o.get("string_value"), integer_value=o.get("integer_value"),
                                             boolean_value=o.get("boolean_value"), dpa=o.get("default_percentage_allocation"))
                            counts["mv_options"] += 1
                for s in await api.segments(p["id"]):
                    await db.execute("insert into fs_segment (id, project_id, name, rules, synced_at) values (:id,:project_id,:name,cast(:rules as jsonb),:now) "
                                     "on conflict (id) do update set name=excluded.name, rules=excluded.rules, synced_at=excluded.synced_at",
                                     id=s["id"], project_id=p["id"], name=s["name"], rules=json.dumps(s.get("rules")), now=now)
                    counts["segments"] += 1
                for e in envs:
                    try:  # environment defaults per feature + number of segment overrides (drift page)
                        fstates = await api.list(f"/environments/{e['api_key']}/featurestates/")
                        ov_count: dict[int, int] = {}
                        for fs in fstates:  # feature-segments needs both filters; one call per feature (ponytail: fine below ~100 flags)
                            try:
                                ov_count[fs["feature"]] = len(await api.list("/features/feature-segments/", environment=e["id"], feature=fs["feature"]))
                            except httpx.HTTPStatusError:
                                ov_count[fs["feature"]] = 0
                        for fs in fstates:
                            if fs.get("feature_segment") is not None or fs.get("identity") is not None:
                                continue
                            await db.execute("insert into fs_feature_state (environment_id, feature_id, enabled, value, segment_overrides, synced_at) values (:e,:f,:en,:v,:o,:now) "
                                             "on conflict (environment_id, feature_id) do update set enabled=excluded.enabled, value=excluded.value, segment_overrides=excluded.segment_overrides, synced_at=excluded.synced_at",
                                             e=e["id"], f=fs["feature"], en=fs.get("enabled"), v=None if fs.get("feature_state_value") is None else str(fs["feature_state_value"]), o=ov_count.get(fs["feature"], 0), now=now)
                    except httpx.HTTPStatusError as ex:
                        log.info("featurestates unavailable for env %s: %s", e["name"], ex.response.status_code)
                    try:
                        exps = await api.experiments(e["api_key"])
                        mets = await api.metrics(e["api_key"])
                    except httpx.HTTPStatusError as ex:  # experimentation disabled on this instance
                        log.info("experiments unavailable for env %s: %s", e["name"], ex.response.status_code)
                        continue
                    for x in exps:
                        feat = x.get("feature")
                        feat_id = feat.get("id") if isinstance(feat, dict) else feat
                        if "experiment_rollout" not in x:  # list serializer omits the rollout; the detail has it
                            x = await api.get(f"/environments/{e['api_key']}/experiments/{x['id']}/")
                        fs_results = fs_exposures = None
                        if x.get("status") != "created":  # Flagsmith's own stored numbers, for the reconciliation column (never refreshed by us)
                            try:
                                fs_results = await api.get(f"/environments/{e['api_key']}/experiments/{x['id']}/results/")
                                fs_exposures = await api.get(f"/environments/{e['api_key']}/experiments/{x['id']}/exposures/")
                            except httpx.HTTPStatusError:
                                pass
                        await db.execute("insert into fs_experiment (id, environment_id, feature_id, name, status, started_at, ended_at, rollout, metrics, results, exposures, synced_at) values "
                                         "(:id,:env,:feature,:name,:status,cast(:started as timestamptz),cast(:ended as timestamptz),cast(:rollout as jsonb),cast(:metrics as jsonb),cast(:results as jsonb),cast(:exposures as jsonb),:now) "
                                         "on conflict (id) do update set status=excluded.status, started_at=excluded.started_at, ended_at=excluded.ended_at, "
                                         "rollout=excluded.rollout, metrics=excluded.metrics, name=excluded.name, synced_at=excluded.synced_at, "
                                         "results=coalesce(excluded.results, fs_experiment.results), exposures=coalesce(excluded.exposures, fs_experiment.exposures)",
                                         id=x["id"], env=e["id"], feature=feat_id, name=x.get("name"), status=x.get("status"), started=x.get("started_at"),
                                         ended=x.get("ended_at"), rollout=json.dumps(x.get("experiment_rollout")), metrics=json.dumps(x.get("metrics")),
                                         results=json.dumps(fs_results) if fs_results else None, exposures=json.dumps(fs_exposures) if fs_exposures else None, now=now)
                        counts["experiments"] += 1
                    for m in mets:
                        await db.execute("insert into fs_metric (id, environment_id, name, event, aggregation, direction) values (:id,:env,:name,:event,:agg,:dir) "
                                         "on conflict (id) do update set name=excluded.name, event=excluded.event, aggregation=excluded.aggregation, direction=excluded.direction",
                                         id=m["id"], env=e["id"], name=m["name"], event=(m.get("definition") or {}).get("event"), agg=m.get("aggregation"), dir=m.get("direction"))
                        counts["metrics"] += 1
        await db.execute("insert into steroid_meta (key, value) values ('last_sync', :v) on conflict (key) do update set value=excluded.value", v=now.isoformat())
    finally:
        if own:
            await api.aclose()
    return counts


async def run() -> None:
    while True:
        try:
            log.info("sync %s", await sync_once())
        except Exception:
            log.exception("sync failed")
        await asyncio.sleep(settings().steroid_sync_interval_s)
