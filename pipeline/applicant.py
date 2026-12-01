"""Rules and assumptions behind the applicant tools on the map (cash at risk, all-in cost, large load).

Exported into map/data/meta.json ("applicant") so the page and claims.py (C31, C32) use the same numbers.

ORDER_2023: deposits and withdrawal penalties of FERC Order No. 2023's pro forma Large Generator
Interconnection Procedures (LGIP), from law-firm summaries of the order (sources below), not the
tariff text. ISOs and utilities file their own compliance tariffs, whose amounts and timing differ;
ERCOT is not FERC-jurisdictional and is left out.
  - application fee: $5,000, nonrefundable
  - study deposit by size: $35,000 + $1,000/MW below 80 MW, $150,000 for 80-200 MW, $250,000 above
  - commercial readiness deposit: 2x the study deposit with the cluster request, then topped up to
    5% / 10% / 20% of the assigned network-upgrade cost at cluster restudy / facilities study / LGIA
  - withdrawal penalty: 2x study costs during the cluster study (study costs taken as the study
    deposit), then 5% / 10% / 20% of network-upgrade cost; waived if the withdrawal does not affect
    other requests, or if assigned network-upgrade costs rose 25% or more in the latest cluster
    study report (100% or more in the facilities study)
  - site control: 90% with the request, 100% at the facilities study agreement and at the LGIA
GEN_TIE: line from the project to the substation, priced with MISO's new-line cost per mile at the
  substation voltage (C23) x straight-line distance x ROUTE_FACTOR (assumption: lines rarely run straight).
LOAD_SIGMA: log-normal error on modelled load headroom, as for generation (risk_model.MODEL_SIGMA).
"""

ORDER_2023 = {
    "application_fee": 5000,
    # [upper MW bound (None = no bound), fixed $, $ per MW]
    "study_deposit": [[80, 35000, 1000], [200, 150000, 0], [None, 250000, 0]],
    "gates": [
        {"key": "cluster", "name": "Cluster study", "deposit_x_study": 2, "deposit_nu": 0.0,
         "penalty_x_study": 2, "penalty_nu": 0.0},
        {"key": "restudy", "name": "Cluster restudy", "deposit_x_study": 2, "deposit_nu": 0.05,
         "penalty_x_study": 0, "penalty_nu": 0.05},
        {"key": "facilities", "name": "Facilities study", "deposit_x_study": 2, "deposit_nu": 0.10,
         "penalty_x_study": 0, "penalty_nu": 0.10},
        {"key": "lgia", "name": "Agreement (LGIA)", "deposit_x_study": 2, "deposit_nu": 0.20,
         "penalty_x_study": 0, "penalty_nu": 0.20},
    ],
    "exempt_increase": {"cluster": 0.25, "facilities": 1.0},
    "site_control": {"request": 0.9, "facilities": 1.0},
    "not_covered": ["ERCOT"],
    "sources": [
        {"name": "Orrick: FERC Finalizes Rule Adopting Interconnection Reforms (Aug 2023)",
         "url": "https://www.orrick.com/en/Insights/2023/08/FERC-Finalizes-Rule-Adopting-Interconnection-Reforms"},
        {"name": "K&L Gates: Order No. 2023 Interconnection Reform is Finally Here (Sep 2023)",
         "url": "https://www.klgates.com/Order-No-2023-Interconnection-Reform-is-Finally-Here-9-7-2023"},
        {"name": "Troutman Pepper: Summary of FERC Order No. 2023-A (Mar 2024)",
         "url": "https://www.troutman.com/a/web/4fAdf3kXy7EZk5NHfJEbyS/troutman_pepper_summary_of_ferc_order_no_2023-a_on_generator_interconnections_-_march_2024.pdf"},
        {"name": "Day Pitney: Order No. 2023 Requires Major Reforms to Generator Interconnection (Aug 2023)",
         "url": "https://www.daypitney.com/insights/publications/2023/08/11-order-no-2023-requires-major-reforms-to-generator-interconnection"},
    ],
}
GEN_TIE_ROUTE_FACTOR = 1.2
LOAD_SIGMA = 0.5


def study_deposit(mw):
    for top, fixed, per_mw in ORDER_2023["study_deposit"]:
        if top is None or mw < top:
            return fixed + per_mw * mw
    return ORDER_2023["study_deposit"][-1][1]


def gates(mw, nu_usd):
    """Deposit held and withdrawal penalty at each gate for a project of mw MW and nu_usd of network upgrades."""
    d = study_deposit(mw)
    out = []
    for g in ORDER_2023["gates"]:
        held = d + max(g["deposit_x_study"] * d, g["deposit_nu"] * nu_usd)
        pen = max(g["penalty_x_study"] * d, g["penalty_nu"] * nu_usd)
        out.append({"gate": g["name"], "held": held, "penalty": min(pen, held)})
    return out


def export():
    return {"order2023": ORDER_2023, "gen_tie_route_factor": GEN_TIE_ROUTE_FACTOR, "load_sigma": LOAD_SIGMA}
