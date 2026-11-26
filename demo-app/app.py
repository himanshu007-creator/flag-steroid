"""Demo traffic against the bundled Flagsmith, through the real Python SDK (6.7.0) with events on.
DEMO_MODE=broken reproduces the silent-failure zoo (wrong-case metric, orphan conversions, convert-before-exposure);
DEMO_MODE=fixed sends clean traffic. In both modes identity `ana` flips her `plan` trait every cycle, so the timeline has a trait-caused value change.
Rate-limited: DEMO_RATE evaluations/second (default 2)."""
import json
import logging
import os
import random
import time

from flagsmith import Flagsmith
from flagsmith.analytics import EventProcessorConfig

logging.basicConfig(level=logging.INFO, format="%(asctime)s demo-app %(message)s")
log = logging.getLogger("demo")
MODE = os.environ.get("DEMO_MODE", "broken")
RATE = float(os.environ.get("DEMO_RATE", "2"))
N = int(os.environ.get("DEMO_IDENTITIES", "60"))
API = os.environ.get("FLAGSMITH_API_URL", "http://flagsmith:8000").rstrip("/")
key = os.environ.get("FLAGSMITH_SERVER_KEY") or json.load(open(os.environ.get("STEROID_CREDENTIALS", "/data/credentials.json")))["server_key"]

fs = Flagsmith(environment_key=key, api_url=f"{API}/api/v1/", enable_events=True,
               event_processor_config=EventProcessorConfig(events_api_url=f"{API}/api/", flush_interval_seconds=5))
log.info("mode=%s rate=%s identities=%s api=%s", MODE, RATE, N, API)
cycle = 0
while True:
    cycle += 1
    for i in range(N):
        ident = f"user-{i:03d}"
        traits = {"plan": "pro" if i % 3 == 0 else "free", "country": ["IN", "US", "DE"][i % 3]}  # deterministic, so only the plan flip shows up as evidence
        if i == 0:
            ident, traits["plan"] = "ana", ("pro" if cycle % 2 == 0 else "free")  # the trait flip the timeline explains
        if MODE == "broken" and i % 11 == 0:
            fs.track_event("purchase", identifier=ident, value=9.99)  # converts BEFORE the exposure → dropped by Flagsmith
        flag = fs.get_experiment_flag("checkout_button", ident, traits=traits)
        fs.get_identity_flags(ident, traits=traits)  # dark_mode etc. (segment override for pro users)
        if random.random() < (0.10 if flag.value == "control" else 0.14):
            name = "Purchase" if (MODE == "broken" and i % 5 == 0) else "purchase"
            fs.track_event(name, identifier=ident, value=19.99)
        if MODE == "broken" and i % 7 == 0:
            fs.track_event("purchase", identifier=f"anon-{i}", value=5)  # orphan: never exposed
        time.sleep(1 / RATE)
    log.info("cycle %d done (%s)", cycle, MODE)
