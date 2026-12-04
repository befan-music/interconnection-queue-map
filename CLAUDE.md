# Project handoff: Interconnection Headroom Atlas

MVP for a UC Berkeley *Sustainable Ventures* startup idea: a national map of where new generation or
large load (data centers) can connect to the US transmission grid, given the interconnection queue
ahead. Product thesis: `context.md`. Market analysis (TAM/SAM/SOM, competitors, positioning):
`Market_Analysis.md`. Full build history: `docs/claude-session-transcript.txt`.

## Layout

- `pipeline/`: data pipeline, run in order by `run_all.py`
  1. `fetch_data.py`: downloads all public sources into `data/raw/` (logged in `data/raw/manifest.json`)
  2. `normalize_queues.py`: 7 ISO queue formats + LBNL into one active-project table; also `queue_left.parquet`
     (LBNL end-2025 actives no longer active in the ISO's full-history file: CAISO, MISO, NYISO, PJM, ISO-NE)
     2b. `queue_stats.py`: empirical completion odds (region × stage) and durations from LBNL history
  3. `prepare_eia.py`: EIA-860M/860 fleet by technology, plant grid voltage, NERC region
  4. `build_network.py`: buses from HIFLD line endpoints + OSM names; line parameters; interconnection seam cuts
  5. `match_queue.py`: queue requests to buses (fuzzy POI name, else county proximity); also the
     full LBNL history (`lbnl_located.parquet`, used for each substation's track record)
     5b. `cost_data.py`: LBNL interconnection cost studies (2024 $/kW) placed on buses
  6. `build_model.py`: load, dispatch, DC power flow, PTDF headroom, queue-loaded case; saves the five
     tightest constraints per bus (`bus_constraints.parquet`)
     6b. `risk_model.py`: risk per bus × project size (cost, time, queue-ahead simulation, fit, index)
     6c. `project_model.py`: project risk score for the map's "Score my project" dialog (`score.json`,
     `comps.json`); reuses `success_factors.py` (exploratory analysis of LBNL outcomes)
  7. `export_map.py`: compact JSON for the web map; `changes.json` (queue changes) and `meta.json.applicant`
     (Order 2023 deposit/penalty rules, line-cost routing factor, load σ from `applicant.py`, the single source
     for the page and claims C30/C32)
  8. `claims.py`: recomputes every quantitative claim (C1–C33) with sources and steps into
     `map/data/claims.json`, shown in the map's "Claims & calculations" panel. Rule: any new number
     we cite must be added here, not computed ad hoc in the terminal.
- `map/index.html` + `map/data/*.json`: MapLibre web map in Claude-artifact format (no doc skeleton).
  Run locally with `python -I pipeline/serve_map.py` (wraps it into `_site/` like the Pages workflow).
  UI rule: keep on-page text minimal (data, labels, colour keys); explanations and definitions go behind
  "i" buttons (`<button class="info" data-info="key">`, text in the `INFO` object in `index.html`).
  The page opens on an intro (`#intro`): only the map, blurred, and one box with the three steps and the CTA
  "Review your interconnection project"; CSS `:has(#intro:not([hidden]))` hides the panel until it is clicked.
  With the database connected the intro is a login gate (`renderIntro`, `INTRO.view`): signed out it shows Log in |
  Create account instead of the CTA. Email + password (`signInWithPassword`, `signUp`; min 8 characters): sign-up
  puts name/company in `user_metadata` (saved to the profile by `save_profile` on first sign-in) and, with Supabase's
  "Confirm email" on, shows "confirm, then log in"; an existing address comes back with no identities and is told to
  log in. Forgot password → `resetPasswordForEmail` → back with `type=recovery` (`AUTH_BACK.recovery`) → "reset"
  view → `updateUser`. Back from a confirmation link the atlas opens directly; signed in on load, the CTA shows
  with the email and Log out. On sign-in an empty
  application is not saved: the latest one in the account opens instead. Any end of a session (log out, other tab,
  expiry) clears `atlas.apps.v1` and reloads, so nothing carries into the next account. No database: the old CTA.
  The side panel is a 3-step flow: 1 Project (developer's inputs, `SC` object) → 2 Locations (each click on the map
  adds one to `SITES`, up to 8, numbered pins; one radius `LOC.r` for all, default 10 miles, slider 1–200 plus a
  number field for any size; "Go to" search only moves the map) → 3 Estimate (comparison table when 2+ locations:
  Nearby / Model / Fits / $/kW, ★ recommended = highest model chance × fit, cached per site in `s.cmp`; then for the
  selected location `cur()`: every past request in `comps.json` within the radius, or the nearest one if none, with
  chance to reach operation (3 pseudo-projects at the region's rate), median years and study cost, by technology and
  filing period, the active queue inside the radius and the projects used; then its nearest modelled substation
  ≥ 100 kV and the full model score for it, collapsed and computed on open; PDF export). A click on the map in any
  step adds a location and goes to the estimate. The radius estimate predicts outcomes weakly (C33: AUC ~0.60 vs 0.76
  for the model score), which is why the model score stays underneath. Lenses, layers and filters sit in a collapsed
  "Map options"; risk weights are fixed at the defaults (no UI).
  **Applications**: step 1 + the locations = one application (`APP_ID`, `appFromState`/`stateFromApp`, the same shape
  as the database rows). "My applications" (bar under the title, `#apps` dialog) lists / opens / creates / deletes
  them. Kept in localStorage (`atlas.apps.v1`) and, when `map/data/cloud.json` names a Supabase project, in the
  user's account (email + password sign-in from the intro; `apiConnect` runs while the grid loads, `apiStart` after; `API`,
  `rpc()`; supabase-js loaded from jsDelivr only then). The page uses only
  the RPC functions of `supabase/migrations/20261130000000_applications.sql`: `save_application`, `list_applications`,
  `get_application`, `delete_application`, `get_profile`, `save_profile`, `site_interest` ("reviewed by N", others
  only, k ≥ 3, 12 months), `peers_at` (visible users, give to get), `request_intro`, `my_intros`, `answer_intro`.
  **Intelligence report** (`#intel` dialog, button next to the app bar; `openIntel`, `renderIntel`): every application
  with a location, and per location the other atlas users applying at the same substation / within the application's
  radius (gen vs. large load, new in 30 days) from `intel_report` in `supabase/migrations/20261201000000_intel.sql`
  (counts only, k ≥ 3, split only when both parts ≥ 3; polled every 30 s while open), next to the public queue within the
  radius (`queueNear`, shared with step 3; ERCOT has no filing dates). Without that function in the database it falls
  back to `site_interest` (substation counts); without a database, browser apps and queue only. PDF prints a copy
  (`#intelPrint`, `body.print-intel`), since a modal dialog does not flow over pages.
  Privacy rules are enforced in SQL (RLS + security-definer functions) and tested by `supabase/tests/schema_test.cjs`
  (PGlite). Headless tests can inject `window.ATLAS_TEST_CLOUD` (an object with `auth` and `rpc`) instead of Supabase.
  Demo data: `node supabase/seed/mock_applications.mjs` logs in as a user (email + password asked) and saves 20 mock
  applications of every technology through `save_application`, with what the page gives a map click (nearest
  substation, town label, nearby estimate); fixed ids, so re-running updates them; `--dry-run` lists, `--delete` removes.
- `data/`: git-ignored, re-create with `python -I pipeline/run_all.py --fetch` (~1 h, OSM is slowest)

## Environment notes (Windows)

- Python 3.14 venv: `python -m venv .venv && .venv/Scripts/python -m pip install -r requirements.txt`
- Run scripts with `python -I` (isolated mode); scripts add their own folder to `sys.path`.
- `gridstatus` does not install on Python 3.14 (old lxml pin), so ISO queues are fetched directly.
- `curl` on this machine needs `--ssl-no-revoke`; Python `requests` is fine.
- Overpass: `overpass-api.de` is overloaded or rejects requests; use `overpass.private.coffee` or the mail.ru mirror.
  `fetch_data.py osm_substations --reverse` runs a second worker against the other mirror.
- HIFLD substations are no longer public. Lines come from HIFLD's ArcGIS FeatureServer
  (`services1.arcgis.com/Hp6G80Pky0om7QvQ`); the EIA balancing-authority layer needs a token, so a
  public mirror of HIFLD Control Areas is used.
- The PJM queue export uses the public API key embedded in pjm.com.

## Key modelling decisions (and why)

- **Buses from line endpoints.** Endpoints within 300 m are one bus, also merged within 500 m of the
  same OSM transmission substation. HIFLD `SUB_1`/`SUB_2` carry restricted substation IDs (`UNKNOWN123`, `TAP123`).
- **Interconnection seams are cut.** Snapping fuses the AC lines on both sides of DC ties into one
  network. Buses are labelled Eastern, Western or ERCOT by balancing-authority polygon (coded by the
  majority NERC region of EIA plants inside), and the ~219 lines that cross a seam are removed.
- **Ratings by voltage class**, capped by the St. Clair curve. Where modelled flows exceed them,
  ratings are raised so existing flows use 90% of the usable limit (~7–21% of lines per interconnection).
- **Headroom** = MW addable before a line with |DF| ≥ 20% (ERIS-style) hits 85% of its rating.
  Injections are absorbed by non-nuclear output in the bus's own balancing authority, and capped by
  the substation's N-1 outlet capacity. Counterflow from queued projects is never credited. A 5% DF
  deliverability figure is reported alongside.
  - Earlier attempts failed: 5% DF with an interconnection-wide sink made ~90% of buses read zero
    after the queue, and one TVA 500 kV line bound 7,800 buses.
- **Queue weights** (probability of reaching operation) are empirical by region and stage
  (`queue_stats.py`, claim C17): nationally 22% before an IA, 60% after, 90% in construction
  (assumption). Late study = midpoint (LBNL does not record the stage at which withdrawals left).
- **Risk model** (`risk_model.py`): cost = MISO connection cost + regional median network cost from LBNL
  studies × size/headroom multiplier × voltage multiplier × local index; time = regional median to
  operation × cost-tier multiplier; fit = queue simulation + log-normal model error (σ 0.5); index =
  100 − weighted score (35/30/35). Validation: red substations' studies cost ~1.8× green (C20).
- **Signals:** green ≥ 250 MW after queue, yellow 75–250, red < 75 or queue > 1.5× N-1 branch capacity.
- **Project risk score** (`project_model.py` + `similarity.py`, claims C24–C28): the headline is similarity
  matching. The project is compared with every request filed 2000–2019 (weighted distance on region, tech,
  size, POI voltage, location, filing year, study cost); the K nearest give P(built). Still-active past requests
  count with their stage odds (otherwise recent cohorts look like failures). Weights are tuned by
  leave-cluster-out AUC and cached in `data/processed/similarity_weights.json` (`project_model.py --tune` to
  retune, ~13 min). The page re-implements the distance (`simDists` in `index.html`): keep both in sync.
  Permits (EIA-860M), opposition and offtake (assumptions) adjust the odds afterwards; so does study cost
  in regions without cost studies (CAISO, ERCOT), where matching on it would drag every match out of region.
  K = largest of 25/50/75/100 within 0.01 AUC of the best (steadier scores; currently 75). The logistic model (C24)
  stays as a benchmark. Substation crowding at filing ((earlier active MW at the same bus + own MW) / N-1 capacity,
  C29) is a matching input at weight 0.25, added with the other weights fixed: a full `--tune` in Nov 2026 matched
  the in-sample AUC but scored 0.633 out of time (vs 0.666), so check out-of-time AUC before adopting any retune.
  Scores are recalibrated (logit(P') = a + b·logit(P), fitted on all past requests with still-active ones at their
  stage odds; `knn.cal`, `knn.cal_ia`). Testing only on resolved requests biases recent cohorts low. Left out on purpose: service type (recorded inconsistently by region) and proposed
  COD (LBNL stores the latest date, which leaks the outcome).
  The EIA-860M archive lives in `data/raw/eia860m_archive/` because `prepare_eia.py` takes the
  alphabetically last file in `data/raw/eia860m/`.

## Known limitations

No real ratings, transformer or breaker-bay data, or N-1 contingency analysis (needs CEII base
cases). Big 500 kV hubs read at the 3,000 MW cap. Load follows population (misses data-center
clusters). ~51% of queue requests are placed by county, not POI name. Lines < 100 kV are not in HIFLD.

## Current state (2026-10-22)

- National model built: ~29k modelled buses, ~41k lines, 7,323 active queue requests (1,686 GW).
- Published map (Claude artifact, shared with anyone who has the link): https://claude.ai/artifact/VF2dNzKvJ3potjwQMJE6Uq
- Business conclusion so far: a pure data/map product is a ~$100M/yr US market with funded competitors
  (Nira, LandGate/Wood Mackenzie, Paces, Enverus PRISM). The stronger angle is turning red constraints
  into reconductoring or storage projects, plus queue-risk audits for investors and off-takers.

## Possible next steps

- Dedicated queue view: project-level points, filters (ISO, phase, fuel, COD), years in queue,
  withdrawal churn from LBNL history.
- "Reconductoring" lens ranking heat-limited constraint lines by queued MW behind them.
- Validate headroom against published ISO heatmaps / cluster-study results for 20–30 substations.
- Customer interviews per `Market_Analysis.md` section 6.
