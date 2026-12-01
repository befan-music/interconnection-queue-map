"""Similarity matching ("comparable past projects") behind the project risk score.

A new project is compared with every interconnection request filed 2000-2019 that has since been
built or withdrawn. Its distance to each past project is a weighted sum of per-attribute distances,
each about 0 for "same" and 1 for "clearly different" (capped at 2):

    region      0 same ISO/region, 1 other
    tech        0 same, 0.5 related (solar / solar+storage, storage / solar+storage, wind / offshore
                wind, gas / coal-oil), 1 other
    size        |log2(MW ratio)|: 1 per doubling
    kv          |log2(POI voltage ratio)|, 0.5 when either is unknown
    geo         km between POIs / 250, 1 when either location is unknown
    year        |filing year - past filing year| / 10; new projects count as 2019 (newest cohort)
    sib         parallel filings (0 / 1-2 / 3+ requests in the same county and technology within
                60 days), difference in levels / 2
    ord         county siting ordinance for solar and wind (none / ordinance / restrictive), / 2
    cost        network-upgrade cost from the developer's study: |ln((a+5)/(b+5))| / ln 3;
                1 when the past project has no study on record; unused when the developer gives none
    crowd       substation crowding at filing: (MW of earlier requests still active at the same substation
                + own MW) / the substation's N-1 branch capacity; |log2((a+0.25)/(b+0.25))|,
                0.5 when either is unknown. Only uses what was known when the request was filed.

The K nearest past projects give the outcome:
    P(reach operation) = (built among the K nearest + M x base rate) / (K + M)
A two-parameter logistic recalibration (fitted on the leave-cluster-out predictions, with still-active
requests at their stage odds) maps that share onto observed outcomes.

Weights and K are tuned on the history itself: each past project is scored from all the others,
leaving out its own filing cluster (same county and technology within a year, so duplicate filings
of one project cannot vote for each other), and the weights with the best discrimination (AUC)
win. The page (map/index.html, function knnScore) computes the same distance; keep them in sync.
"""
import numpy as np

FEATS = ["region", "tech", "size", "kv", "geo", "year", "sib", "ord", "cost", "crowd"]
TECH_NEAR = [("Solar", "Solar+Storage"), ("Storage", "Solar+Storage"), ("Wind", "Offshore wind"), ("Gas", "Coal/oil")]
YEAR_CAP = 2019
GEO_KM = 250
CROWD_OFFSET = 0.25
MISSING = {"kv": 0.5, "geo": 1.0, "cost": 1.0, "crowd": 0.5}
SHRINK_M = 3
KS = (25, 50, 100)
CLUSTER_DAYS = 365
LN2, LN3 = np.log(2), np.log(3)


class Table:
    """Column arrays of past (or query) projects. df needs: region, tech, mw, kv, lat, lon, q_year,
    sib (0/1/2), ord (-1 n/a, 0/1/2), cost ($/kW or NaN), crowd (ratio or NaN), cty (int code, -1
    unknown), day (int)."""

    def __init__(self, df, regions, techs):
        self.n = len(df)
        self.rg = df.region.map({r: i for i, r in enumerate(regions)}).fillna(-1).to_numpy(int)
        self.t = df.tech.map({t: i for i, t in enumerate(techs)}).fillna(-1).to_numpy(int)
        self.lmw = np.log(df.mw.to_numpy(float))
        self.lkv = np.log(df.kv.to_numpy(float))
        self.lat, self.lon = df.lat.to_numpy(float), df.lon.to_numpy(float)
        self.yr = np.minimum(df.q_year.to_numpy(float), YEAR_CAP)
        self.sib, self.ord = df.sib.to_numpy(float), df.ord.to_numpy(float)
        self.lcost = np.log(df.cost.to_numpy(float) + 5)
        self.lcr = np.log(df.crowd.to_numpy(float) + CROWD_OFFSET)
        self.cty, self.day = df.cty.to_numpy(int), df.day.to_numpy(int)

    def take(self, idx):
        out = object.__new__(Table)
        for k, v in self.__dict__.items():
            out.__dict__[k] = v[idx] if isinstance(v, np.ndarray) else v
        out.n = len(idx)
        return out


def near_matrix(techs):
    m = np.ones((len(techs), len(techs)), np.float32)
    np.fill_diagonal(m, 0)
    for a, b in TECH_NEAR:
        if a in techs and b in techs:
            i, j = techs.index(a), techs.index(b)
            m[i, j] = m[j, i] = 0.5
    return m


def feature_dists(q, h, near):
    """Per-attribute distances, queries (rows) x past projects (columns)."""
    with np.errstate(invalid="ignore"):
        f = {"region": (q.rg[:, None] != h.rg[None, :]).astype(np.float32),
             "tech": near[q.t[:, None], h.t[None, :]]}
        f["size"] = np.minimum(2, np.abs(q.lmw[:, None] - h.lmw[None, :]) / LN2)
        kv = np.abs(q.lkv[:, None] - h.lkv[None, :]) / LN2
        f["kv"] = np.where(np.isnan(kv), MISSING["kv"], np.minimum(2, kv))
        dy = (q.lat[:, None] - h.lat[None, :]) * 111.0
        dx = (q.lon[:, None] - h.lon[None, :]) * 111.0 * np.cos(np.radians(q.lat))[:, None]
        km = np.hypot(dx, dy)
        f["geo"] = np.where(np.isnan(km), MISSING["geo"], np.minimum(2, km / GEO_KM))
        f["year"] = np.abs(q.yr[:, None] - h.yr[None, :]) / 10
        f["sib"] = np.abs(q.sib[:, None] - h.sib[None, :]) / 2
        both = (q.ord[:, None] >= 0) & (h.ord[None, :] >= 0)
        f["ord"] = np.where(both, np.abs(q.ord[:, None] - h.ord[None, :]) / 2, 0)
        c = np.abs(q.lcost[:, None] - h.lcost[None, :]) / LN3
        f["cost"] = np.where(~np.isnan(q.lcost)[:, None], np.where(np.isnan(c), MISSING["cost"], np.minimum(2, c)), 0)
        cr = np.abs(q.lcr[:, None] - h.lcr[None, :]) / LN2
        f["crowd"] = np.where(np.isnan(cr), MISSING["crowd"], np.minimum(2, cr))
    return {k: v.astype(np.float32) for k, v in f.items()}


def cluster_mask(q, h, q_idx=None):
    """True where a past project belongs to the query's own filing cluster (or is the query itself)."""
    m = ((q.cty[:, None] == h.cty[None, :]) & (q.cty[:, None] >= 0) & (q.t[:, None] == h.t[None, :])
         & (np.abs(q.day[:, None] - h.day[None, :]) <= CLUSTER_DAYS))
    if q_idx is not None:
        m[np.arange(len(q_idx)), q_idx] = True
    return m


def predict(fd, w, y, p0, exclude=None, ks=KS):
    """P(built) for each query and each K, from the K nearest past projects."""
    dist = sum(np.float32(w[f]) * fd[f] for f in FEATS if w[f])
    if exclude is not None:
        dist = np.where(exclude, np.inf, dist)
    kmax = max(ks)
    idx = np.argpartition(dist, kmax, axis=1)[:, :kmax]
    order = np.argsort(np.take_along_axis(dist, idx, 1), axis=1, kind="stable")
    cs = y[np.take_along_axis(idx, order, 1)].cumsum(1)
    return {k: (cs[:, k - 1] + SHRINK_M * p0) / (k + SHRINK_M) for k in ks}


def auc(y, s):
    order = np.argsort(s, kind="mergesort")
    ranks = np.empty(len(s))
    ranks[order] = np.arange(1, len(s) + 1)
    # average ranks over ties
    _, inv, cnt = np.unique(s, return_inverse=True, return_counts=True)
    sums = np.bincount(inv, ranks)
    ranks = (sums / cnt)[inv]
    n1 = y.sum()
    return float((ranks[y].sum() - n1 * (n1 + 1) / 2) / (n1 * (len(y) - n1)))


def score_queries(h, y, q_idx, weight_sets, near, p0, batch=250, pool=None, ks=KS):
    """Leave-cluster-out predictions for past projects q_idx under several weight sets."""
    out = [{k: np.zeros(len(q_idx)) for k in ks} for _ in weight_sets]
    hp = h if pool is None else h.take(pool)
    yp = y if pool is None else y[pool]
    pos = None if pool is None else {g: i for i, g in enumerate(pool)}
    for s in range(0, len(q_idx), batch):
        qi = q_idx[s:s + batch]
        q = h.take(qi)
        fd = feature_dists(q, hp, near)
        self_cols = qi if pool is None else np.array([pos.get(g, -1) for g in qi])
        ex = cluster_mask(q, hp)
        ok = self_cols >= 0
        ex[np.arange(len(qi))[ok], self_cols[ok]] = True
        for j, w in enumerate(weight_sets):
            p = predict(fd, w, yp, p0, ex, ks)
            for k in ks:
                out[j][k][s:s + batch] = p[k]
    return out


def tune(h, y, near, p0, candidates=None, n_query=3000, n_random=70, seed=5, log=print):
    """Random search over weights, then coordinate refinement; returns best (w, K, auc).
    Queries are drawn from `candidates` (past projects with a known outcome)."""
    rng = np.random.default_rng(seed)
    cand = np.arange(h.n) if candidates is None else np.asarray(candidates)
    q_idx = np.sort(rng.choice(cand, min(n_query, len(cand)), replace=False))
    yq = y[q_idx] >= 0.5
    grid = [0, 0.25, 0.5, 1, 2]
    sets = [dict.fromkeys(FEATS, 1.0)] + [{f: float(rng.choice(grid)) for f in FEATS} for _ in range(n_random)]

    def evaluate(ws):
        preds = score_queries(h, y, q_idx, ws, near, p0)
        return [max(((auc(yq, p[k]), k) for k in KS)) for p in preds]

    res = evaluate(sets)
    best_i = int(np.argmax([r[0] for r in res]))
    best_w, (best_auc, best_k) = sets[best_i], res[best_i]
    log(f"  random search: {len(sets)} weight sets, best AUC {best_auc:.3f} (K={best_k})")
    for _ in range(2):   # coordinate refinement: halve / double / zero one weight at a time
        cand = []
        for f in FEATS:
            for v in {best_w[f] * 0.5, best_w[f] * 2, 0.0, 1.0 if best_w[f] == 0 else best_w[f] * 1.5}:
                if v != best_w[f]:
                    cand.append({**best_w, f: float(v)})
        res = evaluate(cand)
        i = int(np.argmax([r[0] for r in res]))
        if res[i][0] <= best_auc + 1e-4:
            break
        best_w, (best_auc, best_k) = cand[i], res[i]
        log(f"  refined: AUC {best_auc:.3f} (K={best_k})")
    return best_w, best_k, best_auc
