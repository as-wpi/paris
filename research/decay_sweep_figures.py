"""Figures for the decay sweep: QLIKE and tracking RMSE against lambda, and the per-era optimum.

Small multiples, one panel per vehicle, so no 15-colour palette is needed (color-pairs skill:
a line-style ramp or small multiples past 7 series). Reference lines mark the incumbent.
"""
from __future__ import annotations

from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd

OUT = Path(__file__).resolve().parent / "decay_sweep"
INK, ACCENT, GREY = "#1b1b1b", "#0b6fa4", "#9a9a9a"
plt.rcParams.update({"font.size": 8, "axes.edgecolor": "#cccccc", "axes.linewidth": 0.6,
                     "figure.dpi": 150, "savefig.bbox": "tight"})


def grid(n: int):
    fig, axes = plt.subplots(3, 5, figsize=(13.5, 7.2), sharex=True)
    return fig, axes.ravel()[:n]


def panel_curve(ax, x, y, title: str, incumbent_x: float, incumbent_y: float, ylab: str = "") -> None:
    ax.plot(x, y, "-", color=ACCENT, lw=1.2, zorder=3)
    ax.axvline(incumbent_x, color=GREY, lw=0.8, ls=":", zorder=1)
    ax.axhline(incumbent_y, color=GREY, lw=0.8, ls=":", zorder=1)
    best = y.idxmin() if hasattr(y, "idxmin") else None
    if best is not None:
        ax.plot([x.loc[best]], [y.loc[best]], "o", ms=4, color=INK, zorder=4)
        ax.annotate(f"{x.loc[best]:g}", (x.loc[best], y.loc[best]), textcoords="offset points",
                    xytext=(4, 4), fontsize=7, color=INK)
    ax.set_title(title, fontsize=8, loc="left", color=INK)
    if ylab:
        ax.set_ylabel(ylab, fontsize=7)


def fig_loss() -> None:
    df = pd.read_csv(OUT / "loss_metrics.csv")
    for h in sorted(df.h.unique()):
        sub = df[(df.h == h) & (df.arm != "L0.999")]
        vehicles = list(dict.fromkeys(sub.vehicle))
        fig, axes = grid(len(vehicles))
        for ax, v in zip(axes, vehicles):
            d = sub[sub.vehicle == v].sort_values("lambda").set_index("arm")
            base = float(d.loc["L0.94", "qlike"])
            rel = d["qlike"] - base            # a loss difference, which is what the tests use
            panel_curve(ax, d["lambda"], rel, v, 0.94, 0.0,
                        "QLIKE less incumbent" if ax is axes[0] else "")
        for ax in axes[-5:]:
            ax.set_xlabel("decay factor", fontsize=7)
        fig.suptitle(f"QLIKE against the decay factor, horizon {h} day(s), relative to 0.94 "
                     f"(lower is better; dotted lines mark the incumbent)", fontsize=9, x=0.01, ha="left")
        fig.savefig(OUT / f"fig_qlike_h{h}.png")
        plt.close(fig)
        print(f"wrote fig_qlike_h{h}.png")


def fig_tracking() -> None:
    df = pd.read_csv(OUT / "all_metrics.csv")
    df = df[(df.gate == "none") & (df.estimator != "L0.999") & (~df.estimator.str.endswith("-asis"))]
    df["lambda"] = df.estimator.str.slice(1).astype(float)
    vehicles = list(dict.fromkeys(df.vehicle))
    fig, axes = grid(len(vehicles))
    for ax, v in zip(axes, vehicles):
        d = df[df.vehicle == v].sort_values("lambda").set_index("estimator")
        base = float(d.loc["L0.94", "TrackRMSE63"])
        panel_curve(ax, d["lambda"], d["TrackRMSE63"] * 100, v, 0.94, base * 100,
                    "tracking RMSE, % points" if ax is axes[0] else "")
    for ax in axes[-5:]:
        ax.set_xlabel("decay factor", fontsize=7)
    fig.suptitle("Tracking RMSE of the sized strategy against the decay factor, ungated "
                 "(lower is better; dotted lines mark the incumbent)", fontsize=9, x=0.01, ha="left")
    fig.savefig(OUT / "fig_tracking.png")
    plt.close(fig)
    print("wrote fig_tracking.png")


if __name__ == "__main__":
    fig_loss()
    if (OUT / "all_metrics.csv").exists():
        fig_tracking()
