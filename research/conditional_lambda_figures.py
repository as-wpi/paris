"""Figures for the conditional-lambda study: the chosen lambda paths, and what conditioning bought.

Two panels only, because the study has two questions: what the selector picked, and whether
knowing the asset class beat merely re-estimating. Colour pairs from the house color-pairs
skill's first ordered CVD-verified pair; reference lines mark the flat incumbent.
"""
from __future__ import annotations

from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

OUT = Path(__file__).resolve().parent / "conditional_lambda"
INK, GREY = "#1b1b1b", "#9a9a9a"
CLS = {"equity": "#0b6fa4", "rates": "#c4641a", "credit": "#7a5195", "commodities": "#2f7d4f"}
CLASS_ORDER = ["equity", "rates", "credit", "commodities"]
plt.rcParams.update({"font.size": 8, "axes.edgecolor": "#cccccc", "axes.linewidth": 0.6,
                     "figure.dpi": 150, "savefig.bbox": "tight"})


def fig_paths() -> None:
    sel = pd.read_csv(OUT / "selection.csv")
    fig, ax = plt.subplots(figsize=(8.4, 4.0))
    for c in CLASS_ORDER:
        s = sel[sel["class"] == c].groupby("year")["A2"].first()
        if s.empty:
            continue
        ax.step(s.index, s.values, where="post", color=CLS[c], lw=1.6, label=f"A2 {c}")
    g = sel.groupby("year")["A4"].first()
    ax.step(g.index, g.values, where="post", color=INK, lw=1.4, ls="--", label="A4 one value for all")
    ax.axhline(0.94, color=GREY, lw=0.9, ls=":")
    ax.annotate("flat 0.94", (sel["year"].min(), 0.94), textcoords="offset points",
                xytext=(2, 4), fontsize=7, color=GREY)
    ax.set_ylabel("decay factor chosen for the next year")
    ax.set_xlabel("calendar year the value was applied")
    ax.set_title("What the walk-forward selector chose, from history only", loc="left", color=INK)
    ax.legend(frameon=False, fontsize=7, ncol=3, loc="upper left")
    fig.savefig(OUT / "fig_lambda_paths.png")
    plt.close(fig)


def fig_gain() -> None:
    loss = pd.read_csv(OUT / "oos_loss.csv")
    dm = pd.read_csv(OUT / "dm_oos.csv")
    sub = loss[loss.h == 1]
    w = sub.pivot(index="vehicle", columns="arm", values="mean_qlike")
    cls = sub.groupby("vehicle")["class"].first()
    order = sorted(w.index, key=lambda v: (CLASS_ORDER.index(cls[v]), v))
    d2 = (w.loc[order, "A2"] - w.loc[order, "A0"]) * 1e4
    d4 = (w.loc[order, "A4"] - w.loc[order, "A0"]) * 1e4
    t2 = dm[(dm.h == 1) & (dm.arm == "A2")].set_index("vehicle")["t"].reindex(order)
    x = np.arange(len(order))
    fig, ax = plt.subplots(figsize=(11.0, 4.2))
    ax.bar(x - 0.2, d2.values, width=0.38, color=[CLS[cls[v]] for v in order])
    ax.bar(x + 0.2, d4.values, width=0.38, color="#d9d9d9", edgecolor="#b5b5b5", lw=0.5)
    for i, v in enumerate(order):
        if abs(t2.iloc[i]) > 1.96:
            ax.annotate("*", (x[i] - 0.2, d2.iloc[i]), ha="center", fontsize=10, color=INK,
                        va="bottom" if d2.iloc[i] < 0 else "top")
    ax.axhline(0, color=GREY, lw=0.9)
    ax.set_xticks(x)
    ax.set_xticklabels(order, rotation=90, fontsize=7)
    ax.set_ylabel("out-of-sample QLIKE against flat 0.94 (×10⁻⁴)")
    ax.set_title("Below zero beats the flat 0.94; an asterisk marks a 5 per cent Diebold-Mariano test",
                 loc="left", color=INK)
    # the A2 bars are painted by class, so a single coloured swatch would misread as "blue = A2"
    from matplotlib.patches import Patch
    handles = [Patch(facecolor=CLS[c], label=c) for c in CLASS_ORDER]
    handles.append(Patch(facecolor="#d9d9d9", edgecolor="#b5b5b5", label="A4 re-estimates only"))
    ax.legend(handles=handles, frameon=False, fontsize=7, ncol=5, loc="lower left",
              title="left bar: A2, knows the class", title_fontsize=7, alignment="left")
    fig.savefig(OUT / "fig_oos_qlike.png")
    plt.close(fig)


if __name__ == "__main__":
    fig_paths()
    fig_gain()
    print("wrote fig_lambda_paths.png, fig_oos_qlike.png")
