"""Conditioning the EWMA decay factor on asset class: a walk-forward test against flat 0.94.

Pre-registration frozen in conditional_lambda/preregistration.json (sha256 in the sidecar)
BEFORE any run. DIAGNOSTIC: nothing here amends templates/volatility-estimator-policy.md.

The parent study (research/decay_sweep/) found the QLIKE-optimal lambda to be 0.92-0.94 on
every equity vehicle and 0.955-0.975 on the Treasury and gold vehicles. That split was read
off full-sample optima, so a map built from it and scored on the same data must win. This
asks what a class-conditional rule is worth when the value has to be chosen from history and
applied forward -- and whether any gain comes from knowing the asset class (A2) or merely from
re-estimating lambda at all (A4, the control that carries the study).

Stages: verify -> select -> loss -> sizing -> paired -> results (--stage all runs them in order).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))
import decay_sweep as DS  # noqa: E402  (ewma_var, the losses, md_table -- reused whole)
import sizing_estimator as SE  # noqa: E402  (the vol-target loop and its panels)
from frozen_rule_benchmark import load_rf  # noqa: E402

OUT = _HERE / "conditional_lambda"
PREREG = json.loads((OUT / "preregistration.json").read_text())
CLASSES: dict[str, list[str]] = PREREG["classes"]["assignment"]
CLASS_OF = {t: c for c, ts in CLASSES.items() for t in ts}
GRID = [0.85, 0.88, 0.90, 0.92, 0.93, 0.94, 0.95, 0.955, 0.96, 0.965, 0.97, 0.975, 0.98, 0.985, 0.99]
BASE_LAM = 0.94
WARM = DS.WARM
MIN_OBS = 500          # registered learnability threshold
HORIZONS = (1, 5, 21)
LOOP_VEHICLES = PREREG["panels"]["P1_1x"]["universe"] + list(PREREG["panels"]["P2_3x"]["pairs"].values())
BREADTH = PREREG["panels"]["P3_breadth"]["universe"]
ALL_VEHICLES = LOOP_VEHICLES + BREADTH
ARMS = ["A0", "A1", "A2", "A2loo", "A3", "A4", "A6"]


# ---------------------------------------------------------------- the time-varying estimator
def ewma_var_tv(r2: pd.Series, lam_sched: pd.Series, warm: int = WARM) -> pd.Series:
    """EWMA variance whose decay factor changes over time, the variance carried across the change.

    v_t = lam_t v_{t-1} + (1 - lam_t) r_t^2, seeded at v0 = mean of the first `warm` squared
    returns (the parent study's registered initialisation). Reproduces ewma_var() exactly when
    the schedule is constant -- asserted in stage_verify.
    """
    f = r2.dropna()
    if len(f) <= warm:
        return pd.Series(np.nan, index=r2.index)
    lam = lam_sched.reindex(f.index).ffill().bfill().to_numpy(dtype=float)
    x = f.to_numpy(dtype=float)
    v = np.empty(len(x))
    prev = float(x[:warm].mean())
    for i in range(len(x)):
        prev = lam[i] * prev + (1.0 - lam[i]) * x[i]
        v[i] = prev
    out = pd.Series(v, index=f.index).reindex(r2.index)
    out.iloc[:warm] = np.nan
    return out


def r2_of(px: pd.DataFrame) -> pd.Series:
    return np.log(px["C"]).diff() ** 2


# ---------------------------------------------------------------- the selector
def train_curves(r2: pd.Series, h: int = 1) -> pd.DataFrame:
    """Per-observation QLIKE differential against 0.94, one column per grid lambda.

    The training statistic is computed with a CONSTANT lambda over history, which is the
    question being asked of history ("which fixed lambda would have forecast best so far");
    the selected value is then applied forward through the time-varying recursion.
    """
    proxy = r2.rolling(h).sum().shift(-h)
    base_v = DS.ewma_var(r2, BASE_LAM)
    bl = DS.qlike_loss(proxy, h * base_v)
    cols = {}
    for lam in GRID:
        v = DS.ewma_var(r2, lam)
        cols[lam] = DS.qlike_loss(proxy, h * v) - bl
    return pd.DataFrame(cols).dropna()


def year_means(curve: pd.DataFrame) -> tuple[pd.DataFrame, pd.Series]:
    """Mean QLIKE differential per grid lambda over all history through each year end.

    Built from a cumulative sum rather than re-averaging a slice per year: the selector is
    called once per vehicle-year per arm and the naive form made the simulation controls
    intractable. Asserted against the naive form in stage_verify.
    """
    pos = np.arange(1, len(curve) + 1)
    last = pd.Series(np.arange(len(curve)), index=curve.index).groupby(curve.index.year).max()
    cs = curve.cumsum().iloc[last.to_numpy()]
    counts = pd.Series(pos[last.to_numpy()], index=last.index)
    cs.index = last.index
    return cs.div(counts, axis=0), counts


def pooled_pick(ym: dict[str, tuple[pd.DataFrame, pd.Series]], members: list[str], year: int) -> float:
    """The grid lambda minimising the mean QLIKE differential against 0.94, pooled over members.

    The differential is used rather than the level because QLIKE(c*proxy, c*f) = ln c +
    QLIKE(proxy, f): a change of scale adds a term identical for every arm, so differentials are
    scale-free and a 3x fund cannot dominate the pool. Asserted in stage_verify.
    """
    rows = []
    for t in members:
        m, cnt = ym.get(t, (None, None))
        if m is None or year not in m.index or cnt.loc[year] < MIN_OBS:
            continue
        rows.append(m.loc[year])
    if not rows:
        return BASE_LAM
    return float(pd.concat(rows, axis=1).mean(axis=1).idxmin())


def select_schedules(r2_by: dict[str, pd.Series], class_of: dict[str, str],
                     h: int = 1) -> tuple[dict[str, dict[str, pd.Series]], pd.DataFrame, dict]:
    """Build every arm's per-vehicle lambda schedule. Returns (schedules, selection log, oos starts).

    Used unchanged by the real run and by both simulation controls, so the controls test the
    selector that produces the results rather than a reimplementation of it.
    """
    curves = {t: train_curves(s, h) for t, s in r2_by.items()}
    vehicles = [t for t in r2_by if len(curves[t]) >= MIN_OBS]
    ym = {t: year_means(curves[t]) for t in vehicles}
    oos_start, by_class = {}, {}
    for t in vehicles:
        idx = curves[t].index
        first = idx[MIN_OBS - 1]
        oos_start[t] = pd.Timestamp(year=first.year + 1, month=1, day=1)
        by_class.setdefault(class_of[t], []).append(t)

    years = sorted({d.year for t in vehicles for d in curves[t].index})
    sched = {a: {} for a in ARMS}
    log = []
    last_year = max(years)
    full_class = {c: pooled_pick(ym, m, last_year) for c, m in by_class.items()}

    for t in vehicles:
        idx = curves[t].index
        cl = class_of[t]
        s = {a: pd.Series(BASE_LAM, index=idx, dtype=float) for a in ARMS}
        s["A1"][:] = full_class[cl]
        s["A6"][:] = 0.98 if cl == "equity" else BASE_LAM
        for y in years:
            if pd.Timestamp(year=y, month=1, day=1) < oos_start[t]:
                continue
            picks = {
                "A2": pooled_pick(ym, by_class[cl], y - 1),
                "A2loo": pooled_pick(ym, [v for v in by_class[cl] if v != t], y - 1),
                "A3": pooled_pick(ym, [t], y - 1),
                "A4": pooled_pick(ym, vehicles, y - 1),
            }
            mask = (idx >= pd.Timestamp(year=y, month=1, day=1)) & (idx <= pd.Timestamp(year=y, month=12, day=31))
            for a, lam in picks.items():
                s[a][mask] = lam
            log.append({"vehicle": t, "class": cl, "year": y, **picks,
                        "A1": full_class[cl], "A6": float(s["A6"].iloc[0])})
        for a in ARMS:
            sched[a][t] = s[a]
    return sched, pd.DataFrame(log), oos_start


# ---------------------------------------------------------------- losses on the common window
def dm_vs(losses: pd.DataFrame, base: str, h: int) -> list[dict]:
    """Diebold-Mariano against `base`, with identical arms reported as identical rather than tested.

    Several arms coincide by construction on some vehicles: A6 IS A0 outside the equity class,
    and a year in which the class pick equals the global pick makes A2 and A4 the same path. The
    loss differential is then exactly zero, and a test of it is 0/0 -- which is what made
    arch's MCS emit divide-by-zero warnings on the first run (2026-11-28). Such an arm gets
    t = NaN and a flag, never a fabricated statistic.
    """
    import statsmodels.api as sm
    T = len(losses)
    lags = max(h - 1, int(np.ceil(4 * (T / 100) ** (2 / 9))))
    rows = []
    for name in losses.columns:
        if name == base:
            continue
        d = (losses[name] - losses[base]).to_numpy()
        if not np.any(d):
            rows.append({"arm": name, "mean_diff": 0.0, "t": np.nan, "p": np.nan,
                         "nw_lags": lags, "n": T, "identical_to_base": True})
            continue
        fit = sm.OLS(d, np.ones(T)).fit(cov_type="HAC", cov_kwds={"maxlags": lags, "use_correction": True})
        rows.append({"arm": name, "mean_diff": float(d.mean()), "t": float(fit.tvalues[0]),
                     "p": float(fit.pvalues[0]), "nw_lags": lags, "n": T,
                     "identical_to_base": False})
    return rows


def dedup_columns(losses: pd.DataFrame) -> tuple[pd.DataFrame, dict[str, str]]:
    """Drop arms whose loss series is bit-identical to an earlier arm's, recording the collapse.

    A model confidence set over duplicate columns is degenerate: the differential has zero
    variance and the studentised statistic divides by zero. Deduplicating is the honest form --
    the duplicate is the same model, and the set it belongs to is the one its twin is in.
    """
    keep, alias = [], {}
    for c in losses.columns:
        twin = next((k for k in keep if losses[c].equals(losses[k])), None)
        if twin is None:
            keep.append(c)
        else:
            alias[c] = twin
    return losses[keep], alias


def oos_losses(r2: pd.Series, sched: dict[str, pd.Series], start: pd.Timestamp, h: int) -> pd.DataFrame:
    """Per-observation QLIKE for every arm on the common out-of-sample window."""
    proxy = r2.rolling(h).sum().shift(-h)
    cols = {}
    for a in ARMS:
        v = ewma_var_tv(r2, sched[a])
        f = h * v
        cols[a] = DS.qlike_loss(proxy, f)
    df = pd.DataFrame(cols).replace([np.inf, -np.inf], np.nan).dropna()
    return df.loc[start:]


# ---------------------------------------------------------------- verification
def sim_igarch(lam0: float, n: int, rng) -> pd.Series:
    v = np.empty(n)
    r = np.empty(n)
    v[0] = (0.20 ** 2) / 252
    for i in range(n):
        if i:
            v[i] = lam0 * v[i - 1] + (1 - lam0) * r[i - 1] ** 2
        r[i] = np.sqrt(v[i]) * rng.standard_normal()
    idx = pd.bdate_range("1998-01-01", periods=n)
    return pd.Series(r ** 2, index=idx)


def _control(groups: dict[str, float], seeds: int = 20) -> dict:
    """Run the real selector on simulated data whose decay factors are known."""
    recov, pooled = {g: [] for g in groups}, {"A0": [], "A2": [], "A4": []}
    for sd in range(seeds):
        rng = np.random.default_rng(20261128 + sd)
        r2_by, class_of = {}, {}
        for g, (lam0, k) in groups.items():
            for j in range(k):
                t = f"{g}{j}"
                r2_by[t] = sim_igarch(lam0, 5000, rng)
                class_of[t] = g
        sched, log, starts = select_schedules(r2_by, class_of)
        last = log["year"].max()
        for g, (lam0, _k) in groups.items():
            picks = log[(log["class"] == g) & (log["year"] == last)]["A2"]
            recov[g].append(float(picks.iloc[0]) if len(picks) else np.nan)
        tot = {a: [] for a in pooled}
        for t in r2_by:
            if t not in sched["A0"]:
                continue
            L = oos_losses(r2_by[t], {a: sched[a][t] for a in ARMS}, starts[t], 1)
            for a in tot:
                tot[a].append(float(L[a].mean()))
        for a in pooled:
            pooled[a].append(float(np.mean(tot[a])))
    gi = {g: GRID.index(min(GRID, key=lambda x: abs(x - groups[g][0]))) for g in groups}
    out = {"seeds": seeds,
           "median_pick": {g: float(np.nanmedian(recov[g])) for g in groups},
           "true_lambda": {g: groups[g][0] for g in groups},
           "pick_within_one_step": {g: bool(abs(GRID.index(min(GRID, key=lambda x: abs(x - np.nanmedian(recov[g]))))
                                                 - gi[g]) <= 1) for g in groups},
           "pooled_qlike": {a: float(np.mean(v)) for a, v in pooled.items()}}
    out["A2_beats_A0"] = bool(out["pooled_qlike"]["A2"] < out["pooled_qlike"]["A0"])
    out["A2_beats_A4"] = bool(out["pooled_qlike"]["A2"] < out["pooled_qlike"]["A4"])
    return out


def stage_verify() -> dict:
    res = {}
    rng = np.random.default_rng(7)
    r2 = pd.Series(np.abs(rng.standard_normal(2000)) ** 2 / 252,
                   index=pd.bdate_range("2000-01-01", periods=2000))

    # 1. the time-varying recursion reduces to the constant one
    const = pd.Series(0.94, index=r2.index)
    a, b = ewma_var_tv(r2, const).dropna(), DS.ewma_var(r2, 0.94).dropna()
    res["tv_equals_constant_maxabs"] = float((a - b).abs().max())
    assert res["tv_equals_constant_maxabs"] < 1e-12, res["tv_equals_constant_maxabs"]

    # 2. QLIKE differentials are scale-free -- the pooling rule's premise
    proxy = r2.rolling(1).sum().shift(-1)
    f1, f2 = DS.ewma_var(r2, 0.90), DS.ewma_var(r2, 0.97)
    ok = proxy.notna() & f1.notna() & f2.notna()
    d0 = (DS.qlike_loss(proxy[ok], f1[ok]) - DS.qlike_loss(proxy[ok], f2[ok])).mean()
    devs = []
    for c in (9.0, 0.25):
        dc = (DS.qlike_loss(c * proxy[ok], c * f1[ok]) - DS.qlike_loss(c * proxy[ok], c * f2[ok])).mean()
        devs.append(abs(dc - d0))
    res["qlike_diff_scale_invariance_maxdev"] = float(max(devs))
    assert res["qlike_diff_scale_invariance_maxdev"] < 1e-10, res["qlike_diff_scale_invariance_maxdev"]

    # 3. the cumulative year-end means equal the naive per-year averages
    cur = train_curves(r2)
    m, cnt = year_means(cur)
    devs = []
    for y in m.index:
        naive = cur.loc[: pd.Timestamp(year=int(y), month=12, day=31)].mean()
        devs.append(float((m.loc[y] - naive).abs().max()))
    res["year_means_vs_naive_maxdev"] = max(devs)
    assert res["year_means_vs_naive_maxdev"] < 1e-12, res["year_means_vs_naive_maxdev"]

    # 4. half-lives printed beside the grid
    res["half_life_days"] = {str(l): round(float(np.log(0.5) / np.log(l)), 1) for l in GRID}
    assert abs(res["half_life_days"]["0.94"] - 11.2) < 0.1
    assert abs(res["half_life_days"]["0.98"] - 34.3) < 0.1

    # 5. positive control: conditioning IS true
    print("  positive control (lambda0 0.90 x6 vs 0.98 x2) ...", flush=True)
    res["positive_control"] = _control({"fast": (0.90, 6), "slow": (0.98, 2)})
    # 6. negative control: no class structure at all
    print("  negative control (all lambda0 0.94) ...", flush=True)
    res["negative_control"] = _control({"g1": (0.94, 6), "g2": (0.94, 2)})

    pc, nc = res["positive_control"], res["negative_control"]
    res["gate"] = {
        "positive_recovers_both": all(pc["pick_within_one_step"].values()),
        "positive_A2_beats_A0": pc["A2_beats_A0"],
        "positive_A2_beats_A4": pc["A2_beats_A4"],
        "negative_no_manufactured_edge": abs(nc["pooled_qlike"]["A2"] - nc["pooled_qlike"]["A0"]) < 1e-3,
        "negative_picks_near_truth": all(nc["pick_within_one_step"].values()),
    }
    res["gate"]["PASS"] = all(res["gate"].values())
    (OUT / "verification.json").write_text(json.dumps(res, indent=2))
    print(json.dumps(res["gate"], indent=2))
    return res


# ---------------------------------------------------------------- stages
def _r2_all() -> dict[str, pd.Series]:
    return {t: r2_of(SE.load(t)) for t in ALL_VEHICLES}


def stage_select() -> None:
    r2_by = _r2_all()
    sched, log, starts = select_schedules(r2_by, CLASS_OF)
    log.insert(0, "oos_start", log["vehicle"].map(lambda t: starts[t].date()))
    log.to_csv(OUT / "selection.csv", index=False)
    pd.DataFrame([{"vehicle": t, "class": CLASS_OF[t], "oos_start": d.date(),
                   "n_obs": len(r2_by[t].dropna())} for t, d in starts.items()]
                 ).to_csv(OUT / "oos_windows.csv", index=False)
    print(f"wrote selection.csv ({len(log)} vehicle-years), oos_windows.csv ({len(starts)} vehicles)")


def stage_loss() -> None:
    r2_by = _r2_all()
    sched, _log, starts = select_schedules(r2_by, CLASS_OF)
    rows, dm_rows, mcs_rows = [], [], []
    for t in [v for v in ALL_VEHICLES if v in starts]:
        per_t = {a: sched[a][t] for a in ARMS}
        for h in HORIZONS:
            L = oos_losses(r2_by[t], per_t, starts[t], h)
            if len(L) < 250:
                print(f"  {t} h={h}: only {len(L)} obs, skipped", flush=True)
                continue
            for a in ARMS:
                rows.append({"vehicle": t, "class": CLASS_OF[t], "h": h, "arm": a,
                             "mean_qlike": float(L[a].mean()), "n": len(L),
                             "start": L.index[0].date(), "end": L.index[-1].date()})
            for d in dm_vs(L, "A0", h):
                dm_rows.append({"vehicle": t, "class": CLASS_OF[t], "h": h, **d})
            if h == 1:
                Ld, alias = dedup_columns(L)
                inc = list(DS.mcs_set(Ld))
                inc += [c for c, twin in alias.items() if twin in inc]
                mcs_rows.append({"vehicle": t, "class": CLASS_OF[t], "n_arms_distinct": Ld.shape[1],
                                 "n_included": len(inc), "argmin": str(L.mean().idxmin()),
                                 "included": " ".join(sorted(inc)),
                                 "collapsed": " ".join(f"{c}={twin}" for c, twin in alias.items())})
        print(f"  {t}: {starts[t].date()} .. done", flush=True)
    pd.DataFrame(rows).to_csv(OUT / "oos_loss.csv", index=False)
    pd.DataFrame(dm_rows).to_csv(OUT / "dm_oos.csv", index=False)
    pd.DataFrame(mcs_rows).to_csv(OUT / "mcs_oos.csv", index=False)
    print(f"wrote oos_loss.csv ({len(rows)}), dm_oos.csv ({len(dm_rows)}), mcs_oos.csv ({len(mcs_rows)})")


def sigma_sched_arm(sched_by_vehicle: dict[str, pd.Series]):
    """A sizing_estimator-shaped sigma callable that reads its lambda schedule per vehicle."""
    def f(px: pd.DataFrame) -> pd.Series:
        t = px.attrs.get("ticker", "")
        r2 = r2_of(px)
        s = sched_by_vehicle.get(t)
        if s is None:
            s = pd.Series(BASE_LAM, index=r2.index)
        return np.sqrt(ewma_var_tv(r2, s) * 252)
    return f


def stage_sizing(calibration: str) -> None:
    r2_by = _r2_all()
    sched, _log, _starts = select_schedules(r2_by, CLASS_OF)
    SE.load = DS._load_tagged
    SE.ESTIMATORS = {a: sigma_sched_arm(sched[a]) for a in ARMS}
    rf = load_rf()
    p1, p2 = PREREG["panels"]["P1_1x"], PREREG["panels"]["P2_3x"]
    items1, items2 = [(t, t) for t in p1["universe"]], list(p2["pairs"].items())
    df = pd.concat([SE.panel("P1_1x", items1, p1["sigma_target"], tuple(p1["band"]), p1["cap"], calibration, rf),
                    SE.panel("P2_3x", items2, p2["sigma_target"], tuple(p2["band"]), p2["cap"], calibration, rf)],
                   ignore_index=True)
    # the project protocol's weight-matched constant-scale control, this time registered before the run
    mean_w = df[(df.estimator == "A0") & (df.gate == "none")].set_index("vehicle")["MeanW"].to_dict()
    SE.ESTIMATORS = {"C0 constant scale": DS.constant_scale_arm(mean_w, p1["sigma_target"])}
    c1 = SE.panel("P1_1x", items1, p1["sigma_target"], tuple(p1["band"]), p1["cap"], calibration, rf)
    SE.ESTIMATORS = {"C0 constant scale": DS.constant_scale_arm(mean_w, p2["sigma_target"])}
    c2 = SE.panel("P2_3x", items2, p2["sigma_target"], tuple(p2["band"]), p2["cap"], calibration, rf)
    pd.concat([df, c1, c2], ignore_index=True).to_csv(OUT / "all_metrics.csv", index=False)
    stage_paired()


def stage_paired() -> None:
    df = pd.read_csv(OUT / "all_metrics.csv")
    rng = np.random.default_rng(20261128)
    rows = []
    for panel_name in ("P1_1x", "P2_3x"):
        sub = df[df.panel == panel_name]
        for est in [a for a in ARMS if a != "A0"]:
            med, lo, hi, wins, n = SE.paired(sub, est, "TrackRMSE63", rng, "none", base="A0")
            smed, slo, shi, _, _ = SE.paired(sub, est, "Sharpe", rng, "trend", base="A0")
            tsub = sub[sub.gate == "none"].pivot(index="vehicle", columns="estimator", values="Turnover/yr")
            rows.append({"panel": panel_name, "arm": est, "d_TrackRMSE63_median": med,
                         "ci_lo": lo, "ci_hi": hi, "tracking_wins": wins, "n_vehicles": n,
                         "d_Sharpe_median_trend": smed, "sharpe_ci_lo": slo, "sharpe_ci_hi": shi,
                         "turnover_ratio": float((tsub[est] / tsub["A0"]).median())})
    pd.DataFrame(rows).to_csv(OUT / "sizing_paired.csv", index=False)
    print(f"wrote sizing_paired.csv ({len(rows)} rows) from all_metrics.csv ({len(df)} rows)")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", choices=["verify", "select", "loss", "sizing", "paired", "results", "all"],
                    default="all")
    ap.add_argument("--calibration", choices=["rolling", "expanding"], default="rolling")
    args = ap.parse_args()
    print(f"conditional_lambda from {__file__}", flush=True)
    print(f"reusing {DS.__file__} and {SE.__file__}", flush=True)
    if args.stage in ("verify", "all"):
        v = stage_verify()
        if not v["gate"]["PASS"]:
            raise SystemExit("verification gate FAILED -- no real-data result is reported")
    if args.stage in ("select", "all"):
        stage_select()
    if args.stage in ("loss", "all"):
        stage_loss()
    if args.stage in ("sizing", "all"):
        stage_sizing(args.calibration)
    if args.stage == "paired":
        stage_paired()
    if args.stage in ("results", "all"):
        import conditional_lambda_results as R
        R.write()


if __name__ == "__main__":
    main()
