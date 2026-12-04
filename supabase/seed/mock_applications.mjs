// Mock applications for the atlas: 20 projects of every kind, saved into one account through the same RPC the
// page uses (save_application), as if that user had filled in step 1 and clicked the locations on the map.
//
//   node supabase/seed/mock_applications.mjs --dry-run   list what would be saved (no network)
//   node supabase/seed/mock_applications.mjs             log in (email + password asked, or ATLAS_EMAIL and
//                                                        ATLAS_PASSWORD) and save the 20 applications
//   node supabase/seed/mock_applications.mjs --delete    remove them from that account again
//
// Ids are fixed, so a second run updates the same 20 applications instead of adding more. Each location gets what
// the page gives a map click: the nearest modelled substation of 100 kV or more (nearestBus in map/index.html), the
// closest town as its label (nearestPlace) and the radius estimate from past requests (computeEstimate: nearby,
// projects). The model score, fit and $/kW stay empty, as for a location never compared in step 3. created_at is
// spread over the last seven weeks, so the account reads like applications filed one by one.
import fs from "node:fs";
import path from "node:path";
import crypto from "node:crypto";
import readline from "node:readline";
import { fileURLToPath, pathToFileURL } from "node:url";

const HERE = path.dirname(fileURLToPath(import.meta.url));
const DATA = path.join(HERE, "..", "..", "map", "data");
const load = (n) => JSON.parse(fs.readFileSync(path.join(DATA, `${n}.json`), "utf8"));

// the answers the form allows (map/index.html: TECHS, STAGES, SEGS)
const TECHS = ["Solar", "Wind", "Storage", "Solar+Storage", "Gas", "Offshore wind", "Other/hybrid", "Large load"];
const STAGES = ["Early study", "Late study", "IA signed", "Construction"];
const PERMITS = ["Not started", "Applied", "Approved"];
const OPPOSITION = ["None known", "Some concerns", "Organized / litigation"];
const OFFTAKE = ["None", "Negotiating", "Signed"];

// q: null = not in a queue, else [stage, in queue since, study cost $/kW or null]; ago: saved N days ago;
// sites: [lat, lon] in the order clicked; chosen: the selected location
const MOCK = [
  { name: "Lyon County Solar", tech: "Solar", mw: 200, target: 2028, svc: "NRIS", q: ["Late study", 2021, 140], permits: "Approved", opp: "Some concerns", offtake: "Negotiating", r: 15, ago: 49, sites: [[44.45, -95.80]] },
  { name: "Antelope Valley Solar", tech: "Solar", mw: 250, target: 2030, svc: "ERIS", q: null, permits: "Applied", opp: "None known", offtake: "Negotiating", r: 10, ago: 47, sites: [[34.87, -118.25], [35.05, -118.17]] },
  { name: "Rolling Plains Wind", tech: "Wind", mw: 300, target: 2029, svc: "ERIS", q: ["Early study", 2025, null], permits: "Applied", opp: "None known", offtake: "None", r: 25, ago: 45, sites: [[32.47, -100.41]] },
  { name: "Sonoran Grid Battery", tech: "Storage", mw: 100, target: 2028, svc: "ERIS", q: null, permits: "Not started", opp: "None known", offtake: "Negotiating", r: 10, ago: 43, sites: [[33.37, -112.58], [33.33, -112.76]], chosen: 1 },
  { name: "Desert Lark Solar + Storage", tech: "Solar+Storage", mw: 400, target: 2029, svc: "NRIS", q: ["Late study", 2023, 85], permits: "Approved", opp: "None known", offtake: "Signed", r: 15, ago: 41, sites: [[36.30, -114.95]] },
  { name: "Loudoun DC Campus", tech: "Large load", mw: 300, target: 2028, r: 15, ago: 39, sites: [[39.03, -77.49], [39.11, -77.56], [38.47, -78.00]], chosen: 2 },
  { name: "New Albany AI Campus", tech: "Large load", mw: 500, target: 2029, r: 20, ago: 37, sites: [[40.08, -82.80], [39.95, -82.48]] },
  { name: "Keystone Ridge Combined Cycle", tech: "Gas", mw: 450, target: 2030, svc: "NRIS", q: ["Early study", 2024, 40], permits: "Applied", opp: "Some concerns", offtake: "None", r: 10, ago: 35, sites: [[41.45, -75.60]] },
  { name: "Narragansett Offshore Wind", tech: "Offshore wind", mw: 800, target: 2031, svc: "NRIS", q: ["IA signed", 2019, 120], permits: "Approved", opp: "Organized / litigation", offtake: "Signed", r: 10, ago: 33, sites: [[41.71, -71.19]] },
  { name: "Sangamon Fields Solar", tech: "Solar", mw: 150, target: 2029, svc: "ERIS", q: ["Early study", 2024, 60], permits: "Applied", opp: "None known", offtake: "Negotiating", r: 10, ago: 30, sites: [[39.72, -89.55]] },
  { name: "Kossuth Wind", tech: "Wind", mw: 200, target: 2030, svc: "NRIS", q: null, permits: "Not started", opp: "Some concerns", offtake: "None", r: 20, ago: 28, sites: [[43.15, -94.23], [43.40, -94.50]] },
  { name: "Long Island Peak Storage", tech: "Storage", mw: 200, target: 2028, svc: "ERIS", q: ["Early study", 2025, null], permits: "Applied", opp: "Some concerns", offtake: "Negotiating", r: 10, ago: 26, sites: [[40.81, -73.06], [40.77, -73.30]] },
  { name: "Ocmulgee Solar", tech: "Solar", mw: 120, target: 2029, svc: "ERIS", q: null, permits: "Not started", opp: "None known", offtake: "None", r: 10, ago: 24, sites: [[32.43, -83.73]] },
  { name: "Cherokee Strip Solar + Storage", tech: "Solar+Storage", mw: 250, target: 2028, svc: "NRIS", q: ["Late study", 2022, 95], permits: "Approved", opp: "None known", offtake: "Signed", r: 15, ago: 21, sites: [[36.40, -97.88]] },
  { name: "Salton Geothermal", tech: "Other/hybrid", mw: 80, target: 2031, svc: "ERIS", q: null, permits: "Applied", opp: "None known", offtake: "Negotiating", r: 10, ago: 19, sites: [[33.16, -115.62]] },
  { name: "Brazoria Battery", tech: "Storage", mw: 50, target: 2027, svc: "ERIS", q: ["Construction", 2022, null], permits: "Approved", opp: "None known", offtake: "Signed", r: 5, ago: 16, sites: [[29.17, -95.43]] },
  { name: "Abilene AI Campus", tech: "Large load", mw: 150, target: 2028, r: 10, ago: 13, sites: [[32.45, -99.73], [32.29, -99.60]] },
  { name: "Johnston County Solar", tech: "Solar", mw: 75, target: 2029, svc: "ERIS", q: null, permits: "Applied", opp: "Some concerns", offtake: "None", r: 10, ago: 10, sites: [[35.52, -78.35]] },
  { name: "Carbon Ridge Wind", tech: "Wind", mw: 150, target: 2030, svc: "ERIS", q: ["Early study", 2025, null], permits: "Not started", opp: "Some concerns", offtake: "None", r: 25, ago: 6, sites: [[41.80, -106.25]] },
  { name: "Valley Peaker Storage", tech: "Storage", mw: 60, target: 2028, svc: "ERIS", q: null, permits: "Not started", opp: "None known", offtake: "None", r: 10, ago: 2, sites: [[36.73, -119.79], [36.01, -119.96], [37.06, -120.85]], chosen: 1 },
];

// fixed ids: the same applications on every run
function fixedUuid(key) {
  const h = crypto.createHash("sha256").update(`atlas-mock:${key}`).digest("hex").split("");
  h[12] = "4"; h[16] = "89ab"[parseInt(h[16], 16) & 3];
  const s = h.join("");
  return `${s.slice(0, 8)}-${s.slice(8, 12)}-${s.slice(12, 16)}-${s.slice(16, 20)}-${s.slice(20, 32)}`;
}

// ---- what the page computes for a clicked location (map/index.html, same names) ----
const MI_KM = 1.609344;
const r3 = (v) => (v == null || Number.isNaN(v) ? null : Math.round(v * 1000) / 1000);
function kmBetween(la1, lo1, la2, lo2) {
  const r = Math.PI / 180, a = Math.sin((la2 - la1) * r / 2) ** 2 + Math.cos(la1 * r) * Math.cos(la2 * r) * Math.sin((lo2 - lo1) * r / 2) ** 2;
  return 12742 * Math.asin(Math.min(1, Math.sqrt(a)));
}
function nearestBus(D, lat, lon) {
  const B = D.buses, R = D.risk, cos = Math.cos(lat * Math.PI / 180);
  let best = -1, bd = Infinity;
  for (let i = 0; i < B.id.length; i++) {
    if (!R.net[i] || (B.kv[i] || 0) < 100) continue;
    const d = Math.hypot((B.lat[i] - lat) * 111, (B.lon[i] - lon) * 111 * cos) + (B.type[i] === 0 ? 0 : 10);
    if (d < bd) { bd = d; best = i; }
  }
  return best < 0 ? null : { i: best, km: Math.hypot((B.lat[best] - lat) * 111, (B.lon[best] - lon) * 111 * cos) };
}
function nearestPlace(D, lat, lon) {
  const P = D.places;
  let best = -1, bd = Infinity;
  for (let k = 0; k < P.n.length; k++) {
    if (P.k[k]) continue;
    const d = kmBetween(lat, lon, P.la[k], P.lo[k]);
    if (d < bd) { bd = d; best = k; }
  }
  return best < 0 ? "" : `${P.n[best]}, ${P.s[best]}`;
}
function regionRate(D, name) {
  const C = D.comps, r = C.regions.indexOf(name);
  let s = 0, n = 0;
  for (let k = 0; k < C.o.length; k++) if (C.rg[k] === r) { s += C.o[k]; n++; }
  return n ? s / n : D.score.knn.p0;
}
function estimate(D, lat, lon, bus, radius) {   // computeEstimate: P and n only
  const C = D.comps, used = [];
  let near = null;
  for (let k = 0; k < C.y.length; k++) {
    if (C.lat[k] == null) continue;
    const d = kmBetween(lat, lon, C.lat[k], C.lon[k]) / MI_KM;
    if (d <= radius) used.push(k);
    if (!near || d < near.d) near = { k, d };
  }
  if (!used.length && near) used.push(near.k);
  const p0 = regionRate(D, D.risk.regions[D.risk.rg[bus]]), M = D.score.knn.m;
  const sum = used.reduce((s, k) => s + C.o[k], 0);
  return { P: (sum + M * p0) / (used.length + M), n: used.length };
}

export function loadData() {
  const D = {};
  for (const n of ["buses", "risk", "comps", "score", "places", "meta"]) D[n] = load(n);
  return D;
}

// one application in the shape appFromState() sends, with the page's rules for hidden fields
export function buildApps(D = loadData()) {
  return MOCK.map((a, k) => {
    const isLoad = a.tech === "Large load", inq = !isLoad && !!a.q;
    const bad = [!TECHS.includes(a.tech) && "tech", inq && !STAGES.includes(a.q[0]) && "stage",
      !isLoad && !PERMITS.includes(a.permits) && "permits", !isLoad && !OPPOSITION.includes(a.opp) && "opposition",
      !isLoad && !OFFTAKE.includes(a.offtake) && "offtake", a.sites.length > 8 && "sites"].filter(Boolean);
    if (bad.length) throw new Error(`${a.name}: not an answer the form allows: ${bad.join(", ")}`);
    const chosen = a.chosen ?? 0;
    const sites = a.sites.map(([lat, lon], j) => {
      const nb = nearestBus(D, lat, lon); if (!nb) throw new Error(`${a.name}: no substation near ${lat}, ${lon}`);
      const e = estimate(D, lat, lon, nb.i, a.r);
      return { id: fixedUuid(`${k}:site:${j}`), label: nearestPlace(D, lat, lon), lat, lon, bus_node: D.buses.id[nb.i],
        chosen: j === chosen,
        estimate: { nearby: r3(e.P), projects: e.n, model: null, fit: null, cost_kw: null, radius_mi: a.r, data: D.meta.built },
        _sub: `${D.buses.name[nb.i]} ${D.buses.kvl[nb.i]} kV, ${nb.km.toFixed(1)} km` };
    });
    return {
      id: fixedUuid(`${k}:app`), name: a.name, tech: a.tech, mw: a.mw, target_year: a.target,
      service: isLoad ? "ERIS" : a.svc, in_queue: inq, stage: inq ? a.q[0] : "Not filed yet",
      queue_year: inq ? a.q[1] : null, study_cost_kw: inq ? a.q[2] : null,
      permits: isLoad ? "Not started" : a.permits, opposition: isLoad ? "None known" : a.opp, offtake: isLoad ? "None" : a.offtake,
      radius_mi: a.r, sites, _ago: a.ago,
    };
  });
}
// the payload without the helper fields (_sub, _ago)
export const payload = (a) => JSON.parse(JSON.stringify(a, (k, v) => (k.startsWith("_") ? undefined : v)));
export const createdAt = (a, now = Date.now()) => new Date(now - a._ago * 864e5 - 3600e3 * (2 + (a._ago % 7))).toISOString();

// ---- talking to Supabase as the signed-in user (REST, like supabase-js) ----
async function signIn(cfg, email, password) {
  const r = await fetch(`${cfg.url}/auth/v1/token?grant_type=password`, {
    method: "POST", headers: { apikey: cfg.anon_key, "Content-Type": "application/json" }, body: JSON.stringify({ email, password }) });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(j.error_description || j.msg || j.message || `log in failed (${r.status})`);
  return j;
}
async function rest(cfg, token, method, p, body, minimal = false) {
  const r = await fetch(`${cfg.url}/rest/v1/${p}`, {
    method, body: body == null ? undefined : JSON.stringify(body),
    headers: { apikey: cfg.anon_key, Authorization: `Bearer ${token}`, "Content-Type": "application/json", ...(minimal ? { Prefer: "return=minimal" } : {}) } });
  const t = await r.text();
  if (!r.ok) throw new Error(`${method} ${p}: ${r.status} ${t}`);
  return t ? JSON.parse(t) : null;
}
function ask(q, hidden = false) {
  return new Promise((res) => {
    const rl = readline.createInterface({ input: process.stdin, output: process.stdout, terminal: true });
    rl.question(q, (a) => { rl.close(); if (hidden) process.stdout.write("\n"); res(a.trim()); });
    if (hidden) rl._writeToOutput = () => {};   // do not echo the password
  });
}

async function main() {
  const args = new Set(process.argv.slice(2));
  const apps = buildApps();
  if (args.has("--dry-run")) {
    apps.forEach((a, k) => {
      console.log(`${String(k + 1).padStart(2)}. ${a.name} · ${a.tech} ${a.mw} MW · ${a.stage}${a.in_queue ? ` since ${a.queue_year}` : ""} · ${a.radius_mi} mi · saved ${a._ago} days ago`);
      a.sites.forEach((s) => console.log(`      ${s.chosen ? "*" : " "} ${s.label} → ${s._sub} · nearby ${Math.round(100 * s.estimate.nearby)}% from ${s.estimate.projects} past requests`));
    });
    if (args.has("--json")) console.log(JSON.stringify(apps.map(payload), null, 1));
    return;
  }
  const cfg = load("cloud");
  const email = process.env.ATLAS_EMAIL || await ask("Atlas account email: ");
  const password = process.env.ATLAS_PASSWORD || await ask("Password (not shown): ", true);
  const s = await signIn(cfg, email, password), token = s.access_token;
  const del = args.has("--delete");
  console.log(`Logged in as ${s.user?.email}.`);
  if (!args.has("--yes")) {
    const ok = await ask(`${del ? "Delete" : "Save"} the ${apps.length} mock applications ${del ? "from" : "to"} this account? [y/N] `);
    if (!/^y(es)?$/i.test(ok)) { console.log("Nothing changed."); return; }
  }
  if (del) {
    for (const a of apps) await rest(cfg, token, "POST", "rpc/delete_application", { p_id: a.id });
    console.log(`Deleted ${apps.length} mock applications.`);
    return;
  }
  // oldest first, so "My applications" (newest on top) lists them in the order they were filed
  const now = Date.now();
  for (const a of [...apps].sort((x, y) => y._ago - x._ago)) {
    await rest(cfg, token, "POST", "rpc/save_application", { p: payload(a) });
    const at = createdAt(a, now);
    await rest(cfg, token, "PATCH", `applications?id=eq.${a.id}`, { created_at: at }, true);
    await rest(cfg, token, "PATCH", `application_sites?application_id=eq.${a.id}`, { created_at: at }, true);
    console.log(`  saved  ${a.name} (${a.sites.length} location${a.sites.length > 1 ? "s" : ""})`);
  }
  const list = await rest(cfg, token, "POST", "rpc/list_applications", {});
  const ids = new Set(apps.map((a) => a.id));
  console.log(`Done: ${list.filter((r) => ids.has(r.id)).length} of ${apps.length} mock applications in the account (${list.length} applications in all).`);
}

if (import.meta.url === pathToFileURL(process.argv[1]).href) {
  main().catch((err) => { console.error(`Failed: ${err.message}`); process.exit(1); });
}
