"""Recompute every quantitative claim in README.md, Market_Analysis.md and the atlas from the
pipeline's own files, and record how each was derived.

Output: map/data/claims.json, shown in the web map's "Claims & calculations" panel
        (each claim has an ID such as C3; link to it as <atlas URL>#C3).
Run after build_model.py:  python -I pipeline/claims.py
"""
import json
import math
import re
import sys
from datetime import date
from pathlib import Path

import geopandas as gpd
import pandas as pd
import pyogrio

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import INTERIM, MANIFEST, MAP_DATA, PROCESSED, RAW, ROOT, log  # noqa: E402
from normalize_queues import LBNL_SHEET, read_lbnl_raw  # noqa: E402

CODE = "https://github.com/befan-music/interconnection-queue-map/blob/main/pipeline/"
MANI = json.loads(MANIFEST.read_text())
CLAIMS = []


# ---- formatting helpers -------------------------------------------------------------------------
def n(x):
    return f"{int(round(x)):,}"


def gw(mw, nd=1):
    return f"{mw / 1e3:,.{nd}f}"


def pct(a, b, nd=1):
    return f"{100 * a / b:.{nd}f}%" if b else "–"


def src(rel, detail):
    m = MANI.get(rel, {})
    return {"name": m.get("source", rel), "file": rel, "detail": detail, "url": m.get("url"),
            "retrieved": m.get("retrieved_utc", "")[:10]}


def claim(cid, title, value, statement, kind, sources, method, table=None, caveats=None, used_in=(), code=""):
    CLAIMS.append({"id": cid, "title": title, "value": value, "statement": statement, "kind": kind,
                   "sources": sources, "method": method, "table": table, "caveats": caveats,
                   "used_in": list(used_in), "code": CODE + code})


LBNL_REL = "data/raw/queues/lbnl_queued_up_thru2025.xlsx"
LBNL_SRC = lambda cols: src(LBNL_REL, f"sheet '{LBNL_SHEET}', columns {cols}")  # noqa: E731
QUEUE_FILES = ["caiso_public_queue.xlsx", "miso_queue.json", "spp_active_queue.csv", "nyiso_queue.xlsx",
               "pjm_queue.xlsx", "ercot_gis_report.xlsx", "isone_queue.html", "lbnl_queued_up_thru2025.xlsx"]


# ---- queue claims -------------------------------------------------------------------------------
def c1_active_queue():
    q = pd.read_parquet(INTERIM / "queue_projects.parquet")
    by = q.groupby(["iso", "source"]).agg(req=("uid", "size"), mw=("mw", "sum")).reset_index()
    by = by.sort_values("mw", ascending=False)
    rows = [[r.iso, r.source, n(r.req), gw(r.mw)] for r in by.itertuples()]
    rows.append(["Total", "", n(len(q)), gw(q.mw.sum())])
    claim("C1", "Active interconnection queue, October 2026", f"{n(len(q))} requests · {gw(q.mw.sum(), 0)} GW",
          f"The seven ISO/RTO queues (retrieved October 2026) plus LBNL data for non-ISO utilities contain "
          f"{n(len(q))} active requests totalling {gw(q.mw.sum(), 0)} GW.",
          "Calculation",
          [src(f"data/raw/queues/{f}", "active requests") for f in QUEUE_FILES],
          ["Read each ISO's live queue and keep active requests. Per-ISO rules are in normalize_queues.py: "
           "SPP drops 'IA FULLY EXECUTED/COMMERCIAL OPERATION'; ERCOT drops projects already approved for "
           "synchronisation (they are in EIA's operating fleet); PJM keeps Active, Confirmed, Engineering and "
           "Procurement, Suspended, Under Construction and Partially in Service.",
           "MW per request = the ISO's injection or net-to-grid figure (CAISO 'Net MWs to Grid', PJM 'MFO', "
           "NYISO 'SP (MW)', ERCOT 'Capacity (MW)', MISO/SPP/ISO-NE the largest MW field).",
           "Add LBNL active requests for regions 'West' and 'Southeast' (utilities outside ISOs, end-2025).",
           "For CAISO, MISO, NYISO, PJM and ISO-NE, whose live files also list withdrawn or completed requests, add "
           "LBNL active requests whose ID never appears in the live file (e.g. CAISO Cluster 15).",
           "Drop requests with missing or non-positive MW, then duplicate ISO:ID pairs.",
           f"Count rows and sum MW: {n(len(q))} requests, {q.mw.sum():,.1f} MW."],
          {"columns": ["Region", "Source", "Requests", "GW"], "rows": rows},
          "Mixed vintages: ISO data is from October 2026, non-ISO utilities are LBNL end-2025. Hybrids are counted "
          "once at their injection limit, so the total is not comparable with LBNL's separate generation + storage "
          "figures (1,312 GW + 749 GW).",
          ["Market_Analysis.md §1, §6", "CLAUDE.md"], "normalize_queues.py")


def c2_lbnl_status(lb):
    t = lb.groupby("q_status").agg(req=("q_id", "size"), mw=("mw_1", "sum")).sort_values("req", ascending=False)
    rows = [[s, n(r.req), pct(r.req, len(lb)), gw(r.mw, 0)] for s, r in t.iterrows()]
    rows.append(["Total", n(len(lb)), "100%", gw(t.mw.sum(), 0)])
    act, wd = t.loc["active", "req"], t.loc["withdrawn", "req"]
    claim("C2", "LBNL dataset: requests by status", f"{n(act)} active · {n(wd)} withdrawn",
          f"The LBNL Queued Up data file (through end-2025) lists {n(len(lb))} requests: {n(act)} active and "
          f"{n(wd)} withdrawn.",
          "Calculation",
          [LBNL_SRC("q_id, q_status, mw_1")],
          ["Load every row of the project-level sheet (all years, all statuses).",
           "Group by q_status; count rows and sum mw_1 (capacity of the main resource type)."],
          {"columns": ["Status", "Requests", "Share", "GW (mw_1)"], "rows": rows},
          "LBNL's report cites about 8,200 active projects and 1,312 GW generation + 749 GW storage. Those are its "
          "own cleaned figures and are quoted, not recomputed here. The data file marks more rows as active.",
          ["Market_Analysis.md §1, §5"], "claims.py")


def c3_outcomes(lb):
    yrs = pd.to_numeric(lb.q_year, errors="coerce")
    c = lb[yrs.between(2000, 2019)]
    cy = pd.to_numeric(c.q_year)
    bins = pd.cut(cy, [1999, 2004, 2009, 2014, 2019], labels=["2000–04", "2005–09", "2010–14", "2015–19"])
    rows = []
    for label, g in list(c.groupby(bins, observed=True)) + [("2000–19 total", c)]:
        s = g.q_status.value_counts()
        rows.append([str(label), n(len(g))] + [pct(s.get(k, 0), len(g)) for k in
                                                  ("operational", "withdrawn", "active", "suspended")])
    op = (c.q_status == "operational").sum()
    wd = (c.q_status == "withdrawn").sum()
    mw_op = c.loc[c.q_status == "operational", "mw_1"].sum() / c.mw_1.sum()
    claim("C3", "Most requests never get built", f"{pct(op, len(c), 0)} built · {pct(wd, len(c), 0)} withdrew",
          f"Of {n(len(c))} requests that entered a queue in 2000–2019, {n(op)} ({pct(op, len(c))}) reached "
          f"commercial operation and {n(wd)} ({pct(wd, len(c))}) withdrew. By capacity, {100 * mw_op:.1f}% of the "
          f"requested MW was built.",
          "Calculation",
          [LBNL_SRC("q_year, q_status, mw_1")],
          ["Load the project-level sheet.",
           f"Keep rows whose q_year (year the request entered the queue) is 2000–2019 inclusive: {n(len(c))} rows "
           f"({n(yrs.isna().sum())} rows without q_year excluded).",
           f"Operational share = rows with q_status 'operational' ÷ all kept rows = {n(op)} ÷ {n(len(c))}.",
           f"Withdrawn share = rows with q_status 'withdrawn' ÷ all kept rows = {n(wd)} ÷ {n(len(c))}.",
           "Repeat by 5-year cohort (table)."],
          {"columns": ["Queue-entry years", "Requests", "Operational", "Withdrawn", "Still active", "Suspended"],
           "rows": rows},
          "Counts requests, not MW. The 2015–19 cohort still has active requests that may yet be built or withdraw, "
          "so its final completion rate is not settled. 2020+ cohorts are excluded for that reason.",
          ["Market_Analysis.md §1, §5", "Atlas: queue weights"], "claims.py")


def c4_requests_per_year(lb):
    yrs = pd.to_numeric(lb.q_year, errors="coerce")
    t = lb.assign(y=yrs)[yrs.between(2015, 2025)].groupby("y").agg(req=("q_id", "size"), mw=("mw_1", "sum"))
    rows = [[str(int(y)), n(r.req), gw(r.mw, 0)] for y, r in t.iterrows()]
    recent = t.loc[2019:2025, "req"]
    claim("C4", "New interconnection requests per year", f"{n(recent.min())}–{n(recent.max())} per year (2019–25)",
          f"Between {n(recent.min())} and {n(recent.max())} new requests entered US queues each year in 2019–2025.",
          "Calculation",
          [LBNL_SRC("q_year, q_id, mw_1")],
          ["Load the project-level sheet (all statuses: requests that later withdrew still count as filed).",
           "Group by q_year; count rows and sum mw_1."],
          {"columns": ["Year", "New requests", "GW requested"], "rows": rows},
          "2025 may be slightly undercounted if some requests were added to queues after LBNL's data cut-off.",
          ["Market_Analysis.md §2 (demand signal, cross-check)"], "claims.py")


def c5_transmission_providers(lb):
    act = lb[lb.q_status == "active"]
    t = lb.groupby("region").entity.nunique().rename("all").to_frame().join(
        act.groupby("region").entity.nunique().rename("active")).fillna(0)
    rows = [[r, n(v["all"]), n(v["active"])] for r, v in t.sort_values("all", ascending=False).iterrows()]
    rows.append(["Total (distinct)", n(lb.entity.nunique()), n(act.entity.nunique())])
    claim("C5", "Transmission providers in the queue data", f"{lb.entity.nunique()} entities",
          f"The LBNL data covers {lb.entity.nunique()} distinct transmission-provider entities "
          f"({act.entity.nunique()} with active requests).",
          "Calculation",
          [LBNL_SRC("entity, region, q_status")],
          ["Count distinct values of 'entity' (transmission provider: ISO or utility), overall and among "
           "active requests."],
          {"columns": ["Region", "Entities (all)", "Entities (active)"], "rows": rows},
          "Each ISO counts as one entity even though it covers many transmission owners.",
          ["Market_Analysis.md §2 (utility segment, TAM)"], "claims.py")


def norm_dev(s):
    s = re.sub(r"\b(llc|inc|lp|corp|corporation|company|co|ltd|l\.l\.c\.)\b", "", str(s).lower())
    return s.replace(",", "").replace(".", "").strip()


def c6_developers(lb):
    act = lb[lb.q_status == "active"]
    d = act.developer.dropna()
    d = d[~d.str.lower().isin(["nan", "unknown", "n/a", "not available", ""])]
    names = d.map(norm_dev)
    vc = names.value_counts()
    named = act.developer.notna() & ~act.developer.fillna("").str.lower().isin(["nan", "unknown", "n/a", "not available", ""])
    reg = act.assign(named=named).groupby("region").agg(req=("q_id", "size"), named=("named", "sum"))
    rows = [[r, n(v.req), n(v.named), pct(v.named, v.req, 0)] for r, v in reg.sort_values("req", ascending=False).iterrows()]
    rows.append(["Total", n(len(act)), n(len(d)), pct(len(d), len(act), 0)])
    claim("C6", "Developers named in the active queue", f"{n(names.nunique())} names on {pct(len(d), len(act), 0)} of requests",
          f"Only {pct(len(d), len(act), 0)} of {n(len(act))} active requests name a developer, and those show "
          f"{n(names.nunique())} distinct developer names ({(vc >= 2).sum()} with 2+ requests, {(vc >= 5).sum()} with 5+).",
          "Calculation",
          [LBNL_SRC("developer, q_status, region")],
          ["Keep active requests.",
           "Drop empty developer fields ('nan', 'unknown', 'n/a', 'not available').",
           "Normalise names: lower-case; remove LLC, Inc, LP, Corp, Corporation, Company, Co, Ltd; remove commas and full stops.",
           "Count distinct normalised names and requests per name."],
          {"columns": ["Region", "Active requests", "With developer", "Share named"], "rows": rows},
          "Many names are project-specific companies (one LLC per project), so parent developers are fewer than "
          "the distinct names. Several ISOs publish no developer names at all, so the national count is uncertain.",
          ["Market_Analysis.md §2 (developer count)"], "claims.py")


def c7_in_study():
    q = pd.read_parquet(INTERIM / "queue_projects.parquet")
    t = q.groupby("phase").agg(req=("uid", "size"), mw=("mw", "sum")).reindex(
        ["Early study", "Late study", "IA executed", "Construction"])
    rows = [[p, n(r.req), gw(r.mw, 0), pct(r.req, len(q))] for p, r in t.iterrows()]
    s = t.loc[["Early study", "Late study"]]
    claim("C7", "Requests still in study", f"{n(s.req.sum())} requests · {gw(s.mw.sum(), 0)} GW",
          f"{n(s.req.sum())} of the {n(len(q))} active requests ({gw(s.mw.sum(), 0)} GW) have not yet signed an "
          f"interconnection agreement.",
          "Calculation",
          [src("data/raw/queues/" + f, "status / study phase") for f in QUEUE_FILES],
          ["Start from the active-queue table of C1.",
           "Each ISO's status is mapped to four phases in normalize_queues.py (e.g. MISO DPP Phase 2/3 → late study; "
           "PJM 'Engineering and Procurement' → IA executed; NYISO status codes 10–11 → IA executed).",
           "Group by phase; count requests and sum MW."],
          {"columns": ["Phase", "Requests", "GW", "Share of requests"], "rows": rows},
          "ISO-NE publishes no study phase, so its requests are counted as early study.",
          ["Atlas: queue weights"], "normalize_queues.py")


def c8_matching():
    q = pd.read_parquet(PROCESSED / "queue.parquet")
    t = q.groupby("match_method").agg(req=("uid", "size"), mw=("mw", "sum")).sort_values("req", ascending=False)
    rows = [[m, n(r.req), pct(r.req, len(q)), gw(r.mw, 0)] for m, r in t.iterrows()]
    cp = t.loc["county proximity", "req"]
    claim("C8", "How queue requests were placed on the map", f"{pct(cp, len(q), 0)} by county only",
          f"{pct(len(q) - cp - t.loc['unlocated', 'req'], len(q), 0)} of requests are placed by matching their "
          f"point-of-interconnection name to a substation; {pct(cp, len(q), 0)} by county proximity only.",
          "Model output",
          [src("data/raw/queues/lbnl_queued_up_thru2025.xlsx", "county FIPS"), {"name": "OpenStreetMap substations + HIFLD line endpoint labels", "file": "data/raw/osm, data/raw/hifld", "detail": "substation names", "url": None, "retrieved": ""}],
          ["Geocode each request's county (Census boundaries; LBNL FIPS where available).",
           "Clean the POI text (remove kV, 'substation', bus numbers, …) and fuzzy-match it (score ≥ 87) to named "
           "substations within 150 km of the county, favouring matching voltage and proximity. 'Line endpoint' "
           "means the POI named a line (A–B) and one end matched.",
           "Otherwise place it at the nearest substation of plausible voltage to the county centre.",
           "Requests with neither county nor matchable name stay unlocated."],
          {"columns": ["Method", "Requests", "Share", "GW"], "rows": rows},
          "County-proximity placements are right in aggregate but can be wrong for an individual project.",
          ["Market_Analysis.md §6", "README.md", "Atlas"], "match_queue.py")


# ---- model claims -------------------------------------------------------------------------------
def c9_model_size():
    s = json.loads((PROCESSED / "model_summary.json").read_text())
    ics = s["interconnections"]
    rows = [[k, n(v["buses"]), n(v["lines"]), f"{v['gen_gw']:.0f}", f"{v['peak_load_gw']:.0f}",
             f"{100 * v['share_lines_calibrated']:.1f}%"] for k, v in ics.items()]
    tb, tl = sum(v["buses"] for v in ics.values()), sum(v["lines"] for v in ics.values())
    rows.append(["Total", n(tb), n(tl), "", "", ""])
    runtime = None
    log_path = ROOT / "data" / "rebuild.log"
    if log_path.exists():
        ts = re.findall(r"\[(\d{2}):(\d{2}):(\d{2})\]", log_path.read_text(errors="ignore"))
        if len(ts) >= 2:
            sec = lambda t: int(t[0]) * 3600 + int(t[1]) * 60 + int(t[2])  # noqa: E731
            runtime = (sec(ts[-1]) - sec(ts[0])) / 60
    claim("C9", "Size of the network model", f"{n(tb)} buses · {n(tl)} lines",
          f"The power-flow model solves {n(tb)} buses and {n(tl)} lines in three interconnections for two "
          f"scenarios" + (f"; building network, queue matching, model and map export took {runtime:.0f} minutes on a "
                          f"laptop (data/rebuild.log)." if runtime else "."),
          "Model output",
          [{"name": "Model summary", "file": "data/processed/model_summary.json", "detail": "interconnections",
            "url": None, "retrieved": ""}],
          ["Count buses and lines inside the three main connected networks (islands excluded).",
           "Runtime = first to last timestamp in data/rebuild.log (steps 4–7 of the pipeline; downloads excluded)."],
          {"columns": ["Interconnection", "Buses", "Lines", "Gen GW", "Peak load GW", "Lines re-rated"], "rows": rows},
          "Runtime depends on the machine; downloads (≈1 hour, mostly OpenStreetMap) are not included.",
          ["Market_Analysis.md §1 (compute sidenote)", "CLAUDE.md"], "build_model.py")


def c10_signals(b):
    m = b[b.modeled & (b.kv_max >= 115) & b.node_type.eq("substation")]
    vc = m.gen_signal.value_counts()
    rows = [[s, n(vc.get(s, 0)), pct(vc.get(s, 0), len(m))] for s in ("green", "yellow", "red")]
    claim("C10", "Substations with room for new generation", " · ".join(f"{pct(vc.get(s, 0), len(m), 0)} {s}" for s in ("green", "yellow", "red")),
          f"Of {n(len(m))} named, modelled substations at 115 kV or above, "
          + ", ".join(f"{pct(vc.get(s, 0), len(m), 0)} are {s}" for s in ("green", "yellow", "red")) + ".",
          "Model output",
          [{"name": "Model buses", "file": "data/processed/buses.parquet", "detail": "gen_signal, kv_max, node_type, modeled", "url": None, "retrieved": ""}],
          ["Keep buses in the three modelled networks, with a name, at ≥ 115 kV.",
           "Signal: green ≥ 250 MW of generation headroom after the queue; yellow 75–250 MW; red < 75 MW or queued MW "
           "> 1.5 × the substation's N-1 branch capacity.",
           "Count by signal."],
          {"columns": ["Signal", "Substations", "Share"], "rows": rows},
          "Screening model: estimated ratings, no N-1 contingency analysis (see README limitations).",
          ["Earlier summaries", "Atlas legend"], "build_model.py")


def c11_red_by_iso(b, q):
    m = b[b.modeled & (b.kv_max >= 115) & b.node_type.eq("substation")]
    iso = q[q.node >= 0].groupby("node").iso.agg(lambda s: s.mode().iat[0])
    m = m.assign(iso=m.node.map(iso)).dropna(subset=["iso"])
    t = m.groupby("iso").agg(subs=("node", "size"), red=("gen_signal", lambda s: (s == "red").mean()),
                             hq=("headroom_gen_after_queue_mw", "median")).sort_values("red", ascending=False)
    rows = [[i, n(r.subs), f"{100 * r.red:.0f}%", n(r.hq)] for i, r in t.iterrows()]
    claim("C11", "Congestion where projects are queued, by region",
          ", ".join(f"{i} {100 * r.red:.0f}%" for i, r in t.head(3).iterrows()) + " red",
          "Among named substations at ≥ 115 kV that host queued requests, the share rated red differs sharply by region.",
          "Model output",
          [{"name": "Model buses + located queue", "file": "data/processed/buses.parquet, data/processed/queue.parquet",
            "detail": "gen_signal, headroom_gen_after_queue_mw, iso", "url": None, "retrieved": ""}],
          ["Keep named, modelled substations at ≥ 115 kV with at least one queued request.",
           "Assign each substation the region (ISO, or LBNL 'West'/'Southeast') that most of its queued requests come from.",
           "Per region: share of substations with a red signal, and median generation headroom after the queue."],
          {"columns": ["Region", "Substations with queue", "Red", "Median MW left after queue"], "rows": rows},
          "Screening model; a region's red share also reflects how large its queue is.",
          ["Earlier summaries"], "claims.py")


def c12_constraints(lines):
    t = lines[lines.queue_mw_behind >= 500]
    th = t[(t.limit_basis == "thermal") & (t.length_km <= 80)]
    top = lines.nlargest(10, "queue_mw_behind")
    nm = lambda s: "–" if (not isinstance(s, str) or re.match(r"^(UNKNOWN|TAP|NOT AVAIL)", s)) else s.title()  # noqa: E731
    rows = [[f"{nm(r.sub_1)} – {nm(r.sub_2)}", f"{r.kv:.0f}", (r.owner or "").title(), f"{r.length_km:.0f}",
             f"{r.loading_q_pct:.0f}%", n(r.binding_buses), gw(r.queue_mw_behind)] for r in top.itertuples()]
    claim("C12", "Lines holding back the queue (reconductoring candidates)",
          f"{len(th)} heat-limited lines < 80 km · {gw(th.queue_mw_behind.sum(), 0)} GW behind",
          f"{len(t)} line segments ({n(t.length_km.sum())} km) set the limit for substations holding "
          f"{gw(t.queue_mw_behind.sum(), 0)} GW of queued requests. Of these, {len(th)} are limited by heat rather "
          f"than stability and shorter than 80 km ({n(th.length_km.sum())} km, {gw(th.queue_mw_behind.sum(), 0)} GW "
          f"behind), the lines where new conductors add capacity.",
          "Model output",
          [{"name": "Model lines", "file": "data/processed/lines.parquet",
            "detail": "queue_mw_behind, limit_basis, length_km, binding_buses", "url": None, "retrieved": ""}],
          ["For every substation, the model records which line sets its generation headroom after the queue "
           "(the binding constraint).",
           "'Queued MW behind' a line = total queued MW at the substations whose limit is that line. Each "
           "substation is counted once, so totals do not double count.",
           "Keep lines with ≥ 500 MW behind them; then those whose screening limit is thermal (not the St. Clair "
           "stability limit) and that are ≤ 80 km long."],
          {"columns": ["Line (ends)", "kV", "Owner", "km", "Loading with queue", "Substations limited", "GW behind"],
           "rows": rows},
          "Screening model. Many queued MW sit at substations placed by county proximity (C8), and line names "
          "come from HIFLD endpoint labels.",
          ["Market_Analysis.md §2 (upside), §6", "Reconductoring discussion"], "build_model.py")


def c13_storage(b):
    s = b[b.storage_opportunity]
    claim("C13", "Storage and reconductoring candidate substations", f"{n(len(s))} substations",
          f"{n(len(s))} modelled buses have under 100 MW of generation headroom after the queue but at least 150 MW "
          f"of solar and wind behind them.",
          "Model output",
          [{"name": "Model buses", "file": "data/processed/buses.parquet",
            "detail": "storage_opportunity, gen_solar_mw, gen_wind_mw, queue_mw", "url": None, "retrieved": ""}],
          ["Renewables behind a bus = existing solar + wind at the bus (EIA-860M) + 30% of its queued MW.",
           "Candidate if modelled, headroom after queue < 100 MW and renewables behind ≥ 150 MW."],
          {"columns": ["Interconnection", "Candidates"],
           "rows": [[k, n(v)] for k, v in s.interconnection.value_counts().items()]},
          "The 30% share of queued MW and both thresholds are screening assumptions.",
          ["Earlier summaries", "Atlas: Storage lens"], "build_model.py")


def c14_market_sizing():
    dev_n, dev_mix = 1200, [(0.70, 15e3), (0.25, 50e3), (0.05, 150e3)]
    dc_n, dc_acv, inv_n, inv_acv, ut_n, ut_acv = 300, 100e3, 400, 40e3, 57, 250e3
    dev_acv = sum(s * v for s, v in dev_mix)
    tam_parts = [("Developers", dev_n, dev_acv), ("Data-center developers", dc_n, dc_acv),
                 ("Investors & off-takers", inv_n, inv_acv), ("Utilities & transmission providers", ut_n, ut_acv)]
    tam = sum(c * a for _, c, a in tam_parts)
    sam_dev = dev_n * (0.70 * 15e3 + 0.25 * 50e3)
    sam = sam_dev + 0.70 * dc_n * dc_acv + inv_n * inv_acv
    som_parts = [("Developer accounts", 80, 23e3), ("Data-center accounts", 15, 100e3), ("Investor accounts", 25, 40e3)]
    som = sum(c * a for _, c, a in som_parts)
    m = lambda x: f"${x / 1e6:,.1f}M"  # noqa: E731
    rows = [[f"TAM · {k}", n(c), f"${a / 1e3:,.1f}k", m(c * a)] for k, c, a in tam_parts]
    rows += [["TAM total", "", "", m(tam)],
             ["SAM · developers (excl. largest 5%)", n(dev_n), "70% × $15k + 25% × $50k", m(sam_dev)],
             ["SAM · data centers (70% early-stage siting)", n(dc_n * 0.7), "$100k", m(0.7 * dc_n * dc_acv)],
             ["SAM · investors & off-takers", n(inv_n), "$40k", m(inv_n * inv_acv)],
             ["SAM total", "", "", m(sam)]]
    rows += [[f"SOM · {k}", n(c), f"${a / 1e3:,.0f}k", m(c * a)] for k, c, a in som_parts]
    rows += [["SOM total (year 5)", "", f"{100 * som / sam:.1f}% of SAM", m(som)]]
    lo, hi = 2300 * 5 * 1000, 3400 * 5 * 1000
    rows += [["Cross-check: site reports", "2,300–3,400 req/yr × 5 sites", "$1,000/report", f"{m(lo)}–{m(hi)}"],
             ["Reconductoring upside (illustrative)", "5 GW unlocked", "$10/kW", m(5e6 * 10)]]
    claim("C14", "Market sizing arithmetic (TAM / SAM / SOM)", f"TAM {m(tam)} · SAM {m(sam)} · SOM {m(som)}",
          f"With the stated assumptions, the US market is about {m(tam)} a year (TAM), {m(sam)} serviceable (SAM), "
          f"and {m(som)} of recurring revenue plausibly won by year 5 (SOM).",
          "Assumption-based arithmetic",
          [{"name": "Counts from C4, C5, C6; prices are hypotheses", "file": "Market_Analysis.md §2", "detail": "",
            "url": None, "retrieved": ""}],
          ["Developers: 1,200 organisations (C6 shows 1,871 names, many project LLCs) × weighted price "
           f"(70% × $15k + 25% × $50k + 5% × $150k = ${dev_acv / 1e3:.1f}k).",
           "Data centers 300 × $100k; investors & off-takers 400 × $40k; utilities 57 (C5) × $250k.",
           "SAM drops the largest developers, 30% of data-center demand and all utilities.",
           "SOM = named account targets for year 5.",
           "Cross-check: new requests per year (C4) × 5 sites screened × $1,000 per report."],
          {"columns": ["Line item", "Count", "Price / basis", "Annual value"], "rows": rows},
          "Only the organisation counts for utilities (C5) and the developer signal (C4, C6) come from data. All "
          "prices, the data-center and investor counts, and the SAM/SOM shares are assumptions to test in interviews.",
          ["Market_Analysis.md §2"], "claims.py")


def c15_spot_checks(b):
    names = ["Vincent", "Windhub", "Gates", "Mead", "Palo Verde", "Lamar", "Comanche", "Sooner", "Hoskins", "Big Hill"]
    m = b[b.modeled & b.node_type.eq("substation")]
    rows = []
    for nm in names:
        hit = m[m.name.str.upper() == nm.upper()].sort_values("kv_max", ascending=False).head(1)
        for r in hit.itertuples():
            rows.append([r.name, r.state, r.kv_levels, n(r.headroom_gen_mw), n(r.headroom_gen_after_queue_mw),
                         n(r.queue_mw), "–" if pd.isna(r.queue_to_capacity) else f"{r.queue_to_capacity:.2f}×",
                         r.gen_signal])
    claim("C15", "Spot checks at well-known substations", f"{len(rows)} hubs",
          "Model values at substations named in our discussion, for comparison with what is known about them.",
          "Model output",
          [{"name": "Model buses", "file": "data/processed/buses.parquet", "detail": "", "url": None, "retrieved": ""}],
          ["Look up each name among modelled substations; where a name repeats, take the highest-voltage one."],
          {"columns": ["Substation", "State", "kV", "MW today", "MW after queue", "Queued MW", "Queue ÷ capacity", "Signal"],
           "rows": rows},
          "Values at or near 3,000 MW are the display cap: big 500 kV hubs read too high because transformer "
          "limits and contingencies are not modelled.",
          ["Earlier summaries", "README limitations"], "build_model.py")


def c16_data_volume():
    lines_raw = pyogrio.read_info(RAW / "hifld" / "transmission_lines.geojson")["features"]
    osm = sum(len(json.load(open(f, encoding="utf-8"))["elements"]) for f in (RAW / "osm").glob("substations_US-*.json"))
    g = pd.read_parquet(INTERIM / "generators.parquet")
    pl = gpd.read_parquet(INTERIM / "plants.parquet")
    rows = [["HIFLD transmission line segments", n(lines_raw), "all US incl. AK/HI; 51,861 AC segments in CONUS used"],
            ["OpenStreetMap substations", n(osm), "49 state queries (contiguous US + DC)"],
            ["EIA-860M operating generators (CONUS)", n(len(g)), f"{gw(g.mw.sum(), 0)} GW net summer capacity"],
            ["Power plants (aggregated)", n(len(pl)), "with coordinates in CONUS"]]
    claim("C16", "Size of the input datasets", f"{n(lines_raw)} line segments · {n(len(g))} generators",
          "Record counts of the main physical-grid inputs.",
          "Calculation",
          [src("data/raw/hifld/transmission_lines.geojson", "feature count"),
           src("data/raw/eia860m/august_generator2026.xlsx", "sheet 'Operating', status OP or SB")],
          ["Count features / rows in each downloaded file (generators: operating or standby units in the "
           "contiguous US; capacity = net summer MW)."],
          {"columns": ["Dataset", "Records", "Note"], "rows": rows},
          None, ["README.md", "Atlas: Method & sources"], "claims.py")


# ---- risk-assessment claims ---------------------------------------------------------------------
def c17_completion_odds():
    st = json.loads((PROCESSED / "queue_stats.json").read_text())
    rows = [[r, n(d["n_resolved"]), n(d["n_ia"]), pct(d["built_after_ia"], d["n_ia"], 0),
             f"{100 * d['Early study']:.0f}%", f"{100 * d['Late study']:.0f}%", f"{100 * d['IA executed']:.0f}%"]
            for r, d in st["completion"].items()]
    nat = st["completion"]["national"]
    claim("C17", "Odds that a queued request gets built, by region and stage",
          f"{100 * nat['Early study']:.0f}% before an agreement · {100 * nat['IA executed']:.0f}% after",
          f"Of {n(nat['n_resolved'])} requests filed 2000–2019 that have since been built or withdrawn, "
          f"{100 * nat['Early study']:.0f}% were built overall, and {100 * nat['IA executed']:.0f}% of those that signed an "
          f"interconnection agreement (IA) were built. The map weights every active request by these odds for its region and stage.",
          "Calculation",
          [LBNL_SRC("q_year, q_status, ia_date, IA_phase_clean, region")],
          ["Keep requests that entered a queue in 2000–2019 and are now 'operational' (built) or 'withdrawn'.",
           "A request 'reached an IA' if it has an IA date or LBNL marks it 'IA Executed' (LBNL marks all built "
           "projects this way).",
           "IA-executed odds = built ÷ requests that reached an IA. Early-study odds = share that reached an IA × "
           "IA-executed odds. Late-study odds = midpoint of the two (assumption: LBNL does not record the stage at "
           "which withdrawn requests left). Under construction = 90% (assumption).",
           f"Regional values are shrunk towards the national value with the weight of {50} requests."],
          {"columns": ["Region", "Resolved requests", "Reached an IA", "Built after IA (raw)", "Early study", "Late study",
                       "IA executed"], "rows": rows},
          "Survivorship: the 2000–2019 cohorts reflect older queue rules. Since FERC Order 2023, deposits and "
          "readiness rules may raise completion rates for today's requests.",
          ["Atlas: queue weights and risk assessment", "build_model.py", "risk_model.py"], "queue_stats.py")


def c18_durations():
    st = json.loads((PROCESSED / "queue_stats.json").read_text())["durations"]
    q = lambda d: f"{d['p50']:.1f} ({d['p25']:.1f}–{d['p75']:.1f}), n={n(d['n'])}" if d else "– (too few)"  # noqa: E731
    rows = [[r, q(d.get("to_ia")), q(d.get("to_cod"))] for r, d in st.items()]
    claim("C18", "How long interconnection takes, by region",
          f"{st['national']['to_cod']['p50']:.1f} years to operation (national median)",
          f"Projects that came online 2018–2025 took a median {st['national']['to_cod']['p50']:.1f} years from request to "
          f"operation; interconnection agreements signed 2020–2025 took a median {st['national']['to_ia']['p50']:.1f} years "
          f"from request.",
          "Calculation",
          [LBNL_SRC("q_date, ia_date, on_date, region")],
          ["Request → operation: built projects with an online date in 2018–2025; years = online date − queue date "
           "(0–25 years kept).",
           "Request → agreement: requests with an IA date in 2020–2025; years = IA date − queue date (0–20 kept).",
           "Report median and 25th–75th percentile per region; regions with fewer than 20 cases fall back to national."],
          {"columns": ["Region", "Years to signed IA: median (P25–P75)", "Years to operation: median (P25–P75)"],
           "rows": rows},
          "Only completed projects count, so slow projects still in the queue are missing: true durations for "
          "today's applicants are likely longer.",
          ["Atlas: risk assessment (time)"], "queue_stats.py")


def c19_cost_studies():
    c = pd.read_parquet(INTERIM / "cost_projects.parquet")
    t = c.groupby("region").agg(n_=("q_id", "size"), placed=("node", lambda s: (s >= 0).mean()),
                                recent=("study_year", lambda s: (s >= 2018).sum()), tot=("total_kw", "median"),
                                net=("net_kw", "median"))
    rows = [[r, n(v.n_), f"{100 * v.placed:.0f}%", n(v.recent), f"${v.tot:,.0f}", f"${v.net:,.0f}"] for r, v in t.iterrows()]
    rows.append(["Total", n(len(c)), f"{100 * (c.node >= 0).mean():.0f}%", n((c.study_year >= 2018).sum()),
                 f"${c.total_kw.median():,.0f}", f"${c.net_kw.median():,.0f}"])
    claim("C19", "What interconnection studies actually cost", f"{n(len(c))} studied projects",
          f"LBNL's cost datasets cover {n(len(c))} studied projects in MISO, PJM, SPP, NYISO, ISO-NE and five non-ISO "
          f"balancing authorities; {100 * (c.node >= 0).mean():.0f}% are placed on a substation of our network.",
          "Calculation",
          [src(f"data/raw/costs/{f}", "project-level POI, network and total cost per kW") for f in
           ("miso_costs_2021_clean_data.xlsx", "pjm_costs_2022_clean_data.xlsx", "spp_costs_2023_clean_data.xlsx",
            "nyiso_2022_final_data_cleaned_publication_vfinal.xlsx",
            "isone_interconnection_cost_data_publication_vfinal.xlsx", "ba_costs_2024_clean_data.xlsx")],
          ["Read each file; for the non-ISO file keep the latest study per project.",
           "Convert ISO costs from 2022 to 2024 dollars with the CPI-U annual-average ratio 313.689 / 292.655 = 1.072.",
           "Place ISO projects on a bus by joining their queue ID to the located LBNL history; place non-ISO projects "
           "at the nearest bus within 15 km of their published POI coordinates.",
           "Medians by region (all study years and statuses)."],
          {"columns": ["Region", "Projects", "Placed on a bus", "Studies since 2018", "Median total $/kW",
                       "Median network $/kW"], "rows": rows},
          "Costs are those assigned in studies, not final costs; withdrawn projects (often the most expensive) "
          "are included because a new applicant faces the same study. CAISO and ERCOT are not covered.",
          ["Atlas: risk assessment (cost)"], "cost_data.py")


def c20_validation():
    c = pd.read_parquet(INTERIM / "cost_projects.parquet")
    b = gpd.read_parquet(PROCESSED / "buses.parquet")[["node", "modeled", "headroom_gen_mw", "gen_signal"]]
    x = c[(c.node >= 0) & (c.study_year >= 2018) & c.net_kw.notna()].merge(b, on="node")
    x = x[x.modeled]
    meta = json.loads((PROCESSED / "risk_meta.json").read_text())
    rows = [[f"Signal: {s}", n(len(g)), f"${g.net_kw.median():,.0f}"] for s, g in x.groupby("gen_signal")]
    ratio = x.mw / x.headroom_gen_mw.clip(lower=5)
    bins = pd.cut(ratio, [0, 0.5, 1, 2, 4, float("inf")], labels=["<0.5", "0.5-1", "1-2", "2-4", ">4"])
    rows += [[f"Size ÷ modelled headroom {k}", n(len(g)), f"${g.net_kw.median():,.0f}  (×{meta['f_size_ratio'].get(str(k), 1):.2f})"]
             for k, g in x.groupby(bins, observed=True)]
    rows += [[f"Bus voltage {k}", "", f"×{v:.2f}"] for k, v in meta["g_kv"].items()]
    red, green = x[x.gen_signal == "red"].net_kw.median(), x[x.gen_signal == "green"].net_kw.median()
    claim("C20", "Does the map's congestion signal match real study costs?",
          f"red ${red:,.0f}/kW vs green ${green:,.0f}/kW",
          f"Across {n(len(x))} studies since 2018 placed on modelled substations, projects at substations the map colours "
          f"red were assigned a median ${red:,.0f}/kW of network upgrades, versus ${green:,.0f}/kW at green ones "
          f"({red / green:.1f}×). Costs also rise with project size relative to the modelled headroom.",
          "Model output",
          [{"name": "Cost studies on buses + model buses", "file": "data/interim/cost_projects.parquet, data/processed/buses.parquet",
            "detail": "net_kw, gen_signal, headroom_gen_mw", "url": None, "retrieved": ""}],
          ["Keep cost studies from 2018 on that sit on a modelled substation.",
           "Group by the substation's generation signal today and compare median network-upgrade cost.",
           "Group by project MW ÷ modelled existing-grid headroom. The multipliers in brackets (median of cost ÷ "
           "regional median) are what the risk model applies; voltage multipliers likewise."],
          {"columns": ["Group", "Studies", "Median network $/kW (multiplier used)"], "rows": rows},
          "Today's grid model is compared with studies done 2018–2023, while the grid and queue changed in between. "
          "It shows a directional relationship, not a precise prediction.",
          ["Atlas: risk assessment (cost)", "Method"], "risk_model.py")


def c21_cost_time():
    c = pd.read_parquet(INTERIM / "cost_projects.parquet")
    meta = json.loads((PROCESSED / "risk_meta.json").read_text())
    t = c[c.cod_date.notna() & c.q_date.notna() & (c.q_date.dt.year >= 2010)].copy()
    t["yrs"] = (t.cod_date - t.q_date).dt.days / 365.25
    t = t[t.yrs.between(0.3, 20)]
    tiers = pd.cut(t.net_kw, [-1, 10, 50, 150, float("inf")], labels=list(meta["tier_years_median"]))
    rows = [[k, n(len(g)), f"{g.yrs.median():.1f}", f"×{meta['tier_multiplier'][k]:.2f}"]
            for k, g in t.groupby(tiers, observed=False)]
    lo, hi = meta["tier_years_median"][rows[0][0]], meta["tier_years_median"][rows[-1][0]]
    claim("C21", "Bigger upgrades, longer waits", f"{lo:.1f} → {hi:.1f} years",
          f"Built projects in MISO, PJM and SPP (queued 2010 or later) with under $10/kW of network upgrades took a median "
          f"{lo:.1f} years from request to operation; those with over $150/kW took {hi:.1f} years.",
          "Calculation",
          [src("data/raw/costs/miso_costs_2021_clean_data.xlsx", "Done Date"),
           src("data/raw/costs/pjm_costs_2022_clean_data.xlsx", "Actual In Service Date"),
           src("data/raw/costs/spp_costs_2023_clean_data.xlsx", "In-Service Date")],
          ["Keep cost-study projects with a queue date (2010+) and an in-service date; years = in-service − queue (0.3–20).",
           "Group by network-upgrade cost tier; multiplier = tier median ÷ overall median. The risk model multiplies the "
           "regional time-to-operation by the multiplier of the expected cost tier."],
          {"columns": ["Network cost tier", "Projects", "Median years", "Multiplier used"], "rows": rows},
          "Small samples in the top tier; NYISO, ISO-NE and non-ISO files have no in-service dates.",
          ["Atlas: risk assessment (time)"], "risk_model.py")


def c22_risk_grades():
    rk = pd.read_parquet(PROCESSED / "risk.parquet")
    meta = json.loads((PROCESSED / "risk_meta.json").read_text())
    cuts = [-1, 25, 40, 55, 70, 101]
    rows = []
    for P, g in rk.groupby("size_mw"):
        gr = pd.cut(g.risk, cuts, labels=list("ABCDE")).value_counts().reindex(list("ABCDE")).fillna(0)
        rows.append([f"{P:,} MW"] + [f"{100 * v / len(g):.0f}%" for v in gr.values] + [f"${g.cost_kw.median():,.0f}",
                                                                                         f"{g.years.median():.1f}",
                                                                                         f"{100 * g.p_fit.median():.0f}%"])
    w = meta["weights"]
    claim("C22", "How risk grades are distributed", "share of substations by grade and project size",
          "With default weights, most substations earn A or B for a 50 MW project, while most earn D or E for 1,000 MW.",
          "Assumption-based arithmetic",
          [{"name": "Risk model", "file": "data/processed/risk.parquet", "detail": "", "url": None, "retrieved": ""}],
          [f"Cost score: 100 at ${meta['cost_anchor'][0]}/kW falling linearly to 0 at ${meta['cost_anchor'][1]}/kW. "
           f"Time score: 100 at {meta['time_anchor'][0]} years to 0 at {meta['time_anchor'][1]} years. Capacity score = "
           "chance the project still fits (0–100).",
           f"Risk index = 100 − ({100 * w['cost']:.0f}% cost + {100 * w['time']:.0f}% time + {100 * w['fit']:.0f}% capacity). "
           "Grades: A < 25, B 25–40, C 40–55, D 55–70, E ≥ 70.",
           f"Capacity fit allows a log-normal error of σ = {meta['model_sigma']} on the modelled headroom (assumption)."],
          {"columns": ["Project size", "A", "B", "C", "D", "E", "Median $/kW", "Median years", "Median fit"], "rows": rows},
          "The anchors, weights and model-error allowance are judgement calls, not data; they decide the grade boundaries.",
          ["Atlas: risk assessment"], "risk_model.py")


def c23_unit_costs():
    m = json.loads((PROCESSED / "risk_meta.json").read_text())["miso"]
    rows = [[f"{kv} kV", f"${a:.1f}M", f"${r:.2f}M", f"${nl:.2f}M"] for kv, a, r, nl in
            zip(m["kv"], m["add_position_baah_musd"], m["reconductor_musd_per_mile"], m["new_line_musd_per_mile"])]
    claim("C23", "Unit costs used to price upgrades", "MISO MTEP24 cost guide",
          "Substation connections and line upgrades are priced with MISO's exploratory unit costs (2024 dollars, including "
          "30% contingency and financing during construction).",
          "Source table",
          [src("data/raw/costs/miso_cost_guide_mtep24.pdf", "Tables 4.1-1, 4.1-3, 4.2-1")],
          ["Connection = 'add 1 position, breaker-and-a-half bus' at the substation's highest voltage.",
           "Line upgrade = reconductor if the line is heat-limited and the needed extra flow is at most its usable "
           "rating; otherwise a new single-circuit line (median of MISO's state values).",
           "Cost per mile × line length; the project's share = its added flow ÷ (its added flow + the queue's overload)."],
          {"columns": ["Voltage", "Add 1 position", "Reconductor per mile", "New line per mile"], "rows": rows},
          "MISO's figures are planning estimates for its footprint; costs elsewhere (e.g. California, the Northeast) "
          "are typically higher. Reconductoring with advanced conductors costs more than the ACSR/ACSS basis.",
          ["Atlas: risk assessment (upgrade list)"], "risk_model.py")


COST_FILES = ("miso_costs_2021_clean_data.xlsx", "pjm_costs_2022_clean_data.xlsx", "spp_costs_2023_clean_data.xlsx",
              "nyiso_2022_final_data_cleaned_publication_vfinal.xlsx",
              "isone_interconnection_cost_data_publication_vfinal.xlsx", "ba_costs_2024_clean_data.xlsx")
SCORE_USE = ["Atlas: Score my project", "README"]


def c24_project_model():
    m = json.loads((PROCESSED / "project_model.json").read_text())
    v, coef = m["validation"], m["m0"]["coef"]
    names = {"region": "Region", "tech": "Technology", "size": "Size", "voltage": "POI voltage",
             "siblings": "Same county & technology filed within 60 days", "ordinance": "County siting ordinance (solar/wind)"}
    rows = [[names[f], lv, f"×{math.exp(b):.2f}"] for f in names
            for lv, b in sorted(coef[f].items(), key=lambda kv: -kv[1])]
    claim("C24", "What predicts that a project reaches operation",
          f"AUC {v['auc_cv']:.2f} · {100 * v['decile_low']:.0f}% → {100 * v['decile_high']:.0f}% built",
          f"Among {n(v['n_resolved'])} requests filed 2000–2019 that were built or withdrawn, the tenth our model rates "
          f"lowest was {100 * v['decile_low']:.0f}% built and the tenth it rates highest {100 * v['decile_high']:.0f}%. "
          f"Discrimination (AUC) is {v['auc_cv']:.2f} in 5-fold cross-validation, against {v['auc_region_only']:.2f} for "
          "region alone (what the map's queue weights use).",
          "Calculation",
          [LBNL_SRC("q_year, q_status, IA_phase_clean, ia_date, type_clean, mw_1-3, region, fips_code, poi_name, q_date"),
           src("data/raw/ordinances/solar_ordinances_2025.xlsx", "sheet County-Level"),
           src("data/raw/ordinances/wind_ordinances_2025.xlsx", "sheet County-Level")],
          ["Keep requests filed 2000–2019. Built = 1, withdrawn = 0; the "
           f"{n(v['n_active_fractional'])} still active count fractionally with their region × stage odds (C17).",
           "Features known at filing: region, technology, size, POI voltage, other requests in the same county and "
           "technology filed within 60 days (parallel filings), the county's NREL siting ordinance (restrictive = ban, "
           "project-size cap, or setback ≥ 2,000 ft for wind / ≥ 500 ft for solar from non-participating homes), entry era.",
           "Regularised logistic regression (L2 = 1). A second fit on requests that signed an interconnection agreement "
           f"({n(m['n_after_ia'])}) scores projects past that stage; late study takes the midpoint.",
           "Coefficients are centred on the training mix, so ×1.00 = typical; the page shows each as percentage points.",
           f"Out-of-time check: trained on 2000–2014 filings, AUC {v['auc_out_of_time']:.2f} on 2015–2019; it predicted "
           f"{100 * v['out_of_time_pred']:.0f}% built against {100 * v['out_of_time_actual']:.0f}% resolved so far."],
          {"columns": ["Factor", "Level", "Odds vs typical"], "rows": rows},
          "Public attributes explain only part of the outcome; site control, financing and offtake are not in the data. "
          "Service type (NRIS/ERIS) and the proposed online date were left out: regions record them inconsistently, and "
          "LBNL stores the latest proposed date, which leaks the outcome. The ordinance data was extracted with LLMs by NREL "
          "and most ordinances post-date the 2000–2019 filings.",
          SCORE_USE, "project_model.py")


def c25_cost_outcome():
    cost = json.loads((PROCESSED / "project_model.json").read_text())["cost"]
    rows = [[lab, n(k), f"{100 * b:.0f}%", f"×{math.exp(beta):.2f}"]
            for lab, k, b, beta in zip(cost["labels"], cost["n_tier"], cost["built_share"], cost["beta"])]
    claim("C25", "Expensive studies end in withdrawal",
          f"{100 * cost['built_share'][0]:.0f}% built under $10/kW → {100 * cost['built_share'][-1]:.0f}% over $400/kW",
          f"Of {n(cost['n'])} studied requests that were later built or withdrawn, {100 * cost['built_share'][0]:.0f}% of those "
          f"assigned under $10/kW of network upgrades were built, against {100 * cost['built_share'][-1]:.0f}% of those assigned "
          "over $400/kW. The score uses the developer's own study cost when given.",
          "Calculation",
          [src(f"data/raw/costs/{f}", "Request Status, network cost per kW") for f in COST_FILES],
          ["Keep cost-study projects whose status is Withdrawn, Complete or Operational and that have a network cost.",
           "Built share by network-cost tier.",
           "Logistic regression built ~ cost tier + region; tier coefficients centred on the tier mix (odds column). "
           "Applied only before an interconnection agreement is signed."],
          {"columns": ["Network cost", "Studied requests", "Built", "Odds vs typical"], "rows": rows},
          "Cost is known only after a study, so it applies to projects already studied. ERCOT and CAISO are not covered.",
          SCORE_USE, "project_model.py")


def c26_permits():
    p = json.loads((PROCESSED / "project_model.json").read_text())["permits"]
    rows = [[k, n(v["n"]), f"{100 * v['built']:.0f}%", f"×{math.exp(v['beta']):.2f}"] for k, v in p.items()]
    claim("C26", "Permitted projects get built more often",
          f"{100 * p['Not started']['built']:.0f}% → {100 * p['Approved']['built']:.0f}% built",
          f"Of planned units on EIA's December 2021 list, {100 * p['Not started']['built']:.0f}% of those whose regulatory "
          f"approvals had not started were operating by the current file, against {100 * p['Approved']['built']:.0f}% of "
          "those with approvals received.",
          "Calculation",
          [src("data/raw/eia860m_archive/december_generator2021.xlsx", "sheet Planned, Status"),
           src("data/raw/eia860m/august_generator2026.xlsx", "sheets Operating, Retired")],
          ["Planned units of at least 5 MW in December 2021, by status code: (P) approvals not initiated = Not started, "
           "(L) approvals pending = Applied, (T) approvals received = Approved.",
           "Built = the same plant and generator ID appears as operating (or since retired) in the current file.",
           "Odds ratio against Not started; the score adds its log as a driver."],
          {"columns": ["Permits", "Units", "Built", "Odds vs not started"], "rows": rows},
          "EIA's planned list holds projects close to construction, not early queue requests, and the sample is small.",
          SCORE_USE, "project_model.py")


def c27_assumptions():
    pr = json.loads((PROCESSED / "project_model.json").read_text())["priors"]
    rows = [[k.title(), lv, f"×{v:.2f}"] for k, d in pr.items() for lv, v in d.items()]
    rows.append(["Stage", "Under construction", "90% built"])
    claim("C27", "Score inputs that are assumptions", "local opposition, offtake, construction",
          "No public dataset links local opposition or offtake contracts to queue outcomes. Until users' outcomes "
          "calibrate them, the score applies these team estimates (marked * on the page).",
          "Assumption-based arithmetic",
          [{"name": "Team assumption", "file": "pipeline/project_model.py", "detail": "PRIORS", "url": None, "retrieved": ""}],
          ["Each answer multiplies the odds of reaching operation by the factor shown.",
           "Under construction is scored at 90%, as in the map's queue weights (C17).",
           "Remaining time under construction is taken as 0.5–2 years."],
          {"columns": ["Input", "Answer", "Odds multiplier"], "rows": rows},
          "Judgement, not data. County ordinance data (C24) shows only a small effect in public records, so "
          "project-specific opposition is left to the developer's answer.",
          SCORE_USE, "project_model.py")


def c28_similarity():
    m = json.loads((PROCESSED / "project_model.json").read_text())
    k = m["knn"]
    v, w = k["validation"], k["weights"]
    dist = {"region": "0 same region, 1 other", "tech": "0 same, 0.5 related (e.g. solar / solar+storage), 1 other",
            "size": "1 per doubling of MW (max 2)", "kv": "1 per doubling of POI voltage; 0.5 if unknown",
            "geo": f"km between POIs / {k['geo_km']}; 1 if unknown", "year": "years between filings / 10 (new = 2019)",
            "sib": "parallel filings level (0, 1–2, 3+) difference / 2",
            "ord": "county ordinance level difference / 2 (solar, wind)",
            "cost": "|ln((a+5)/(b+5))| / ln 3 of study $/kW; 1 if no study on record",
            "crowd": "|log2((a+0.25)/(b+0.25))| of substation crowding at filing (C29); 0.5 if unknown"}
    rows = [[f, dist[f], f"{w[f]:g}"] for f in k["feats"]]
    claim("C28", "Matching a new project to similar past projects",
          f"AUC {v['auc']:.2f} · {100 * v['decile_low']:.0f}% → {100 * v['decile_high']:.0f}% built",
          f"Each of {n(v['n_resolved'])} past requests that were built or withdrawn (filed 2000–2019) was scored from its "
          f"{v['k']} most similar other past requests, leaving out its own filing cluster. The tenth scored lowest was "
          f"{100 * v['decile_low']:.0f}% built and the tenth scored highest {100 * v['decile_high']:.0f}% (AUC {v['auc']:.2f}; "
          f"the logistic model of C24 reaches {v['auc_logistic_cv']:.2f} on the same history). The atlas scores a new "
          "project the same way.",
          "Calculation",
          [LBNL_SRC("q_year, q_status, ia_date, type_clean, mw_1-3, region, fips_code, poi_name, q_date"),
           src("data/raw/ordinances/solar_ordinances_2025.xlsx", "sheet County-Level"),
           src("data/raw/ordinances/wind_ordinances_2025.xlsx", "sheet County-Level")] +
          [src(f"data/raw/costs/{f}", "network cost per kW, joined by region + queue ID") for f in COST_FILES[:5]],
          [f"Database: all {n(v['n'])} requests filed 2000–2019. Outcome = 1 built, 0 withdrawn; the {n(v['n_active'])} still "
           "in a queue count with their region × stage odds (C17), so recent cohorts, whose resolved part is mostly early "
           "withdrawals, are not biased towards failure. Attributes: region, technology, "
           "MW, POI voltage and location (located LBNL history), parallel filings, county ordinance (C24), interconnection "
           f"agreement, network cost from LBNL cost studies where one exists ({n(v['n_cost'])} requests), and how crowded "
           f"the substation was when the request was filed (C29; {n(v.get('n_crowd', 0))} requests).",
           "Distance to each past project = Σ weight × per-input distance (table). The K nearest give "
           f"P(built) = (sum of their outcomes + {k['m']} × base rate) / (K + {k['m']}).",
           f"Weights and K were tuned by random search (71 weight sets) and coordinate refinement, maximising AUC on "
           f"3,000 past projects each scored from all others except its own filing cluster (same county and technology "
           f"within a year). K is the largest neighbour count within 0.01 AUC of the best "
           f"(AUC by K: {', '.join(f'{kk}: {a:.3f}' for kk, a in v['auc_by_k'].items())}), because with few "
           f"neighbours one project's score jumps when an input changes slightly. Chosen: K = {v['k']}.",
           f"The substation-crowding weight (C29) was added later with the other weights fixed: of 0, 0.25, 0.5, 1 and 2, "
           f"{w.get('crowd', 0):g} raised the leave-cluster-out AUC most ({v.get('auc_no_crowd', 0):.3f} → {v['auc']:.3f}) while the "
           f"out-of-time AUC moved {v.get('auc_oot_no_crowd', 0):.3f} → {v['auc_out_of_time']:.3f}. A full retune with crowding "
           "matched the in-sample AUC but did worse out of time, so it was not adopted.",
           f"Out-of-time check: past projects filed 2015–2019 scored only from those filed by 2014: AUC "
           f"{v['auc_out_of_time']:.2f}, predicted {100 * v['oot_pred']:.0f}% built vs {100 * v['oot_actual']:.0f}% actual "
           "among those already resolved (mostly early withdrawals for these cohorts)."]
          + ([f"Calibration: the matched share P is mapped to logit(P') = {k['cal']['a']:.2f} + {k['cal']['b']:.2f} × logit(P) "
              f"(after an agreement: {k['cal_ia']['a']:.2f} + {k['cal_ia']['b']:.2f} × logit(P)), fitted on the leave-cluster-out "
              f"scores of all {n(v['n'])} past requests with still-active ones at their stage odds. Mean score "
              f"{100 * v['mean_all_pred_raw']:.1f}% → {100 * v['mean_all_pred_cal']:.1f}% against {100 * v['mean_all_actual']:.1f}% "
              f"observed; for 2015–2019 filings scored only from earlier ones, {100 * v['oot_all_pred_raw']:.0f}% → "
              f"{100 * v['oot_all_pred_cal']:.0f}% against {100 * v['oot_all_actual']:.0f}%."] if "cal" in k else [])
          + [
           f"With a study cost: AUC {v['auc_cost_with']:.2f} on the {n(v['n_cost'])} requests that have one, vs "
           f"{v['auc_cost_without']:.2f} when cost is left out of the match.",
           f"After an interconnection agreement (matched only with past projects that signed one): AUC {v['auc_ia']:.2f} "
           f"on {n(v['n_ia'])} requests.",
           "Permits, local opposition and offtake are not recorded for past projects; the page applies them afterwards "
           "as odds adjustments (C26, C27). In regions with no cost studies on record (CAISO, ERCOT) the study cost is "
           "applied the same way, from the cost bands of C25, instead of being matched."],
          {"columns": ["Input", "Distance", "Weight"], "rows": rows},
          "Similarity is only as good as what the history records. Requests are matched to locations by POI name or "
          "county (C8), and the 2000–2019 outcomes reflect older queue rules. Validation can only use resolved requests, "
          "which for recent filings skew to early withdrawals, so mid-range scores look a few points high against them.",
          SCORE_USE, "similarity.py")


def c29_crowding():
    m = json.loads((PROCESSED / "project_model.json").read_text())
    ct, v = m["crowding"], m["knn"]["validation"]
    lab, built, cnt = ct["labels"], ct["built"], ct["n"]
    rows = [["All regions", *[f"{100 * b:.0f}%" for b in built]], ["Requests", *[n(x) for x in cnt]]]
    rows += [[r, *["–" if b is None else f"{100 * b:.0f}%" for b in bs]] for r, bs in sorted(ct["by_region"].items())]
    hi = sum(b * c for b, c in zip(built[2:], cnt[2:])) / max(sum(cnt[2:]), 1)
    claim("C29", "Crowded substations: fewer projects get built",
          f"{100 * built[0]:.0f}% built under 0.5× → {100 * hi:.0f}% above 1×",
          f"Of the requests filed 2000–2019 that were built or withdrawn, {100 * built[0]:.0f}% were built when the queue already "
          f"at their substation plus their own MW was under half its N-1 branch capacity, against {100 * hi:.0f}% above 1×. "
          "The score matches a new project with past ones on this ratio, computed from today's queue.",
          "Calculation",
          [LBNL_SRC("q_date, wd_date, on_date, q_status, mw_1, poi_name, county"),
           src("data/raw/hifld/transmission_lines.geojson", "line ratings by voltage class (C9), N-1 branch capacity per bus")],
          ["Place every LBNL request (2000–2025, any status) on a substation (C8).",
           "For each request, add the MW of earlier requests at the same substation still active on its filing date: filed "
           "before it and not yet withdrawn or online. Missing withdrawal or online dates take the regional median duration "
           "for that outcome; still-active requests count as active until today.",
           "Crowding = (that MW + the request's own MW) ÷ the substation's N-1 branch capacity (sum of its line limits less the "
           "largest, floored at 50 MW), the same capacity the map's queue-pressure lens uses.",
           "Built share by crowding band, for requests filed 2000–2019 that were built or withdrawn.",
           f"In the similarity score (C28) it is one more input: AUC {v['auc']:.3f} with it, {v.get('auc_no_crowd', float('nan')):.3f} "
           f"with its weight set to zero (out of time {v['auc_out_of_time']:.3f} vs {v.get('auc_oot_no_crowd', float('nan')):.3f}). "
           "Region, size, voltage and location already carry much of the same information, so the gain is small; it mainly "
           "lets the score tell two nearby substations apart."],
          {"columns": ["Built share", *lab], "rows": rows},
          f"N-1 capacity comes from today's network model; most lines predate the filings, but some were added since. Requests "
          f"placed by county (C8) may sit on the wrong substation. {n(ct['n_unknown'])} resolved requests could not be placed.",
          SCORE_USE, "project_model.py")


def c30_all_in_cost():
    import applicant
    m = json.loads((PROCESSED / "risk_meta.json").read_text())["miso"]
    rf = applicant.GEN_TIE_ROUTE_FACTOR
    rows = [[f"{kv} kV", f"${nl:.2f}M", f"${nl * rf * 10 / 1.609:.1f}M", f"${nl * rf * 10 / 1.609 * 1e6 / 200e3:,.0f}"]
            for kv, nl in zip(m["kv"], m["new_line_musd_per_mile"]) if kv >= 115]
    claim("C30", "All-in connection cost", f"network + substation position + line × {rf} routing",
          "The atlas's cost per kW for a site adds three parts: network upgrades (the developer's study, else the atlas "
          "estimate at the exact size), one new breaker position at the substation, and the line from the project to the "
          "substation.",
          "Assumption-based arithmetic",
          [src("data/raw/costs/miso_cost_guide_mtep24.pdf", "Tables 4.1-1 (new line per mile), 4.2-1 (add 1 position)"),
           {"name": "Team assumption", "file": "pipeline/applicant.py", "detail": "GEN_TIE_ROUTE_FACTOR", "url": None, "retrieved": ""}],
          ["Network upgrades: the developer's study cost if given; otherwise the atlas estimate (risk model, C19–C20), "
           "interpolated in log MW between the modelled sizes. ERCOT: none (utility-funded). Large loads: not estimated.",
           "Substation position: MISO MTEP24 'add 1 position, breaker-and-a-half' at the substation voltage (C23) ÷ project kW.",
           f"Line to the substation: straight-line km from the place the developer typed or clicked × {rf} for routing, in miles, "
           "× MISO's new single-circuit line cost per mile at the substation voltage. Zero when a substation is picked directly.",
           "The range shown applies the spread of studies around the atlas estimate (interquartile) to the network part."],
          {"columns": ["Voltage", "New line per mile", "10 km line", "per kW at 200 MW"], "rows": rows},
          "Lines to a project are often built at a lower voltage or shared with neighbours, so this can overstate them; "
          "land, permitting and the project's own substation are not included.",
          ["Atlas: Score my project (all-in cost, size table, other substations)"], "applicant.py")


def c31_queue_changes():
    left = pd.read_parquet(INTERIM / "queue_left.parquet")
    q = pd.read_parquet(INTERIM / "queue_projects.parquet")
    ch = json.loads((MAP_DATA / "changes.json").read_text())
    new = q[pd.to_datetime(q.q_date, errors="coerce").dt.year >= 2026]
    isos = sorted(set(left.iso) | set(new.iso))
    rows = [[i, n((new.iso == i).sum()), gw(new.mw[new.iso == i].sum()), n((left.iso == i).sum()), gw(left.mw[left.iso == i].sum())]
            for i in isos]
    rows.append(["Total", n(len(new)), gw(new.mw.sum()), n(len(left)), gw(left.mw.sum())])
    claim("C31", "What changed in the queue since end-2025",
          f"{n(len(new))} new · {n(len(left))} left ({gw(left.mw.sum(), 0)} GW)",
          f"{n(len(left))} requests ({gw(left.mw.sum(), 0)} GW) that LBNL listed as active at the end of 2025 are no longer active in "
          f"their ISO's October 2026 file; {n(len(new))} active requests carry a 2026 queue date.",
          "Calculation",
          [LBNL_SRC("q_status, q_id, region"), *[src(f"data/raw/queues/{f}", "full history of queue IDs") for f in
                                                 ("caiso_public_queue.xlsx", "miso_queue.json", "nyiso_queue.xlsx", "pjm_queue.xlsx", "isone_queue.html")]],
          ["Left: LBNL requests active at end-2025 whose queue ID the ISO's live file lists (that file also covers withdrawn and "
           "completed requests) but not among its active ones. Only CAISO, MISO, NYISO, PJM and ISO-NE publish that history.",
           f"Placed on the substation their LBNL record was matched to ({n(len(ch['uid']))} of them).",
           "New: active requests with a queue date in 2026 or later (queue dates are missing for some ISOs' requests)."],
          {"columns": ["ISO", "New", "New GW", "Left", "Left GW"], "rows": rows},
          "Left mixes withdrawals and projects that entered service. SPP, ERCOT and the non-ISO utilities cannot be checked.",
          ["Atlas: Score my project (queue changes, watch)"], "normalize_queues.py")


def c32_order2023():
    import applicant
    O = applicant.ORDER_2023
    rows = []
    for mw_, nu_kw in ((50, 50), (200, 100), (500, 150)):
        for g in applicant.gates(mw_, nu_kw * mw_ * 1000):
            rows.append([f"{mw_} MW, ${nu_kw}/kW", g["gate"], f"${g['held'] / 1e6:,.2f}M", f"${g['penalty'] / 1e6:,.2f}M"])
    claim("C32", "Deposits and withdrawal penalties (FERC Order 2023)", "2× study deposit → 20% of upgrades",
          "Under FERC Order 2023's pro forma procedures, a request posts a study deposit and twice that as a readiness deposit; "
          "the readiness deposit rises to 5%, 10% and 20% of the assigned network-upgrade cost, and a withdrawal costs a matching "
          "penalty. The atlas applies these to each site's estimated upgrade cost.",
          "Source table",
          [{"name": s["name"], "file": "pipeline/applicant.py", "detail": "ORDER_2023", "url": s["url"], "retrieved": "2026-11-25"}
           for s in O["sources"]],
          [f"Application fee ${O['application_fee']:,} (nonrefundable). Study deposit: $35,000 + $1,000/MW below 80 MW, $150,000 for "
           "80–200 MW, $250,000 above.",
           "Held at each gate = study deposit + readiness deposit, which is 2× the study deposit with the request, then the larger "
           "of that and 5% (cluster restudy), 10% (facilities study), 20% (agreement) of the network-upgrade cost.",
           "Withdrawal penalty: 2× study costs during the cluster study (study costs taken as the study deposit), then 5%, 10%, "
           "20% of network-upgrade cost; capped at the amount held (Order 2023-A).",
           f"Waived if assigned network-upgrade costs rose {100 * O['exempt_increase']['cluster']:.0f}% or more in the latest cluster "
           f"study report ({100 * O['exempt_increase']['facilities']:.0f}% in the facilities study), or if the withdrawal does not "
           "affect other requests.",
           "Expected penalty on the page: chance of reaching an agreement = P(built) ÷ the region's odds after an agreement (C17); "
           "withdrawals before it pay between the cluster-study and facilities-study penalty, after it 20%."],
          {"columns": ["Example", "Gate", "Held", "Penalty if withdrawn"], "rows": rows},
          "Law-firm summaries of the order, not the tariff text. ISOs and utilities filed their own compliance tariffs with "
          "different amounts and timing; ERCOT is not FERC-jurisdictional. Requests in transition processes follow other rules.",
          ["Atlas: Score my project (cash at risk)"], "applicant.py")


RADII_MI = (5, 10, 25, 50, 100)


def c33_radius_estimate():
    """The map's location estimate: past projects within a radius of a clicked point, validated on history."""
    import numpy as np
    from scipy.spatial import cKDTree
    from similarity import auc
    C = json.loads((MAP_DATA / "comps.json").read_text())
    v = json.loads((PROCESSED / "project_model.json").read_text())["knn"]["validation"]
    lat = np.array([np.nan if x is None else x for x in C["lat"]], float)
    lon = np.array([np.nan if x is None else x for x in C["lon"]], float)
    o, s, t, y, rg = (np.array(C[k], float) for k in ("o", "s", "t", "y", "rg"))
    idx = np.where(~np.isnan(lat))[0]
    o, s, t, y, rg = o[idx], s[idx], t[idx], y[idx], rg[idx]
    X = np.column_stack([lon[idx] * 111.0 * np.cos(np.radians(lat[idx])), lat[idx] * 111.0])   # km
    tree = cKDTree(X)
    reg_rate = {r: o[rg == r].mean() for r in np.unique(rg)}
    m = 3
    test = np.where(s < 2)[0]
    yb = s[test] == 1

    def own_cluster(q, cand):   # the request itself and its re-filings: same spot, same technology, within a year
        return (np.abs(X[cand] - X[q]).sum(1) < 1.5) & (t[cand] == t[q]) & (np.abs(y[cand] - y[q]) <= 1)

    rows, res = [], {}
    for r_mi in RADII_MI:
        pred, cnt = np.zeros(len(test)), np.zeros(len(test))
        for j, (q, lst) in enumerate(zip(test, tree.query_ball_point(X[test], r_mi * 1.609344))):
            lst = np.asarray(lst, int)
            lst = lst[~own_cluster(q, lst)]
            if not len(lst):   # none inside: the nearest other request
                _, near = tree.query(X[q], k=30)
                near = np.asarray(near, int)
                lst = near[~own_cluster(q, near)][:1]
            cnt[j] = len(lst)
            pred[j] = (o[lst].sum() + m * reg_rate[rg[q]]) / (len(lst) + m)
        res[r_mi] = auc(yb, pred)
        rows.append([f"{r_mi} mi", f"{res[r_mi]:.3f}", n(np.median(cnt)), f"{100 * np.mean(cnt <= 1):.0f}%"])
    a_reg = auc(yb, np.array([reg_rate[r] for r in rg[test]]))
    rows += [["Region only", f"{a_reg:.3f}", "–", "–"], ["Similarity model (C28)", f"{v['auc']:.3f}", "–", "–"]]
    claim("C33", "Estimating from past projects near a location",
          f"AUC {res[10]:.2f} at 10 mi vs {v['auc']:.2f} for the model score",
          f"The map's location estimate uses every past request within a radius of the clicked point. Scored the same way, "
          f"each of {n(len(test))} past requests that were built or withdrawn is ranked with AUC {res[10]:.2f} at 10 miles "
          f"(0.5 = coin flip), little better than its region alone ({a_reg:.2f}) and well below the similarity model "
          f"({v['auc']:.2f}), which also matches technology, size, voltage, filing year and cost.",
          "Calculation",
          [LBNL_SRC("q_year, q_status, IA_phase_clean, type_clean, mw_1-3, region, poi_name, county"),
           {"name": "Atlas similarity database", "file": "map/data/comps.json", "detail": "lat, lon, o, s, t, y, rg",
            "url": None, "retrieved": ""}],
          ["Projects: the located requests filed 2000–2019 of C28 (built = 1, withdrawn = 0, still in queue = its region and "
           "stage odds, C17), each at the substation it was matched to (C8).",
           f"Estimate at a point: (sum of outcomes within the radius + {m} × the region's mean outcome) ÷ (projects + {m}). If "
           "no project falls inside, the nearest one is used.",
           "Validation: each past request that was built or withdrawn is estimated from the others around it, leaving out "
           "itself and its re-filings (same location, technology and filing year ± 1), then ranked against its outcome (AUC).",
           "The page also shows the median years to operation of those built and the median network cost of their LBNL "
           "cost studies, and the active queue inside the radius (not part of the estimate)."],
          {"columns": ["Radius", "AUC", "Median projects inside", "None inside"], "rows": rows},
          "Location alone says little about whether a project gets built: technology, size, filing year and study cost "
          "matter more (C24, C28). Requests placed by county (C8) may sit on the wrong substation. The model score is "
          "shown under the estimate for that reason.",
          ["Atlas: location estimate (step 3)"], "claims.py")


def main():
    lb = read_lbnl_raw()
    b = gpd.read_parquet(PROCESSED / "buses.parquet")
    q = pd.read_parquet(PROCESSED / "queue.parquet")
    lines = gpd.read_parquet(PROCESSED / "lines.parquet")
    c1_active_queue()
    c2_lbnl_status(lb)
    c3_outcomes(lb)
    c4_requests_per_year(lb)
    c5_transmission_providers(lb)
    c6_developers(lb)
    c7_in_study()
    c8_matching()
    c9_model_size()
    c10_signals(b)
    c11_red_by_iso(b, q)
    c12_constraints(lines)
    c13_storage(b)
    c14_market_sizing()
    c15_spot_checks(b)
    c16_data_volume()
    c17_completion_odds()
    c18_durations()
    c19_cost_studies()
    c20_validation()
    c21_cost_time()
    c22_risk_grades()
    c23_unit_costs()
    c24_project_model()
    c25_cost_outcome()
    c26_permits()
    c27_assumptions()
    c28_similarity()
    c29_crowding()
    c30_all_in_cost()
    c31_queue_changes()
    c32_order2023()
    c33_radius_estimate()
    out = {"generated": str(date.today()), "claims": CLAIMS}
    (MAP_DATA / "claims.json").write_text(json.dumps(out, indent=1, default=str), encoding="utf-8")
    for c in CLAIMS:
        log(f"{c['id']:>4} {c['title']}: {c['value']}")


if __name__ == "__main__":
    main()
