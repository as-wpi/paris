"""The EWMA decay factor itself: a lambda sweep inside the vol-target loop and under a
consistent forecast loss.

Pre-registration: research/decay_sweep/preregistration.json, FROZEN 2026-11-28 before any run,
sha256 in preregistration.sha256. Registered as a DIAGNOSTIC study: nothing here amends the
volatility-estimator policy.

    ~/.venvs/rtl-workspace/bin/python research/decay_sweep.py --stage verify
    ~/.venvs/rtl-workspace/bin/python research/decay_sweep.py --stage loss
    ~/.venvs/rtl-workspace/bin/python research/decay_sweep.py --stage sizing --calibration rolling

The vol-target loop, its metrics and the panel construction are NOT re-implemented here: this
module replaces sizing_estimator.ESTIMATORS with its own arms and calls that module's own
`panel`, so the fourth head-to-head runs through exactly the code the first three ran through.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.signal import lfilter

_HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(_HERE))
import sizing_estimator as SE  # noqa: E402  (the loop, the metrics and the panels, reused whole)
from frozen_rule_benchmark import load_rf  # noqa: E402

OUT = _HERE / "decay_sweep"
PREREG = json.loads((OUT / "preregistration.json").read_text())
ARMS = {k: v["lambda"] for k, v in PREREG["arms"].items()}
INCUMBENT = "L0.94"
WARM = 60
HORIZONS = (1, 5, 21)
ERAS = {"2007-07..2009-12": ("2007-07-01", "2009-12-31"), "2010..2019": ("2010-01-01", "2019-12-31"),
        "2020..2021": ("2020-01-01", "2021-12-31"), "2022..2026-11": ("2022-01-01", "2026-11-27")}


# ---------------------------------------------------------------- the estimator under test
def ewma_var(r2: pd.Series | np.ndarray, lam: float, warm: int = WARM, seed: bool = True) -> pd.Series:
    """EWMA variance of squared returns.

    `seed=True` is the registered initialisation: v0 is the mean of the first `warm` squared
    returns, so the initial condition does not decay at a rate set by the parameter under test.
    `seed=False` reproduces the incumbent's own pandas `ewm(adjust=False)`, whose recursion
    starts at r_1^2 — kept as the comparability arm, not as a candidate.
    """
    s = pd.Series(r2)
    if not seed:
        v = s.ewm(alpha=1 - lam, adjust=False).mean()
    else:
        # lfilter has no NaN handling and one NaN poisons the whole recursion, where pandas' ewm
        # skips it: a squared-return series starts with a NaN from .diff(), so filter the finite
        # values and reindex. Found by the sizing stage dying on an all-NaN sigma, 2026-11-28.
        f = s.dropna()
        v0 = float(f.iloc[:warm].mean())
        out = lfilter([1.0 - lam], [1.0, -lam], f.to_numpy(dtype=float), zi=[lam * v0])[0]
        v = pd.Series(out, index=f.index).reindex(s.index)
    v.iloc[:warm] = np.nan
    return v


def sigma_arm(lam: float, seed: bool = True):
    """An annualised-sigma callable with sizing_estimator's own signature (OHLC frame in)."""
    def f(px: pd.DataFrame) -> pd.Series:
        r2 = np.log(px["C"]).diff() ** 2
        return np.sqrt(ewma_var(r2, lam, seed=seed) * 252)
    return f


def arm_table(warm: int = WARM) -> dict:
    arms = {k: sigma_arm(lam) for k, lam in ARMS.items()}
    arms[f"{INCUMBENT}-asis"] = sigma_arm(ARMS[INCUMBENT], seed=False)
    return arms


# ---------------------------------------------------------------- losses (Patton 2011)
# hand-rolled: exception 1, neither paris nor empyrical nor arch provides a volatility-forecast
# loss function; checked with `metric-lookup qlike` on 2026-11-28. Validated against the
# analytical minimum (both losses are minimised at f = proxy) and by the known-answer run.
def mse_loss(proxy: np.ndarray, f: np.ndarray) -> np.ndarray:
    return (proxy - f) ** 2


def qlike_loss(proxy: np.ndarray, f: np.ndarray) -> np.ndarray:
    """ln(f) + proxy/f: Patton's QLIKE up to a term in the proxy alone.

    That term is the same for every arm, so it cancels from every loss DIFFERENCE, which is what
    the Diebold-Mariano test and the model confidence set consume. This form is also finite on a
    day whose return is exactly zero, where the centred form proxy/f - ln(proxy/f) - 1 diverges.
    """
    return np.log(f) + proxy / f


def qlike_centred(proxy: np.ndarray, f: np.ndarray) -> np.ndarray:
    ratio = proxy / f
    with np.errstate(divide="ignore"):
        return ratio - np.log(ratio) - 1.0


def losses_for(px: pd.DataFrame, h: int, seed: bool = True) -> tuple[pd.DataFrame, pd.DataFrame, int]:
    """Per-observation QLIKE and MSE for every arm at horizon h, aligned on the forecast date."""
    r = np.log(px["C"]).diff().dropna()
    r2 = r ** 2
    proxy = r2.rolling(h).sum().shift(-h)          # the h days AFTER the forecast date
    ql, ms = {}, {}
    for name, lam in ARMS.items():
        v = ewma_var(r2, lam, seed=seed)           # uses returns through t; forecasts t+1..t+h
        f = h * v
        ok = proxy.notna() & f.notna() & (f > 0)
        ql[name] = pd.Series(qlike_loss(proxy[ok].to_numpy(), f[ok].to_numpy()), index=proxy[ok].index)
        ms[name] = pd.Series(mse_loss(proxy[ok].to_numpy(), f[ok].to_numpy()), index=proxy[ok].index)
    qdf, mdf = pd.DataFrame(ql).dropna(), pd.DataFrame(ms).dropna()
    zeros = int((r2.loc[qdf.index] == 0).sum())
    return qdf, mdf, zeros


def dm_vs_incumbent(losses: pd.DataFrame, h: int) -> pd.DataFrame:
    """Diebold-Mariano against the incumbent: the loss differential on a constant, Newey-West."""
    import statsmodels.api as sm
    T = len(losses)
    lags = max(h - 1, int(np.ceil(4 * (T / 100) ** (2 / 9))))
    rows = []
    for name in losses.columns:
        if name == INCUMBENT:
            continue
        d = (losses[name] - losses[INCUMBENT]).to_numpy()
        fit = sm.OLS(d, np.ones(len(d))).fit(cov_type="HAC", cov_kwds={"maxlags": lags, "use_correction": True})
        rows.append({"arm": name, "mean_diff": float(d.mean()), "t": float(fit.tvalues[0]),
                     "p": float(fit.pvalues[0]), "nw_lags": lags, "n": T,
                     "better_than_incumbent": bool(d.mean() < 0)})
    return pd.DataFrame(rows)


def mcs_set(losses: pd.DataFrame, size: float = 0.10, reps: int = 1000, block: int = 10) -> list[str]:
    from arch.bootstrap import MCS
    m = MCS(losses, size=size, reps=reps, block_size=block, method="max", bootstrap="stationary",
            seed=np.random.default_rng(20261128))
    m.compute()
    return list(m.included)


# ---------------------------------------------------------------- stages
def stage_verify() -> dict:
    """Known-answer, analytic and vocabulary checks. Nothing else runs until these pass."""
    out = {"analytic": {}, "known_answer": {}}
    # weights (1-lam) lam^d sum to 1 - lam^t
    for lam in (0.90, 0.94, 0.98):
        for t in (20, 1000):
            got = float(sum((1 - lam) * lam ** d for d in range(t)))
            want = 1 - lam ** t
            assert abs(got - want) < 1e-12, (lam, t, got, want)
            out["analytic"][f"weightsum_lam{lam}_t{t}"] = round(got, 12)
    out["analytic"]["half_life_0.94"] = round(float(np.log(0.5) / np.log(0.94)), 2)
    out["analytic"]["half_life_0.98"] = round(float(np.log(0.5) / np.log(0.98)), 2)
    out["analytic"]["weight_20d_0.94"] = round(float(1 - 0.94 ** 20), 4)
    assert abs(out["analytic"]["half_life_0.94"] - 11.20) < 0.01
    assert abs(out["analytic"]["half_life_0.98"] - 34.31) < 0.01
    # 1 - 0.94^20 = 0.709930; the 0.7080 first typed here was wrong and this assert caught it,
    # which is the only reason the document's "about 71 per cent" was checked rather than trusted.
    assert abs(out["analytic"]["weight_20d_0.94"] - 0.7099) < 0.001
    # the losses are minimised at f = proxy
    g = np.linspace(0.5, 2.0, 301)
    assert abs(g[np.argmin(qlike_loss(np.ones_like(g), g))] - 1.0) < 0.01
    assert abs(g[np.argmin(mse_loss(np.ones_like(g), g))] - 1.0) < 0.01
    out["analytic"]["loss_minimised_at_truth"] = True
    # a leading NaN, which every squared-return series has, must not poison the recursion
    probe = pd.Series([np.nan] + [1e-4] * 200)
    for lam in (0.90, 0.94, 0.999):
        got = ewma_var(probe, lam)
        assert got.dropna().shape[0] == 200 - WARM + 1, (lam, got.dropna().shape)
        assert np.isfinite(got.iloc[-1]) and abs(got.iloc[-1] - 1e-4) < 1e-9, (lam, got.iloc[-1])
    out["analytic"]["nan_safe_recursion"] = True
    # known answer: recover a simulated lambda0
    grid = sorted(ARMS.values())
    for lam0 in (0.90, 0.94, 0.98):
        picks = []
        for path in range(20):
            rng = np.random.default_rng(20261128 + 1000 * path + int(lam0 * 1000))
            n, v, r = 5000, 1.0e-4, np.zeros(5000)
            for i in range(n):
                r[i] = np.sqrt(v) * rng.standard_normal()
                v = lam0 * v + (1 - lam0) * r[i] ** 2
            s = pd.Series(r, index=pd.RangeIndex(n))
            r2 = s ** 2
            proxy = r2.shift(-1)
            best, best_l = None, np.inf
            for lam in grid:
                vv = ewma_var(r2, lam)
                ok = proxy.notna() & vv.notna() & (vv > 0)
                L = float(np.mean(qlike_loss(proxy[ok].to_numpy(), vv[ok].to_numpy())))
                if L < best_l:
                    best, best_l = lam, L
            picks.append(best)
        med = float(np.median(picks))
        step = max(abs(grid[grid.index(lam0) + 1] - lam0), abs(lam0 - grid[grid.index(lam0) - 1]))
        ok = abs(med - lam0) <= step + 1e-12
        out["known_answer"][f"lam0_{lam0}"] = {"median_recovered": med, "one_step": round(step, 4),
                                               "within_one_step": bool(ok), "picks": picks}
        print(f"  known answer lam0={lam0}: median recovered {med} (one grid step {step:.4f}) "
              f"{'PASS' if ok else 'FAIL'}", flush=True)
    out["pass"] = all(v["within_one_step"] for v in out["known_answer"].values())
    (OUT / "verification.json").write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    return out


def stage_loss(seed: bool = True) -> None:
    rows, mcs_rows, era_rows = [], [], []
    vehicles = PREREG["panels"]["P1_1x"]["universe"] + list(PREREG["panels"]["P2_3x"]["pairs"].values())
    for t in vehicles:
        px = SE.load(t)
        for h in HORIZONS:
            qdf, mdf, zeros = losses_for(px, h, seed=seed)
            mean_q, mean_m = qdf.mean(), mdf.mean()
            for name in qdf.columns:
                rows.append({"vehicle": t, "h": h, "arm": name, "lambda": ARMS[name],
                             "qlike": float(mean_q[name]), "mse": float(mean_m[name]),
                             "n": len(qdf), "zero_return_days": zeros})
            dm = dm_vs_incumbent(qdf, h).assign(vehicle=t, h=h, loss="qlike")
            dm.to_csv(OUT / "dm_qlike.csv", mode="a", header=not (OUT / "dm_qlike.csv").exists(), index=False)
            inc = mcs_set(qdf)
            mcs_rows.append({"vehicle": t, "h": h, "loss": "qlike", "n_included": len(inc),
                             "included": " ".join(sorted(inc, key=lambda k: ARMS[k])),
                             "qlike_argmin": str(mean_q.idxmin())})
            if h == 1:
                for era, (a, b) in ERAS.items():
                    sub = qdf.loc[a:b]
                    if len(sub) < 250:
                        continue
                    era_rows.append({"vehicle": t, "era": era, "n": len(sub),
                                     "qlike_argmin": str(sub.mean().idxmin()),
                                     "lambda": ARMS[str(sub.mean().idxmin())]})
        print(f"  loss {t}: done", flush=True)
    pd.DataFrame(rows).to_csv(OUT / "loss_metrics.csv", index=False)
    pd.DataFrame(mcs_rows).to_csv(OUT / "mcs_sets.csv", index=False)
    pd.DataFrame(era_rows).to_csv(OUT / "era_optima_loss.csv", index=False)
    print(f"wrote loss_metrics.csv ({len(rows)} rows), mcs_sets.csv, era_optima_loss.csv")


def constant_scale_arm(mean_w: dict[str, float], target: float):
    """The weight-matched constant-scale control the project's research protocol requires of every
    sizing spec: a flat weight equal to the incumbent's own mean weight on that vehicle, fed to the
    loop as the constant sigma that produces it. Added 2026-11-28 AFTER the first run, which is a
    deviation from the frozen protocol and is recorded as one in READING.md; it is a control arm,
    it cannot win anything, and this study adopts nothing in any case."""
    def f(px: pd.DataFrame) -> pd.Series:
        w = mean_w.get(px.attrs.get("ticker", ""), np.nan)
        s = pd.Series(np.nan if not np.isfinite(w) or w <= 0 else target / w, index=px.index)
        s.iloc[:WARM] = np.nan
        return s
    return f


_ORIG_LOAD = SE.load   # captured before SE.load is replaced, or the wrapper calls itself


def _load_tagged(t: str) -> pd.DataFrame:
    px = _ORIG_LOAD(t)
    px.attrs["ticker"] = t
    return px


def stage_sizing(calibration: str) -> None:
    SE.load = _load_tagged                # so an arm can see which vehicle it is sizing
    SE.ESTIMATORS = arm_table()           # the only other change to the sibling's pipeline
    rf = load_rf()
    p1 = PREREG["panels"]["P1_1x"]
    p2 = PREREG["panels"]["P2_3x"]
    items1, items2 = [(t, t) for t in p1["universe"]], list(p2["pairs"].items())
    df1 = SE.panel("P1_1x", items1, p1["sigma_target"], tuple(p1["band"]), p1["cap"], calibration, rf)
    df2 = SE.panel("P2_3x", items2, p2["sigma_target"], tuple(p2["band"]), p2["cap"], calibration, rf)
    df = pd.concat([df1, df2], ignore_index=True)
    # second pass: the constant-scale control, matched to each vehicle's incumbent mean weight
    mean_w = (df[(df.estimator == INCUMBENT) & (df.gate == "none")]
              .set_index("vehicle")["MeanW"].to_dict())
    SE.ESTIMATORS = {"C0 constant scale": constant_scale_arm(mean_w, p1["sigma_target"])}
    c1 = SE.panel("P1_1x", items1, p1["sigma_target"], tuple(p1["band"]), p1["cap"], calibration, rf)
    SE.ESTIMATORS = {"C0 constant scale": constant_scale_arm(mean_w, p2["sigma_target"])}
    c2 = SE.panel("P2_3x", items2, p2["sigma_target"], tuple(p2["band"]), p2["cap"], calibration, rf)
    df = pd.concat([df, c1, c2], ignore_index=True)
    df.to_csv(OUT / "all_metrics.csv", index=False)
    stage_paired()


def stage_paired() -> None:
    """The paired bootstrap summary, read back from all_metrics.csv so it can be re-run alone."""
    df = pd.read_csv(OUT / "all_metrics.csv")
    arms = list(arm_table())
    rng = np.random.default_rng(20261128)
    rows = []
    for panel_name, n_v in (("P1_1x", 8), ("P2_3x", 7)):
        sub = df[df.panel == panel_name]
        for est in arms:
            if est == INCUMBENT:
                continue
            med, lo, hi, wins, n = SE.paired(sub, est, "TrackRMSE63", rng, "none", base=INCUMBENT)
            smed, slo, shi, _, _ = SE.paired(sub, est, "Sharpe", rng, "trend", base=INCUMBENT)
            tsub = sub[sub.gate == "none"].pivot(index="vehicle", columns="estimator", values="Turnover/yr")
            rows.append({"panel": panel_name, "arm": est, "lambda": ARMS.get(est, ARMS[INCUMBENT]),
                         "d_TrackRMSE63_median": med, "ci_lo": lo, "ci_hi": hi,
                         "tracking_wins": wins, "n_vehicles": n,
                         "d_Sharpe_median_trend": smed, "sharpe_ci_lo": slo, "sharpe_ci_hi": shi,
                         "turnover_ratio": float((tsub[est] / tsub[INCUMBENT]).median())})
    pd.DataFrame(rows).to_csv(OUT / "sizing_paired.csv", index=False)
    print(f"wrote sizing_paired.csv ({len(rows)} rows) from all_metrics.csv ({len(df)} rows)")


def md_table(df: pd.DataFrame, index: bool = True) -> str:
    """A GitHub-flavoured table without pulling in tabulate (the research venv has no tabulate and
    the project's library rule is no new dependencies)."""
    d = df.reset_index() if index else df
    cols = [str(c) for c in d.columns]
    rows = [[("" if pd.isna(v) else str(v)) for v in r] for r in d.itertuples(index=False)]
    w = [max(len(cols[i]), *(len(r[i]) for r in rows)) if rows else len(cols[i])
         for i in range(len(cols))]
    out = ["| " + " | ".join(c.ljust(w[i]) for i, c in enumerate(cols)) + " |",
           "|" + "|".join("-" * (w[i] + 2) for i in range(len(cols))) + "|"]
    out += ["| " + " | ".join(r[i].ljust(w[i]) for i in range(len(cols))) + " |" for r in rows]
    return "\n".join(out)


def stage_results() -> None:
    """Regenerate RESULTS.md from the CSVs. Tables only: the reading lives in READING.md."""
    loss = pd.read_csv(OUT / "loss_metrics.csv")
    am = pd.read_csv(OUT / "all_metrics.csv")
    dm = pd.read_csv(OUT / "dm_qlike.csv")
    sp = pd.read_csv(OUT / "sizing_paired.csv")
    sp = sp[~sp.arm.str.endswith("-asis")].copy()
    sp["lam"] = sp.arm.str.slice(1).astype(float)
    sub = am[(am.gate == "none") & (~am.estimator.str.endswith("-asis"))
             & (am.estimator != "C0 constant scale")].copy()
    sub["lam"] = sub.estimator.str.slice(1).astype(float)
    L = ["# RESULTS — the EWMA decay factor itself", "",
         "Regenerated by `research/decay_sweep.py --stage results`. Tables only; the reading is in",
         "`READING.md`. Pre-registration frozen before the run, sha256 in `preregistration.sha256`.", ""]

    L += ["## 1. QLIKE-optimal decay factor, by vehicle and horizon", ""]
    best = (loss.loc[loss.groupby(["vehicle", "h"]).qlike.idxmin()]
                .pivot(index="vehicle", columns="h", values="lambda"))
    best.columns = [f"h={c}" for c in best.columns]
    L += [best.pipe(md_table), ""]

    L += ["## 2. Diebold-Mariano against 0.94, QLIKE, h=1 (t; negative favours the arm)", ""]
    d1 = dm[dm.h == 1].pivot(index="vehicle", columns="arm", values="t")
    keep = [c for c in ["L0.9", "L0.92", "L0.93", "L0.95", "L0.955", "L0.96", "L0.98"] if c in d1]
    L += [d1[keep].round(2).pipe(md_table), ""]

    L += ["## 3. Model confidence set at 10 per cent, QLIKE, h=1", ""]
    mcs = pd.read_csv(OUT / "mcs_sets.csv")
    L += [mcs[mcs.h == 1][["vehicle", "n_included", "qlike_argmin", "included"]].pipe(md_table, index=False), ""]

    L += ["## 4. Sizing loop, paired against 0.94 (ungated tracking; gated Sharpe)", ""]
    for panel in ("P1_1x", "P2_3x"):
        d = sp[sp.panel == panel].sort_values("lam")
        tab = pd.DataFrame({
            "lambda": d.lam, "d TrackRMSE63 (pp)": (d.d_TrackRMSE63_median * 100).round(3),
            "CI lo": (d.ci_lo * 100).round(3), "CI hi": (d.ci_hi * 100).round(3),
            "tracking wins": d.tracking_wins.astype(str) + "/" + d.n_vehicles.astype(str),
            "d Sharpe": d.d_Sharpe_median_trend.round(3),
            "turnover x": d.turnover_ratio.round(2)})
        L += [f"### {panel}", "", tab.pipe(md_table, index=False), ""]

    L += ["## 5. Tracking-optimal decay factor and realised volatility, by vehicle", ""]
    tr = sub.loc[sub.groupby(["panel", "vehicle"]).TrackRMSE63.idxmin()]
    L += [tr[["panel", "vehicle", "lam", "TrackRMSE63", "RealVol"]].round(4).pipe(md_table, index=False), ""]

    L += ["## 6. Weight-matched constant-scale control, ungated", ""]
    c = am[(am.estimator == "C0 constant scale") & (am.gate == "none")]
    i = am[(am.estimator == INCUMBENT) & (am.gate == "none")]
    j = (c.set_index("vehicle")[["TrackRMSE63", "Sharpe", "Martin", "MeanW"]]
          .join(i.set_index("vehicle")[["TrackRMSE63", "Sharpe", "Martin", "MeanW"]],
                lsuffix=" (control)", rsuffix=" (0.94)"))
    L += [j.round(4).pipe(md_table), ""]

    L += ["## 7. Era QLIKE optima, h=1", ""]
    e = pd.read_csv(OUT / "era_optima_loss.csv")
    L += [e.pivot(index="vehicle", columns="era", values="lambda").pipe(md_table), ""]

    (OUT / "RESULTS.md").write_text("\n".join(L) + "\n", encoding="utf-8")
    print(f"wrote RESULTS.md ({len(L)} lines)")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--stage", choices=["verify", "loss", "sizing", "paired", "results", "all"], default="all")
    ap.add_argument("--calibration", choices=["rolling", "expanding"], default="rolling")
    a = ap.parse_args()
    OUT.mkdir(exist_ok=True)
    print(f"decay_sweep: {len(ARMS)} arms, prereg {PREREG['status'][:24]}...", flush=True)
    if a.stage in ("verify", "all"):
        v = stage_verify()
        if not v["pass"]:
            raise SystemExit("verification FAILED — no result is reported from a failed loss machine")
        print("verification: PASS", flush=True)
    if a.stage in ("loss", "all"):
        stage_loss()
    if a.stage in ("sizing", "all"):
        stage_sizing(a.calibration)
    if a.stage == "paired":
        stage_paired()
    if a.stage in ("results", "sizing", "all"):
        stage_results()


if __name__ == "__main__":
    main()
