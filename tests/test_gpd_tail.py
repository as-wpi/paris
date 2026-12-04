"""Generalised Pareto tail (``gpd_fit`` / ``gpd_var`` / ``gpd_cvar``) and ``var_backtest``:
checked against scipy where scipy is installed, and against closed forms where it is not."""

from __future__ import annotations

import math

import numpy as np
import pandas as pd
import pytest

import paris
from paris.risk import _binom_two_sided, _gpd_mle


@pytest.mark.parametrize("shape, scale", [(0.3, 1.0), (0.0, 2.0), (-0.2, 1.0), (0.8, 0.5)])
def test_gpd_mle_reaches_scipy_likelihood(shape: float, scale: float) -> None:
    stats = pytest.importorskip("scipy.stats")
    y = stats.genpareto.rvs(shape, scale=scale, size=400, random_state=np.random.default_rng(7))
    xi, beta = _gpd_mle(y)
    c, _, sc = stats.genpareto.fit(y, floc=0)
    ours = stats.genpareto.logpdf(y, xi, scale=beta).sum()
    theirs = stats.genpareto.logpdf(y, c, scale=sc).sum()
    assert ours >= theirs - 1e-9
    assert xi == pytest.approx(c, abs=1e-3)
    assert beta == pytest.approx(sc, rel=1e-3)


def test_exponential_tail_closed_form() -> None:
    """Excesses that are exactly exponential quantiles: the shape is near 0 and VaR / ES follow
    the exponential formulas with the fitted scale."""
    n = 40_000
    u = np.arange(1, n + 1) / (n + 1)
    loss = -np.log(1 - u)  # standard exponential quantiles
    r = pd.Series(-loss)
    fit = paris.gpd_fit(r, threshold=0.9)
    assert abs(fit["shape"]) < 0.01
    q = paris.gpd_var(r, 0.999, threshold=0.9)
    es = paris.gpd_cvar(r, 0.999, threshold=0.9)
    assert -q == pytest.approx(math.log(1000), rel=0.01)
    assert -es == pytest.approx(math.log(1000) + 1, rel=0.01)


def test_gpd_matches_historical_inside_the_sample() -> None:
    d = paris.data.load_prices().pct_change().dropna()
    gpd, hist = paris.gpd_cvar(d, 0.99), paris.cvar(d, 0.99)
    assert np.allclose(gpd, hist, rtol=0.05)
    assert (paris.gpd_cvar(d, 0.999) < paris.gpd_var(d, 0.999)).all()


def test_gpd_guards() -> None:
    r = pd.Series(np.random.default_rng(1).standard_t(4, 300) / 100)
    assert math.isnan(paris.gpd_var(r))  # 15 exceedances < 30
    with pytest.raises(ValueError, match="confidence"):
        paris.gpd_var(r, confidence=0.95, min_exceedances=1)
    with pytest.raises(ValueError, match="threshold"):
        paris.gpd_fit(r, threshold=1.0)


def test_binomial_p_value_matches_scipy() -> None:
    stats = pytest.importorskip("scipy.stats")
    for k, n, p in [(0, 250, 0.01), (5, 250, 0.01), (20, 1004, 0.01), (60, 1000, 0.05)]:
        assert _binom_two_sided(k, n, p) == pytest.approx(stats.binomtest(k, n, p).pvalue,
                                                          rel=1e-9)


def test_var_backtest_counts_and_causality() -> None:
    r = pd.Series([-0.03, 0.01, -0.02, 0.0, -0.05, 0.02])
    f = pd.Series([-0.02] * 6)
    bt = paris.var_backtest(r, f, confidence=0.9)
    assert bt["observations"] == 6 and bt["breaches"] == 2  # -0.03 and -0.05
    assert bt["expected"] == pytest.approx(0.6)
    d = paris.data.load_prices().pct_change().dropna()["SPY"]
    rolled = paris.var_backtest(d, confidence=0.95, window=250)
    assert rolled["observations"] == len(d) - 250  # the first forecast needs 250 prior days
