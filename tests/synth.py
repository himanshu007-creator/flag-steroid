"""The spike's seed-42 synthetic experiment (spike/gen_events.py) as rows for a mimic events table.
Flagsmith's own results on this set were control n=150 sum=11, variant_a n=155 sum=19, excluded 5 (spike/schema/results-300.json)."""
import random
from datetime import UTC, datetime, timedelta


def rows(env_key="envkey", n=300, feature="checkout_button", exp_id=1, max_age=3000, now: datetime | None = None):  # 3000 s reproduces the spike run Flagsmith scored 11/19
    random.seed(42)
    now = now or datetime.now(UTC)
    out = []

    def ev(event, ident, ts, value, feature_name=None, meta=None):
        out.append({"environment_key": env_key, "event": event, "feature_name": feature_name, "timestamp": ts, "collected_at": now,
                    "identifier": ident, "value": value, "traits": None, "metadata": meta})

    def expo(ident, variant, t):
        ev("$flag_exposure", ident, t, variant, feature, f'{{"experiment_id": {exp_id}}}')

    def conv(ident, t, name="purchase", value="19.99"):
        ev(name, ident, t, value)

    stats = {"exposures": 0, "conv_ok": 0, "conv_wrongcase": 0, "cross": 0, "pre_exposure": 0, "orphan": 0}
    for i in range(n):
        ident = f"gen-{i:04d}"
        variant = "control" if i % 2 == 0 else "variant_a"
        t = now - timedelta(seconds=random.randint(60, max_age))
        expo(ident, variant, t)
        expo(ident, variant, t + timedelta(seconds=5))
        stats["exposures"] += 2
        rate = 0.10 if variant == "control" else 0.14
        if random.random() < rate:
            if i % 10 == 0:
                conv(ident, t + timedelta(seconds=60), name="Purchase")
                stats["conv_wrongcase"] += 1
            else:
                conv(ident, t + timedelta(seconds=60))
                stats["conv_ok"] += 1
    for i in range(5):
        ident, t = f"cross-{i}", now - timedelta(seconds=min(3600, max_age // 2))
        expo(ident, "control", t)
        expo(ident, "variant_a", t + timedelta(seconds=1))
        conv(ident, t + timedelta(seconds=60))
        stats["cross"] += 1
    for i in range(5):
        ident, t = f"pre-{i}", now - timedelta(seconds=min(3600, max_age // 2))
        conv(ident, t - timedelta(seconds=60))
        expo(ident, "variant_a", t)
        stats["pre_exposure"] += 1
    for i in range(5):
        conv(f"orphan-{i}", now - timedelta(minutes=i))
        stats["orphan"] += 1
    return out, stats


MIMIC_DDL = """
create table if not exists experimentation_sdkexperimentationevent (
  id bigserial primary key, environment_key text, event text, feature_name text, timestamp timestamptz, collected_at timestamptz,
  identifier text, value text, traits text, metadata text, sdk_language text, sdk_version text)
"""
INSERT = ("insert into experimentation_sdkexperimentationevent (environment_key, event, feature_name, timestamp, collected_at, identifier, value, traits, metadata) "
          "values (:environment_key, :event, :feature_name, :timestamp, :collected_at, :identifier, :value, :traits, :metadata)")
