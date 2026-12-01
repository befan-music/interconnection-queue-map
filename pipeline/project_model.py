"""Project risk score: the model behind the atlas's "Score my project" tool.

P(reach commercial operation) for one project, from what the developer tells us plus what the atlas
knows about the substation. Every term is a log-odds adjustment, so the page can add them up and
show each one as a driver.

1. Public attributes (validated): logistic regression on LBNL Queued Up requests filed 2000-2019.
   Resolved requests count as 1 (built) or 0 (withdrawn); the 8.5% still active count fractionally
   with their region x stage odds (queue_stats.json), so slow-but-alive projects are not dropped.
   Features: region, technology, size, POI voltage, parallel filings (other requests in the same
   county and technology within 60 days), county siting ordinance (NREL 2025; solar and wind only),
   entry era. Two fits: from application (all requests) and after an interconnection agreement (IA).
   Late study = midpoint of the two in log-odds; under construction = 90% (assumption, as in C17).
   Coefficients are centred on the training mix, so 0 = typical and each term reads as a driver.
2. Network-upgrade cost from the developer's study (validated): logistic regression of built vs
   withdrawn on cost tier + region, LBNL cost studies. Applied before an IA only.
3. Permits (validated): EIA-860M planned units, permit status in December 2021 vs operating by
   the current file. Odds ratios against "not started".
4. Local opposition and offtake (assumption): team priors until users' outcomes calibrate them.
5. Comparable projects: resolved LBNL requests filed 2005-2019 with location, for the comps list
   and the time-to-operation range (computed on the page). Each carries the substation crowding it
   filed into: (MW of earlier requests still active at the same substation + its own MW) / N-1 branch
   capacity, from the located LBNL history (withdrawal / online dates, imputed by regional median when
   missing). The page computes the same ratio for a new project from today's queue.
6. Calibration: logit(P') = a + b logit(P) on the leave-cluster-out similarity scores of every past
   request (still-active ones at their stage odds), separately before and after an IA.
Outputs: map/data/score.json, map/data/comps.json, data/processed/project_model.json (for claims.py)
"""
import json
import sys
from pathlib import Path

import geopandas as gpd
import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
import similarity as sim  # noqa: E402
from common import INTERIM, MAP_DATA, PROCESSED, RAW, log  # noqa: E402
from normalize_queues import read_lbnl_raw  # noqa: E402
from success_factors import auc, design, features, logit_fit  # noqa: E402

COHORT = (2000, 2019)
K_CHOICES = (25, 50, 75, 100)           # neighbour counts considered for the similarity score
K_TOLERANCE = 0.01                      # AUC given up for a steadier score
NOW_ERA = "2015-19"                     # newest era with mostly resolved outcomes; applied to new projects
P_CONSTRUCTION = 0.90
STAGE_MAP = {"IA Executed": "IA executed", "Construction": "Construction", "Facility Study": "Late study",
             "IA Pending": "Late study", "System Impact Study": "Late study"}
FEATS = ["region", "tech", "size", "voltage", "siblings", "ordinance", "era"]
REF = {"region": "PJM", "tech": "Solar", "size": "50-100 MW", "voltage": "100-150 kV", "siblings": "none",
       "ordinance": "none", "era": "2010-14"}
CROWD_BINS = [-1, 0.5, 1, 1.5, 3, np.inf]
CROWD_LABELS = ["<0.5x", "0.5-1x", "1-1.5x", "1.5-3x", ">3x"]
COST_BINS = [-1, 10, 50, 150, 400, np.inf]
COST_LABELS = ["<$10/kW", "$10-50/kW", "$50-150/kW", "$150-400/kW", ">$400/kW"]
PERMIT_CODES = {"P": "Not started", "L": "Applied", "T": "Approved"}
# team assumptions (odds multipliers), shown as such on the page until outcome data calibrates them
PRIORS = {
    "opposition": {"None known": 1.0, "Some concerns": 0.75, "Organized / litigation": 0.45},
    "offtake": {"None": 1.0, "Negotiating": 1.3, "Signed": 2.0},
}


# ---- county siting ordinances (NREL) -------------------------------------------------------------
def ordinances():
    """{GEOID: category} per technology; 1 = ordinance on record, 2 = restrictive (ban/moratorium,
    project-size cap, or large setback from non-participating homes)."""
    out = {}
    for tech, min_ft, mult_ft in (("wind", 2000, 500), ("solar", 500, 15)):
        d = pd.read_excel(RAW / "ordinances" / f"{tech}_ordinances_2025.xlsx", sheet_name="County-Level", header=1)
        d["geoid"] = pd.to_numeric(d["County Subdivision FIPS Code"], errors="coerce")
        d = d[d.geoid.notna()]
        d["geoid"] = d.geoid.astype(int).astype(str).str.zfill(5)
        s = d[d.Feature.eq("Structures (Non-Participating)")]
        v = pd.to_numeric(s.Value, errors="coerce")
        u = s.Units.astype(str)
        ft = np.select([u.eq("feet"), u.eq("meters"), u.eq("miles"), u.str.contains("multiplier")],
                       [v, v * 3.28, v * 5280, v * mult_ft], np.nan)
        restrictive = set(s.geoid[ft >= min_ft]) | set(d.geoid[d.Feature.isin(["Prohibitions", "Maximum Project Size"])])
        out[tech] = {g: (2 if g in restrictive else 1) for g in d.geoid.unique()}
    return out


def ordinance_level(tech, geoid, ords):
    k = "wind" if tech == "Wind" else "solar" if tech in ("Solar", "Solar+Storage") else None
    if k is None or not isinstance(geoid, str):
        return "none"
    return ["none", "ordinance", "restrictive"][ords[k].get(geoid, 0)]


# ---- substation crowding at filing -----------------------------------------------------------------
CROWD_MIN_CAP = 50   # MW floor on N-1 branch capacity (as on the page)


def crowding_at_filing(hist, n1):
    """Per located LBNL request: (MW of earlier requests at the same substation still active on its filing
    date + its own MW) / the substation's N-1 branch capacity. Requests without a withdrawal or online date
    get the regional median duration for their outcome; still-active requests count as active until now."""
    h = hist[hist.q_date.notna() & (hist.mw > 0) & (hist.node >= 0)].copy()
    span = (lambda end, st: (end - h.q_date).dt.days.where(h.q_status.eq(st)).groupby(h.region).median())
    wd_med, on_med = span(h.wd_date, "withdrawn"), span(h.on_date, "operational")
    imp = lambda med: h.q_date + pd.to_timedelta(h.region.map(med).fillna(med.median()), unit="D")  # noqa: E731
    end = h.wd_date.combine_first(h.on_date)
    end = end.mask(end.isna() & h.q_status.eq("withdrawn"), imp(wd_med))
    end = end.mask(end.isna() & h.q_status.eq("operational"), imp(on_med))
    end = end.fillna(pd.Timestamp("2100-01-01"))
    ahead = pd.Series(0.0, index=h.index)
    for _, g in h.groupby("node"):
        qd, en, mw = g.q_date.values, end[g.index].values, g.mw.values
        ahead[g.index] = ((qd[None, :] < qd[:, None]) & (en[None, :] > qd[:, None])) @ mw
    cap = h.node.map(n1).clip(lower=CROWD_MIN_CAP)
    return ((ahead + h.mw) / cap).reindex(hist.index)


def calibration(p, y):
    """Two-parameter logistic recalibration logit(P') = a + b logit(P); y may be fractional."""
    p = np.clip(np.asarray(p, float), 1e-4, 1 - 1e-4)
    a, b = logit_fit(np.column_stack([np.ones(len(p)), np.log(p / (1 - p))]), np.asarray(y, float), l2=0.0)
    return {"a": round(float(a), 4), "b": round(float(b), 4)}


def apply_cal(p, cal):
    p = np.clip(np.asarray(p, float), 1e-4, 1 - 1e-4)
    return 1 / (1 + np.exp(-(cal["a"] + cal["b"] * np.log(p / (1 - p)))))


def deciles(p, y):
    dec = pd.qcut(pd.Series(p).rank(method="first"), 10, labels=False).to_numpy()
    return [{"pred": round(float(p[dec == i].mean()), 3), "actual": round(float(y[dec == i].mean()), 3)} for i in range(10)]


# ---- fitting helpers -----------------------------------------------------------------------------
def fit_centered(d, y, feats, ref):
    """Logistic fit; returns intercept and per-level coefficients centred on the training mix."""
    X = design(d, feats, ref)
    w = logit_fit(X.values, y)
    beta = dict(zip(X.columns, w))
    a = beta.pop("intercept")
    coef = {}
    for f in feats:
        levels = d[f].astype(str)
        b = {lv: float(beta.get(f"{f}={lv}", 0.0)) for lv in levels.unique()}
        center = float(levels.map(b).mean())
        coef[f] = {lv: round(v - center, 4) for lv, v in b.items()}
        a += center
    return float(a), coef, X, w


def main():
    lb = read_lbnl_raw()
    d = features(lb)
    d["siblings"] = d.sibling_filings.astype(str)
    ords = ordinances()
    geoid = pd.to_numeric(lb.loc[d.index, "fips_code"], errors="coerce")
    d["geoid"] = geoid.map(lambda x: f"{int(x):05d}" if pd.notna(x) else None)
    d["ordinance"] = [ordinance_level(t, g, ords) for t, g in zip(d.tech, d.geoid)]
    d["stage"] = lb.loc[d.index, "IA_phase_clean"].map(STAGE_MAP).fillna("Early study")
    has_ia = (pd.to_datetime(lb.loc[d.index, "ia_date"], errors="coerce").notna()
              | lb.loc[d.index, "IA_phase_clean"].eq("IA Executed"))
    d["has_ia"] = has_ia.values

    stats = json.loads((PROCESSED / "queue_stats.json").read_text())["completion"]
    c = d[d.q_year.between(*COHORT) & d.status.isin(["operational", "withdrawn", "active", "suspended"])
          & (d.mw > 0)].copy()
    odds = [(stats.get(r) or stats["national"])[s] for r, s in zip(c.region, c.stage)]
    c["y"] = np.where(c.status.eq("operational"), 1.0, np.where(c.status.eq("withdrawn"), 0.0, odds))
    log(f"cohort {COHORT}: {len(c):,} requests ({c.status.isin(['active', 'suspended']).sum():,} active, counted "
        f"fractionally); mean outcome {c.y.mean():.3f}")

    # 1a. from application
    a0, coef0, X0, w0 = fit_centered(c, c.y.values, FEATS, REF)
    # 1b. after an interconnection agreement (resolved requests that signed one, plus active IA-executed)
    ci = c[c.has_ia | c.stage.eq("IA executed")]
    a1, coef1, _, _ = fit_centered(ci, ci.y.values, FEATS, REF)
    log(f"after-IA fit on {len(ci):,} requests; mean outcome {ci.y.mean():.3f}")

    # validation on resolved requests only: 5-fold CV and out-of-time (train <= 2014, test 2015-19)
    res = c.status.isin(["operational", "withdrawn"]).values
    yb = c.status.eq("operational").values
    Xv = X0.values
    folds = np.random.default_rng(3).integers(0, 5, len(c))
    s_cv = np.zeros(len(c))
    for k in range(5):
        w = logit_fit(Xv[folds != k], c.y.values[folds != k])
        s_cv[folds == k] = Xv[folds == k] @ w
    tr = c.q_year.le(2014).values
    w_t = logit_fit(Xv[tr], c.y.values[tr])
    te = ~tr & res
    p_te = 1 / (1 + np.exp(-(Xv[te] @ w_t)))
    p_all = 1 / (1 + np.exp(-(Xv @ w0)))
    dec = pd.qcut(pd.Series(p_all[res]), 10, labels=False, duplicates="drop").values
    validation = {
        "n": int(len(c)), "n_resolved": int(res.sum()), "n_active_fractional": int((~res).sum()),
        "auc_cv": round(auc(yb[res], s_cv[res]), 3), "auc_out_of_time": round(auc(yb[te], Xv[te] @ w_t), 3),
        "out_of_time_pred": round(float(p_te.mean()), 3), "out_of_time_actual": round(float(yb[te].mean()), 3),
        "decile_low": round(float(yb[res][dec == 0].mean()), 3), "decile_high": round(float(yb[res][dec == dec.max()].mean()), 3),
        "auc_region_only": round(auc(yb[res], c.region.map(c[res].groupby("region").y.mean()).values[res]), 3),
    }
    log(f"validation: {validation}")

    # 2. network cost from the developer's study
    cs = pd.read_parquet(INTERIM / "cost_projects.parquet")
    cs = cs[cs.status.isin(["Withdrawn", "Complete", "Operational"]) & cs.net_kw.notna() & (cs.net_kw >= 0)].copy()
    cs["tier"] = pd.cut(cs.net_kw, COST_BINS, labels=COST_LABELS).astype(str)
    cs["region"] = cs.region.astype(str)
    yc = cs.status.ne("Withdrawn").astype(float).to_numpy()
    Xc = design(cs, ["region", "tier"], {"region": "PJM", "tier": "<$10/kW"})
    wc = dict(zip(Xc.columns, logit_fit(Xc.values, yc)))
    tb = {t: wc.get(f"tier={t}", 0.0) for t in COST_LABELS}
    center = float(cs.tier.map(tb).mean())
    cost = {"bins": COST_BINS[1:-1], "labels": COST_LABELS, "beta": [round(tb[t] - center, 4) for t in COST_LABELS],
            "n": int(len(cs)), "built_share": [round(float(yc[cs.tier.eq(t).values].mean()), 3) for t in COST_LABELS],
            "n_tier": [int(cs.tier.eq(t).sum()) for t in COST_LABELS]}
    log(f"cost tiers (centred log-odds): {dict(zip(COST_LABELS, cost['beta']))}")

    # 3. permits: EIA-860M planned units, December 2021 -> current file
    def eia(path, sheet):
        x = pd.read_excel(path, sheet_name=sheet, header=2)
        x = x[pd.to_numeric(x["Plant ID"], errors="coerce").notna()]
        x["k"] = x["Plant ID"].astype(int).astype(str) + "|" + x["Generator ID"].astype(str).str.strip()
        return x
    cur = RAW / "eia860m" / sorted(p.name for p in (RAW / "eia860m").glob("*.xlsx"))[-1]
    old = eia(RAW / "eia860m_archive" / "december_generator2021.xlsx", "Planned")
    old = old[pd.to_numeric(old["Nameplate Capacity (MW)"], errors="coerce") >= 5]
    built_keys = set(eia(cur, "Operating").k) | set(eia(cur, "Retired").k)
    old["code"] = old.Status.astype(str).str.extract(r"\((\w+)\)")[0]
    old["built"] = old.k.isin(built_keys)
    pm = {}
    for code, label in PERMIT_CODES.items():
        g = old[old.code.eq(code)]
        pm[label] = {"n": int(len(g)), "built": round(float(g.built.mean()), 3)}
    lo = lambda p: np.log(p / (1 - p))  # noqa: E731
    base = lo(pm["Not started"]["built"])
    permits = {k: {**v, "beta": round(float(lo(v["built"]) - base), 4)} for k, v in pm.items()}
    log(f"permits: {permits}")

    # 4. regional reference: mean outcome of the 2015-19 cohort by region (shown as 'typical')
    recent = c[c.era.astype(str).eq(NOW_ERA)]
    typical = recent.groupby("region").y.mean().round(3).to_dict()

    # 5. similarity matching: every request filed 2000-2019 with everything the page can match on.
    # Outcome o = 1 built, 0 withdrawn; still-active requests count with their region x stage odds, so the
    # recent cohorts (whose resolved part is mostly early withdrawals) are not biased towards failure.
    cp = d[d.q_year.between(*COHORT) & d.status.isin(["operational", "withdrawn", "active", "suspended"])
           & (d.mw > 0)].copy()
    cp["o"] = np.where(cp.status.eq("operational"), 1.0, np.where(cp.status.eq("withdrawn"), 0.0,
                       [(stats.get(r) or stats["national"])[s] for r, s in zip(cp.region, cp.stage)]))
    cp["s"] = np.select([cp.status.eq("operational"), cp.status.eq("withdrawn")], [1, 0], 2)
    cp["ia"] = cp.has_ia | cp.stage.eq("IA executed")
    located = pd.read_parquet(INTERIM / "lbnl_located.parquet")
    cp = cp.join(located[["lon", "lat", "q_id"]])
    n1 = pd.read_parquet(PROCESSED / "buses.parquet", columns=["node", "branch_capacity_n1_mw"]) \
        .set_index("node").branch_capacity_n1_mw
    cp["crowd"] = crowding_at_filing(located, n1).reindex(cp.index)
    studies = pd.read_parquet(INTERIM / "cost_projects.parquet")
    studies = studies[studies.net_kw.notna() & (studies.net_kw >= 0)].sort_values("study_date") \
        .drop_duplicates(["region", "q_id"], keep="last")
    ckey = {(r, str(q)): v for r, q, v in zip(studies.region.astype(str), studies.q_id.astype(str), studies.net_kw)}
    cp["cost"] = [ckey.get((r, str(q)), np.nan) for r, q in zip(cp.region, cp.q_id)]
    cp["kv"] = cp.poi_kv
    cp["sib"] = cp.sibling_filings.astype(str).map({"none": 0, "1-2": 1, "3+": 2}).astype(float)
    sw = cp.tech.isin(["Solar", "Wind", "Solar+Storage"])
    cp["ord"] = np.where(sw, cp.ordinance.map({"none": 0, "ordinance": 1, "restrictive": 2}), -1).astype(float)
    cp["cty"] = pd.factorize(cp.geoid)[0]
    cp["day"] = (cp.q_date - pd.Timestamp("2000-01-01")).dt.days
    ia_d = pd.to_datetime(lb.loc[cp.index, "ia_date"], errors="coerce")
    cp["yrs"] = ((cp.on_date - cp.q_date).dt.days / 365.25).where(lambda s: s.between(0, 25))
    cp["iac"] = ((cp.on_date - ia_d).dt.days / 365.25).where(lambda s: s.between(0, 15))
    regions = sorted(c.region.unique())
    techs = sorted(c.tech.unique())
    H, y = sim.Table(cp, regions, techs), cp.o.to_numpy(float)
    near, p0 = sim.near_matrix(techs), float(y.mean())
    resolved = np.where(cp.s.to_numpy() < 2)[0]
    log(f"similarity database: {H.n:,} requests ({len(resolved):,} resolved), {cp.cost.notna().sum():,} with a study "
        f"cost, {cp.kv.notna().sum():,} with POI voltage, {cp.lat.notna().sum():,} located, {cp.crowd.notna().sum():,} "
        "with substation crowding at filing; tuning weights")
    # crowding at filing vs outcome (resolved requests), overall and by region, for claim C29
    rc = cp[cp.s < 2].assign(cbin=pd.cut(cp.crowd, CROWD_BINS, labels=CROWD_LABELS))
    crowd_tab = {"labels": CROWD_LABELS, "n": rc.groupby("cbin", observed=False).size().astype(int).tolist(),
                 "built": rc.groupby("cbin", observed=False).o.mean().round(3).fillna(0).tolist(),
                 "by_region": {r: [None if pd.isna(v) else round(float(v), 3) for v in
                                   g.groupby("cbin", observed=False).o.mean().reindex(CROWD_LABELS)]
                               for r, g in rc.groupby("region")},
                 "n_unknown": int(rc.crowd.isna().sum())}
    log(f"built share by crowding at filing: {dict(zip(CROWD_LABELS, crowd_tab['built']))}")
    # tuning takes ~10 min, so the chosen weights are cached; rerun with --tune after the data changes
    # A retune must be checked on the out-of-time AUC too (validation below): in Nov 2026 a fresh random search
    # matched the in-sample AUC but scored 0.633 out of time against 0.666 for the cached weights, so it was not adopted.
    cache = PROCESSED / "similarity_weights.json"
    if "--tune" in sys.argv or not cache.exists():
        w, k, auc_tune = sim.tune(H, y, near, p0, candidates=resolved, log=log)
        tw_note = "random search + coordinate refinement (similarity.tune)"
        cache.write_text(json.dumps({"weights": w, "k": int(k), "auc_tuning_sample": auc_tune, "note": tw_note}, indent=1))
    else:
        tw = json.loads(cache.read_text())
        w, k, auc_tune = tw["weights"], tw["k"], tw["auc_tuning_sample"]
        w = {f: float(w.get(f, 0.0)) for f in sim.FEATS}
        tw_note = tw.get("note", "random search + coordinate refinement (similarity.tune)")
        log(f"  using cached weights from {cache.name} (rerun with --tune to retune)")
    # K: the largest neighbour count within 0.01 AUC of the best. AUC barely moves with K, but with few
    # neighbours one project's score jumps when an input changes slightly (one neighbour swaps in or out).
    qk = np.sort(np.random.default_rng(1).choice(resolved, 3000, replace=False))
    pk = sim.score_queries(H, y, qk, [w], near, p0, ks=K_CHOICES)[0]
    auc_by_k = {kk: round(sim.auc(y[qk] >= 0.5, pk[kk]), 3) for kk in K_CHOICES}
    k = max(kk for kk, a in auc_by_k.items() if a >= max(auc_by_k.values()) - K_TOLERANCE)
    log(f"  AUC by K {auc_by_k} -> K = {k}")
    ks = (k,)
    # validation: queries are resolved requests (known outcome); the database is everything else
    yb = y >= 0.5
    yr_ = cp.q_year.to_numpy()
    every = np.arange(H.n)
    p_every = sim.score_queries(H, y, every, [w], near, p0, ks=ks)[0][k]
    p_all = p_every[resolved]
    p_nocrowd = sim.score_queries(H, y, resolved, [{**w, "crowd": 0.0}], near, p0, ks=ks)[0][k]
    old_i, new_i = np.where(yr_ <= 2014)[0], np.intersect1d(np.where(yr_ >= 2015)[0], resolved)
    p_oot, p_oot_nc = sim.score_queries(H, y, new_i, [w, {**w, "crowd": 0.0}], near, float(y[old_i].mean()),
                                        pool=old_i, ks=ks)
    p_oot, p_oot_nc = p_oot[k], p_oot_nc[k]
    # calibration: every past request, still-active ones at their stage odds (resolved-only validation sets
    # skew to early withdrawals in recent cohorts and would bias it down)
    cal0 = calibration(p_every, y)
    new_all = np.where(yr_ >= 2015)[0]
    p_oot_all = sim.score_queries(H, y, new_all, [w], near, float(y[old_i].mean()), pool=old_i, ks=ks)[0][k]
    cost_i = np.intersect1d(np.where(cp.cost.notna().to_numpy())[0], resolved)
    p_cost = sim.score_queries(H, y, cost_i, [w, {**w, "cost": 0.0}], near, p0, ks=ks)
    ia_all = np.where(cp.ia.to_numpy())[0]
    ia_i = np.intersect1d(ia_all, resolved)
    p0_ia = float(y[ia_all].mean())
    p_ia_every = sim.score_queries(H, y, ia_all, [w], near, p0_ia, pool=ia_all, ks=ks)[0][k]
    p_ia = p_ia_every[np.isin(ia_all, ia_i)]
    cal_ia = calibration(p_ia_every, y[ia_all])
    log(f"  calibration: from application {cal0}, after IA {cal_ia}")
    yr_res = y[resolved]
    dec = pd.qcut(pd.Series(p_all).rank(method="first"), 10, labels=False).to_numpy()
    sim_val = {
        "n": int(H.n), "n_resolved": int(len(resolved)), "n_active": int(H.n - len(resolved)), "k": int(k),
        "auc_by_k": {str(kk): a for kk, a in auc_by_k.items()},
        "auc": round(sim.auc(yb[resolved], p_all), 3), "auc_tuning_sample": round(auc_tune, 3),
        "auc_out_of_time": round(sim.auc(yb[new_i], p_oot), 3), "oot_pred": round(float(p_oot.mean()), 3),
        "oot_actual": round(float(y[new_i].mean()), 3),
        "decile_low": round(float(yr_res[dec == 0].mean()), 3), "decile_high": round(float(yr_res[dec == 9].mean()), 3),
        "calibration": [{"pred": round(float(p_all[dec == i].mean()), 3), "actual": round(float(yr_res[dec == i].mean()), 3)}
                        for i in range(10)],
        "n_cost": int(len(cost_i)), "auc_cost_with": round(sim.auc(yb[cost_i], p_cost[0][k]), 3),
        "auc_cost_without": round(sim.auc(yb[cost_i], p_cost[1][k]), 3),
        "n_ia": int(len(ia_i)), "auc_ia": round(sim.auc(yb[ia_i], p_ia), 3),
        "auc_logistic_cv": validation["auc_cv"],
        "n_crowd": int(cp.crowd.notna().sum()), "auc_no_crowd": round(sim.auc(yb[resolved], p_nocrowd), 3),
        "auc_oot_no_crowd": round(sim.auc(yb[new_i], p_oot_nc), 3),
        "weights_note": tw_note,
        "cal": cal0, "cal_ia": cal_ia,
        "calibration_all_raw": deciles(p_every, y), "calibration_all": deciles(apply_cal(p_every, cal0), y),
        "oot_all_n": int(len(new_all)), "oot_all_actual": round(float(y[new_all].mean()), 3),
        "oot_all_pred_raw": round(float(p_oot_all.mean()), 3),
        "oot_all_pred_cal": round(float(apply_cal(p_oot_all, cal0).mean()), 3),
        "mean_all_actual": round(float(y.mean()), 3), "mean_all_pred_raw": round(float(p_every.mean()), 3),
        "mean_all_pred_cal": round(float(apply_cal(p_every, cal0).mean()), 3),
    }
    typ = {"mw": round(float(cp.mw.median()), 0), "kv": round(float(cp.kv.median()), 0),
           "cost": round(float(cp.cost.median()), 1), "crowd": round(float(cp.crowd.median()), 2)}
    log(f"similarity: weights {w}, K={k}; validation {sim_val}")
    knn = {"feats": sim.FEATS, "weights": w, "k": int(k), "m": sim.SHRINK_M, "p0": round(p0, 4), "p0_ia": round(p0_ia, 4),
           "year_cap": sim.YEAR_CAP, "geo_km": sim.GEO_KM, "missing": sim.MISSING, "tech_near": sim.TECH_NEAR,
           "crowd_offset": sim.CROWD_OFFSET, "crowd_min_cap": CROWD_MIN_CAP, "cal": cal0, "cal_ia": cal_ia,
           "typical": typ, "validation": sim_val}

    rnd = lambda s, k: [None if pd.isna(v) else round(float(v), k) for v in s]  # noqa: E731
    txt = lambda s: [None if pd.isna(v) or not str(v).strip() else str(v).strip()[:48] for v in s]  # noqa: E731
    comps = {"regions": regions, "techs": techs,
             "rg": [regions.index(r) for r in cp.region], "t": [techs.index(t) for t in cp.tech],
             "mw": rnd(cp.mw, 1), "kv": rnd(cp.kv, 0), "y": cp.q_year.astype(int).tolist(),
             "s": cp.s.astype(int).tolist(), "o": rnd(cp.o, 3),
             "yr": rnd(cp.yrs, 1), "iac": rnd(cp.iac, 1), "lat": rnd(cp.lat, 2), "lon": rnd(cp.lon, 2),
             "sib": cp.sib.astype(int).tolist(), "ord": cp.ord.astype(int).tolist(), "ia": cp.ia.astype(int).tolist(),
             "cost": rnd(cp.cost, 1), "cr": rnd(cp.crowd, 2), "st": txt(lb.loc[cp.index, "state"]), "poi": txt(lb.loc[cp.index, "poi_name"]),
             "name": txt(lb.loc[cp.index, "project_name"])}

    # county ordinance lookup for the page, keyed like buses.json ("ST|County")
    cty = gpd.read_file(next((RAW / "census").glob("cb_*_us_county_500k.zip")), ignore_geometry=True)
    key = dict(zip(cty.GEOID, cty.STUSPS + "|" + cty.NAME))
    ord_out = {}
    for tech in ("solar", "wind"):
        for g, v in ords[tech].items():
            if g in key:
                ord_out.setdefault(key[g], [0, 0])[0 if tech == "solar" else 1] = v

    risk_meta = json.loads((PROCESSED / "risk_meta.json").read_text())
    score = {
        "now_era": NOW_ERA, "p_construction": P_CONSTRUCTION,
        "m0": {"a": round(a0, 4), "coef": coef0}, "m_ia": {"a": round(a1, 4), "coef": coef1},
        "size_bins": [20, 50, 100, 200, 500], "size_labels": ["<20 MW", "20-50 MW", "50-100 MW", "100-200 MW",
                                                              "200-500 MW", ">500 MW"],
        "kv_bins": [100, 150, 250, 400], "kv_labels": ["<100 kV", "100-150 kV", "230 kV", "345 kV", "500+ kV"],
        "cost": cost, "permits": permits, "priors": PRIORS, "typical": typical, "validation": validation, "knn": knn,
        "ordinance": ord_out, "cost_time_mult": risk_meta["tier_multiplier"],
        "cost_time_bins": [10, 50, 150],
    }
    (MAP_DATA / "score.json").write_text(json.dumps(score, separators=(",", ":"), allow_nan=False), encoding="utf-8")
    (MAP_DATA / "comps.json").write_text(json.dumps(comps, separators=(",", ":"), allow_nan=False), encoding="utf-8")
    (PROCESSED / "project_model.json").write_text(json.dumps(
        {**{k: score[k] for k in ("m0", "m_ia", "cost", "permits", "priors", "typical", "validation", "knn")},
         "n_after_ia": int(len(ci)), "n_comps": int(len(cp)), "crowding": crowd_tab,
         "n_ordinance_counties": {k: len(v) for k, v in ords.items()},
         "n_restrictive_counties": {k: sum(1 for x in v.values() if x == 2) for k, v in ords.items()}}, indent=1))
    log(f"saved score.json ({(MAP_DATA / 'score.json').stat().st_size / 1e3:.0f} kB), comps.json "
        f"({(MAP_DATA / 'comps.json').stat().st_size / 1e6:.2f} MB, {len(cp):,} projects)")
    for f in FEATS:
        print(f"{f:10s}", {k: v for k, v in sorted(coef0[f].items(), key=lambda kv: kv[1])})


if __name__ == "__main__":
    main()
