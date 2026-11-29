"""Re-score every recorded arm against the ADOPT bar, old and amended.

The bar comes from the 2026-09-03 sizing-estimator head-to-head
(`research/sizing_estimator/preregistration.json`, `/decision_rule/ADOPT_estimator`)
and was quoted for comparability by the two 2026-11-28 studies:

    OLD   lower rolling-63 tracking RMSE on >= 6 of 8 P1_1x vehicles and >= 5 of 7
          P2_3x vehicles, median paired Sharpe difference >= -0.02, turnover <= 1.25x.

    AMENDED (Anil, 2026-11-28)  the OLD conditions AND the paired difference in the
          arm's favour is significant in BOTH panels, scored by the exact Wilcoxon
          signed-rank test at 5 per cent, one-sided. The percentile bootstrap interval
          the studies recorded is reported beside it, with the fraction of seeds on
          which it excludes zero, because at n = 7 or 8 the bootstrap of a median is
          coarse enough for its 2.5 per cent endpoint to be decided by draw luck.

d_TrackRMSE63_median is challenger minus incumbent, so NEGATIVE is better and
"interval excludes zero favourably" means ci_hi < 0.

The 2026-09-03 study itself needs no re-score: every challenger RETIRED there with
intervals excluding zero in the incumbent's favour (`sizing_estimator/RESULTS.md`),
so the amended bar only hardens its verdict.

Run: ~/.venvs/rtl-workspace/bin/python research/prior_bar_rescore.py
"""
from __future__ import annotations

import numpy as np
import pandas as pd
from pathlib import Path
from scipy.stats import wilcoxon

HERE = Path(__file__).resolve().parent
OUT = HERE / "prior_bar_rescore"

# study -> (paired summary, per-vehicle metrics, incumbent arm)
STUDIES = {
    "decay_sweep": (HERE / "decay_sweep" / "sizing_paired.csv",
                    HERE / "decay_sweep" / "all_metrics.csv", "L0.94"),
    "conditional_lambda": (HERE / "conditional_lambda" / "sizing_paired.csv",
                           HERE / "conditional_lambda" / "all_metrics.csv", "A0"),
}
WINS_REQUIRED = {"P1_1x": 6, "P2_3x": 5}
ALPHA = 0.05
SEEDS = 500          # seed-stability probe, run only on arms that clear the old bar
DRAWS = 1000         # draws per bootstrap, as the studies ran it
METRIC = "TrackRMSE63"
SHARPE_FLOOR = -0.02
TURNOVER_CAP = 1.25


def paired_diffs(metrics: pd.DataFrame, arm: str, base: str, panel: str) -> np.ndarray:
    """Per-vehicle challenger-minus-incumbent differences, ungated loop, as the studies paired them."""
    piv = (metrics[(metrics.gate == "none") & (metrics.panel == panel)]
           .pivot(index="vehicle", columns="estimator", values=METRIC))
    return (piv[arm] - piv[base]).dropna().to_numpy(dtype=float)


def boot_exclusion_fraction(d: np.ndarray, seeds: int = SEEDS) -> float:
    """Fraction of seeds on which the 95 per cent percentile interval of the median lies below zero."""
    n = len(d)
    hits = 0
    for s in range(seeds):
        rng = np.random.default_rng(s)
        boot = np.array([np.median(rng.choice(d, n)) for _ in range(DRAWS)])
        hits += int(np.percentile(boot, 97.5) < 0.0)
    return hits / seeds


def score(study: str, paired_path: Path, metrics_path: Path, base: str) -> pd.DataFrame:
    paired = pd.read_csv(paired_path)
    metrics = pd.read_csv(metrics_path)
    need = {"panel", "arm", "d_TrackRMSE63_median", "ci_lo", "ci_hi",
            "tracking_wins", "d_Sharpe_median_trend", "turnover_ratio"} - set(paired.columns)
    if need:
        raise KeyError(f"{paired_path} lacks {sorted(need)}")

    rows = []
    for arm, g in paired.groupby("arm", sort=False):
        if set(g.panel) != set(WINS_REQUIRED):
            raise ValueError(f"{study}/{arm}: panels {sorted(g.panel)}")
        rec = {"study": study, "arm": arm}
        old_ok, new_ok = True, True
        for panel, tag in (("P1_1x", "P1"), ("P2_3x", "P2")):
            r = g.loc[g.panel == panel].iloc[0]
            d = paired_diffs(metrics, arm, base, panel)
            # the recorded median must reproduce from the per-vehicle metrics
            if not np.isclose(np.median(d), r["d_TrackRMSE63_median"], atol=1e-12):
                raise AssertionError(f"{study}/{arm}/{panel}: median {np.median(d)!r} "
                                     f"!= recorded {r['d_TrackRMSE63_median']!r}")
            wins = int((d < 0).sum())
            if wins != int(r["tracking_wins"]):
                raise AssertionError(f"{study}/{arm}/{panel}: wins {wins} != recorded {r['tracking_wins']}")
            p = (1.0 if np.allclose(d, 0.0)
                 else float(wilcoxon(d, alternative="less", method="exact").pvalue))
            panel_old = bool(wins >= WINS_REQUIRED[panel]
                             and r["d_Sharpe_median_trend"] >= SHARPE_FLOOR
                             and r["turnover_ratio"] <= TURNOVER_CAP)
            old_ok &= panel_old
            new_ok &= panel_old and bool(p <= ALPHA)
            rec |= {f"d_track_{tag}_pp": round(100 * float(np.median(d)), 4),
                    f"wins_{tag}": f"{wins}/{len(d)}",
                    f"ci_hi_{tag}_pp": round(100 * float(r["ci_hi"]), 4),
                    f"wilcoxon_p_{tag}": round(p, 4),
                    f"boot_excl_seedfrac_{tag}": np.nan}
        rec["clears_old"] = old_ok
        rec["clears_amended"] = new_ok
        rows.append(rec)

    out = pd.DataFrame(rows)
    # the seed probe is expensive; it only matters where the old bar was cleared
    for i, rec in out.iterrows():
        if not rec["clears_old"]:
            continue
        for panel, tag in (("P1_1x", "P1"), ("P2_3x", "P2")):
            d = paired_diffs(metrics, rec["arm"], base, panel)
            out.at[i, f"boot_excl_seedfrac_{tag}"] = boot_exclusion_fraction(d)
    return out


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    out = pd.concat([score(s, pp, mp, b) for s, (pp, mp, b) in STUDIES.items()], ignore_index=True)
    out.to_csv(OUT / "rescore.csv", index=False)

    L = ["# The ADOPT bar, re-scored with significance required",
         "",
         "Generated by `research/prior_bar_rescore.py`"
         f" (exact Wilcoxon signed-rank, one-sided, alpha = {ALPHA:g};"
         f" seed probe {SEEDS} seeds x {DRAWS} draws).",
         "Negative tracking differences are better. An arm clears the amended bar only when the",
         "paired difference is significant in both panels.",
         ""]
    for study, g in out.groupby("study", sort=False):
        old = g.loc[g.clears_old, "arm"].tolist()
        new = g.loc[g.clears_amended, "arm"].tolist()
        L += [f"## {study}", "",
              f"- arms scored: {len(g)}",
              f"- clear the old bar: {len(old)} ({', '.join(old) if old else 'none'})",
              f"- clear the amended bar: {len(new)} ({', '.join(new) if new else 'none'})",
              ""]
        hdr = ["arm", "wins P1", "dTrack P1 (pp)", "Wilcoxon p P1", "wins P2",
               "dTrack P2 (pp)", "Wilcoxon p P2", "old", "amended"]
        L.append("| " + " | ".join(hdr) + " |")
        L.append("|" + "|".join(["---"] * len(hdr)) + "|")
        for _, r in g.iterrows():
            L.append("| " + " | ".join([
                str(r.arm), r.wins_P1, f"{r.d_track_P1_pp:+.4f}", f"{r.wilcoxon_p_P1:.4f}",
                r.wins_P2, f"{r.d_track_P2_pp:+.4f}", f"{r.wilcoxon_p_P2:.4f}",
                "yes" if r.clears_old else "no", "yes" if r.clears_amended else "no"]) + " |")
        L.append("")
        probe = g.dropna(subset=["boot_excl_seedfrac_P1"])
        if len(probe):
            L += ["Seed probe on the arms that cleared the old bar — fraction of seeds on which the",
                  "recorded percentile interval excludes zero:", ""]
            for _, r in probe.iterrows():
                L.append(f"- {r.arm}: P1 {r.boot_excl_seedfrac_P1:.3f}"
                         f" (recorded ci_hi {r.ci_hi_P1_pp:+.4f} pp),"
                         f" P2 {r.boot_excl_seedfrac_P2:.3f}"
                         f" (recorded ci_hi {r.ci_hi_P2_pp:+.4f} pp)")
            L.append("")
    (OUT / "RESCORE.md").write_text("\n".join(L) + "\n")
    print("\n".join(L))


if __name__ == "__main__":
    main()
