# Lottie animations — flag-steroid

All 14 are generated, installed and wired. Source `.lottie` exports came from the LottieFiles Creator; the unzipped `animations/*.json` is vendored at `flag_steroid/views/static/lottie/<name>.json` and served from the app, so the container stays fully offline.

Shared style: transparent background, amber `#F5B13D` + `#C98A1E` as the hero colour, purple `#6837FC` only for Flagsmith-native things, green `#4CAF50` for live and success, red for breaches, navy `#0E1117` / `#151922` outlines so the intro can be recoloured per theme.

How they load: `ui.js` lazy-loads `lottie_light.min.js` on demand, renders SVG, honours `prefers-reduced-motion`, and removes the icon fallback only once the animation is on screen. Every slot therefore degrades to a static icon with JavaScript off or on a slow link. The static mount is gzipped, so the largest file goes over the wire at about 95 KB.

| File | Plays on | What it shows | Source export |
|---|---|---|---|
| `intro.json` | first load and hard refresh, full-screen splash | wordmark builds, tagline fades in; navy layers recoloured to the active theme | FLAG_STEROID_Animated_Wordmark_Intro_v1 |
| `hero-plugin.json` | landing, "How it plugs in" | Flagsmith emits two webhooks into flag-steroid, which emits a Slack dot | Hero_Plugin_Animation_v1 |
| `live-pulse.json` | Live header, inline 24 px | green dot with an expanding ring, "events flowing" | Pulsing_Green_Dot_Rings_v1 |
| `waiting-radar.json` | Guardrail step 3, before any alert | radar sweep with a blip each turn | Radar_Sweep_With_Flag_Mascot_v1 |
| `empty-rule.json` | What-if, before a rule is built | three rule rows click into place, counter ticks up | Animated_Pills_Rule_Toggle_v1 |
| `all-clear.json` | Debt, when nothing is removable | flag with a green check bloom | Amber_Flag_Check_Sparkle_Burst_v1 |
| `kill-switch.json` | Guardrail flow strip, "flag switched off" | toggle snaps from on to off | Kill_Switch_Toggle_Animation_v1 |
| `flag-flip.json` | Identities, before any flip is recorded | flag waves and changes colour | Wavy_Flag_Mascot_Animation_v1 |
| `experiment-check.json` | Experiments, when none are synced | eight check dots fill, one turns red | Animated_Squares_With_Checkmark_v1 |
| `drift-split.json` | Drift, with only one environment | two environment cards slide out of alignment | Drift_Split_Card_Animation_v1 |
| `debt-sweep.json` | Debt page header | broom sweeps faded flags off a shelf | Broom_Sweeps_Stale_Flags_v1 |
| `doctor-scan.json` | Doctor banner | scan ring passes over stacked check rows | Doctor_scan_with_pills_v1 |
| `lost-flag.json` | 404 page | flag bobbing with a question mark | Lost_Flag_with_Question_Mark_v1 |
| `loading-dots.json` | What-if estimate indicator | three amber dots breathing | Amber_Dots_Loading_Skeleton_v1 |

Sizes on disk: `hero-plugin` 653 KB, `experiment-check` 163 KB, `kill-switch` 159 KB, `intro` 94 KB, the rest under 70 KB. Only the slot in view is fetched.

Note on timing: `all-clear` ends on a near-empty frame, so it suits an empty state that loops rather than a small always-on badge. The Doctor header uses `doctor-scan`, which loops continuously.
