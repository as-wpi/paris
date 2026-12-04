"""Dispersion, downside and tail-risk measures.

Conventions:
* ``volatility`` is the sample standard deviation (ddof=1), annualised by ``sqrt(ppy)``;
  ``gain_deviation`` / ``loss_deviation`` are the same estimator on the gains / losses only.
* ``downside_deviation(method="full")`` divides by the full sample size n; ``"subset"`` by the
  count of observations below MAR.
* ``skewness``/``kurtosis`` default to population moments (``"moment"`` / ``"excess"``); pandas'
  ``.skew()``/``.kurt()`` correspond to ``method="sample"`` / ``"sample_excess"``.
* ``var``/``cvar`` return a (normally negative) return quantile, i.e. loss expressed as a return.
  ``method="modified"`` is the Cornish-Fisher expansion.
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np
import pandas as pd

from paris._core import (  # noqa: F401
    _cdf,
    _central,
    _downside,
    _es_series,
    _pdf,
    _ppf,
    _std_moment,
    _var_series,
    annualize_vol,
    prepare,
    result,
)

__all__ = [
    "cvar",
    "downside_deviation",
    "downside_frequency",
    "gain_deviation",
    "gpd_cvar",
    "gpd_fit",
    "gpd_var",
    "kurtosis",
    "loss_deviation",
    "mean_absolute_deviation",
    "outlier_loss_ratio",
    "outlier_win_ratio",
    "semi_deviation",
    "semi_variance",
    "skewness",
    "tail_ratio",
    "upside_frequency",
    "upside_risk",
    "var",
    "var_backtest",
    "volatility",
]


# --------------------------------------------------------------------------- dispersion
def volatility(returns: Any, periods_per_year: int | None = None, annualize: bool = True,
               ddof: int = 1) -> Any:
    """Standard deviation of returns, annualised with ``sqrt(ppy)``."""
    p = prepare(returns, periods_per_year=periods_per_year if annualize else 1)
    return result(p, lambda s: annualize_vol(s.std(ddof=ddof), p.ppy if annualize else 1))


def _mar_series(mar: Any, index: pd.Index) -> pd.Series:
    """MAR is a PER-PERIOD threshold; a Series is aligned to the returns index."""
    if np.isscalar(mar):
        return pd.Series(float(mar), index=index)
    if isinstance(mar, pd.Series):
        return mar.reindex(index)
    return pd.Series(np.asarray(mar, dtype=float).ravel(), index=index)


def downside_deviation(returns: Any, mar: Any = 0.0, method: str = "full",
                       periods_per_year: int | None = None, annualize: bool = False) -> Any:
    """Downside deviation below a per-period MAR.

    Set ``annualize=True`` to scale by ``sqrt(ppy)`` (the annualised Sortino denominator).
    """
    p = prepare(returns, periods_per_year=periods_per_year if annualize else 1)
    m = _mar_series(mar, p.returns.index)
    return result(p, lambda s: _downside(s, m, method, 2, p.ppy if annualize else 1))


def upside_risk(returns: Any, mar: Any = 0.0, method: str = "full", stat: str = "risk") -> Any:
    """Upside counterpart of downside deviation: ``stat`` in risk/variance/potential."""
    p = prepare(returns, periods_per_year=1)
    m = _mar_series(mar, p.returns.index)

    def fn(s: pd.Series) -> float:
        u = np.maximum(s.values - m.values, 0.0)
        n = len(u) if method == "full" else int((s.values > m.values).sum())
        if method not in ("full", "subset"):
            raise ValueError("method must be 'full' or 'subset'")
        if n == 0:
            return float("nan")
        if stat == "risk":
            return float(math.sqrt(np.sum(u ** 2) / n))
        if stat == "variance":
            return float(np.sum(u ** 2) / n)
        if stat == "potential":
            return float(np.sum(u) / n)
        raise ValueError("stat must be 'risk', 'variance' or 'potential'")
    return result(p, fn)


def semi_deviation(returns: Any) -> Any:
    """Downside deviation below the sample mean, full-sample denominator."""
    p = prepare(returns, periods_per_year=1)
    return result(p, lambda s: _downside(s, pd.Series(s.mean(), index=s.index), "full"))


def semi_variance(returns: Any) -> Any:
    """Squared downside deviation below the mean, SUBSET denominator.

    Note: not the square of :func:`semi_deviation` — the two use different denominators.
    """
    p = prepare(returns, periods_per_year=1)
    return result(p, lambda s: _downside(s, pd.Series(s.mean(), index=s.index), "subset") ** 2)


def gain_deviation(returns: Any) -> Any:
    """Sample standard deviation of the strictly positive returns (gain deviation); NaN with fewer
    than two gains."""
    p = prepare(returns, periods_per_year=1)
    return result(p, lambda s: _side_sd(s.values[s.values > 0]))


def loss_deviation(returns: Any) -> Any:
    """Sample standard deviation of the strictly negative returns (loss deviation); NaN with fewer
    than two losses."""
    p = prepare(returns, periods_per_year=1)
    return result(p, lambda s: _side_sd(s.values[s.values < 0]))


def _side_sd(x: np.ndarray) -> float:
    return float(np.std(x, ddof=1)) if len(x) >= 2 else float("nan")


def mean_absolute_deviation(returns: Any) -> Any:
    p = prepare(returns, periods_per_year=1)
    return result(p, lambda s: float(np.abs(s.values - s.mean()).mean()))


# --------------------------------------------------------------------------- moments
def skewness(returns: Any, method: str = "moment") -> Any:
    """Skewness: ``"moment"`` (population, default), ``"fisher"`` (== pandas ``.skew()``) or
    ``"sample"`` (population sigma scaled by ``n/((n-1)(n-2))``)."""
    p = prepare(returns, periods_per_year=1)

    def fn(s: pd.Series) -> float:
        x, n = s.values, len(s)
        g = _std_moment(x, 3)  # NaN for a constant series (R: 0/0)
        if method == "moment":
            return g
        if method == "fisher":
            return float(math.sqrt(n * (n - 1)) / (n - 2) * g) if n > 2 else float("nan")
        if method == "sample":
            if n <= 2 or math.isnan(g):
                return float("nan")
            return float(np.sum((x - x.mean()) ** 3) / _central(x, 2) ** 1.5 * n / ((n - 1) * (n - 2)))
        raise ValueError("method must be 'moment', 'fisher' or 'sample'")
    return result(p, fn)


def kurtosis(returns: Any, method: str = "excess") -> Any:
    """Kurtosis: ``"excess"`` (population, default), ``"moment"``, ``"sample"`` or
    ``"sample_excess"`` (== pandas ``.kurt()``). ``"fisher"`` is an alias of ``"sample_excess"``
    (algebraically identical)."""
    p = prepare(returns, periods_per_year=1)

    def fn(s: pd.Series) -> float:
        x, n = s.values, len(s)
        k = _std_moment(x, 4)  # NaN for a constant series (R: 0/0)
        if method == "moment":
            return k
        if method == "excess":
            return k - 3.0
        if method in ("sample", "sample_excess", "fisher"):
            if n <= 3 or math.isnan(k):
                return float("nan")
            m4 = np.sum((x - x.mean()) ** 4)
            ks = n * (n + 1) / ((n - 1) * (n - 2) * (n - 3)) * m4 / s.std(ddof=1) ** 4
            return float(ks if method == "sample" else ks - 3 * (n - 1) ** 2 / ((n - 2) * (n - 3)))
        raise ValueError("method must be 'excess', 'moment', 'fisher', 'sample' or 'sample_excess'")
    return result(p, fn)


# --------------------------------------------------------------------------- VaR / ES
def var(returns: Any, confidence: float = 0.95, method: str = "historical",
        interpolation: str = "linear", ddof: int = 0) -> Any:
    """Value at Risk as a return quantile (negative = loss).

    ``method``: ``"historical"`` (empirical quantile, ``interpolation`` as in ``numpy.quantile``;
    ``"linear"`` is Hyndman-Fan type 7), ``"gaussian"`` (``mu + z*sigma``) or ``"modified"``
    (Cornish-Fisher). Parametric methods use the population sigma (``ddof=0``); ``ddof=1`` uses the
    sample sigma. Positive (inverse-risk) values are returned, not replaced by NaN.
    """
    p = prepare(returns, periods_per_year=1)
    return result(p, lambda s: _var_series(s, confidence, method, interpolation, ddof))


def cvar(returns: Any, confidence: float = 0.95, method: str = "historical",
         interpolation: str = "linear", ddof: int = 0, operational: bool = True) -> Any:
    """Conditional VaR / Expected Shortfall: mean return in the tail beyond VaR.

    ``method="modified"`` is the Cornish-Fisher ES of Boudt, Peterson & Croux (2008);
    ``operational=True`` (default) caps it so that ES is never less severe than modified VaR.
    ``method="gaussian_tail"`` is the empirical mean of returns below the gaussian VaR.
    """
    p = prepare(returns, periods_per_year=1)
    return result(p, lambda s: _es_series(s, confidence, method, interpolation, ddof, operational))


expected_shortfall = cvar


# --------------------------------------------------------------------------- tails
def tail_ratio(returns: Any, cutoff: float = 0.95) -> Any:
    """``|q(cutoff) / q(1-cutoff)|`` (tail ratio)."""
    p = prepare(returns, periods_per_year=1)
    return result(p, lambda s: float(abs(s.quantile(cutoff) / s.quantile(1 - cutoff))))


def outlier_win_ratio(returns: Any, quantile: float = 0.99) -> Any:
    """``q(quantile) / mean(positive returns)`` (outlier win ratio)."""
    p = prepare(returns, periods_per_year=1)
    return result(p, lambda s: float(s.quantile(quantile) / s[s > 0].mean()))


def outlier_loss_ratio(returns: Any, quantile: float = 0.01) -> Any:
    """``q(quantile) / mean(negative returns)`` (outlier loss ratio)."""
    p = prepare(returns, periods_per_year=1)
    return result(p, lambda s: float(s.quantile(quantile) / s[s < 0].mean()))


def upside_frequency(returns: Any, mar: float = 0.0) -> Any:
    """Share of periods with return > MAR."""
    p = prepare(returns, periods_per_year=1)
    return result(p, lambda s: float((s > mar).mean()))


def downside_frequency(returns: Any, mar: float = 0.0) -> Any:
    """Share of periods with return < MAR."""
    p = prepare(returns, periods_per_year=1)
    return result(p, lambda s: float((s < mar).mean()))


# --------------------------------------------------------------------------- extreme-value tail
# Peaks over threshold (Balkema & de Haan 1974, Pickands 1975): losses above a high threshold u
# follow a generalised Pareto distribution GPD(shape xi, scale beta). The fit is the maximum
# likelihood estimate by Grimshaw's (1993) reduction to one parameter, theta = xi / beta: for a
# fixed theta the likelihood is maximised by xi(theta) = mean(log(1 + theta * y)), so the search is
# one-dimensional (a dense grid, then golden-section refinement). Tail formulas: McNeil & Frey
# (2000), McNeil, Frey & Embrechts (2015, ch. 5). Pure numpy, deterministic.
_GOLDEN = (math.sqrt(5.0) - 1.0) / 2.0
_GPD_MIN_SHAPE = -0.5  # Smith (1985): below -0.5 the MLE is irregular; the search stays above it


def _gpd_profile(y: np.ndarray, theta: float) -> float:
    """Profile log-likelihood of the GPD at ``theta = xi / beta`` (exponential limit at 0)."""
    n = len(y)
    if theta == 0.0:
        return float(-n * math.log(y.mean()) - n)
    arg = 1.0 + theta * y
    if np.any(arg <= 0.0):
        return float("-inf")
    xi = float(np.mean(np.log(arg)))
    if xi < _GPD_MIN_SHAPE or xi == 0.0:
        return float("-inf") if xi < _GPD_MIN_SHAPE else float(-n * math.log(y.mean()) - n)
    return float(-n * math.log(xi / theta) - n * xi - n)


def _gpd_mle(y: np.ndarray) -> tuple[float, float]:
    """GPD maximum-likelihood ``(shape xi, scale beta)`` for positive excesses ``y``."""
    ymax, ybar = float(y.max()), float(y.mean())
    grid = np.concatenate([
        -np.geomspace(1.0 - 1e-9, 1e-6, 200) / ymax,
        [0.0],
        np.geomspace(1e-6, 1e6, 400) / ybar,
    ])
    ll = np.array([_gpd_profile(y, float(t)) for t in grid])
    i = int(np.argmax(ll))
    lo, hi = float(grid[max(i - 1, 0)]), float(grid[min(i + 1, len(grid) - 1)])
    a, b = lo + (1 - _GOLDEN) * (hi - lo), lo + _GOLDEN * (hi - lo)
    fa, fb = _gpd_profile(y, a), _gpd_profile(y, b)
    for _ in range(200):
        if hi - lo <= 1e-12 * max(abs(lo), abs(hi), 1e-300):
            break
        if fa >= fb:
            hi, b, fb = b, a, fa
            a = lo + (1 - _GOLDEN) * (hi - lo)
            fa = _gpd_profile(y, a)
        else:
            lo, a, fa = a, b, fb
            b = lo + _GOLDEN * (hi - lo)
            fb = _gpd_profile(y, b)
    theta = a if fa >= fb else b
    if _gpd_profile(y, float(grid[i])) > max(fa, fb):
        theta = float(grid[i])
    if theta == 0.0:
        return 0.0, ybar
    xi = float(np.mean(np.log1p(theta * y)))
    return (0.0, ybar) if xi == 0.0 else (xi, xi / theta)


def _gpd_params(s: pd.Series, threshold: float) -> tuple[float, float, float, int, float]:
    """``(u, beta, xi, n_u, zeta)``: loss threshold, GPD scale and shape, exceedance count and
    exceedance probability of the losses ``-s`` above their ``threshold`` quantile."""
    if not 0.0 < threshold < 1.0:
        raise ValueError("threshold must lie strictly between 0 and 1")
    loss = -s.values
    u = float(np.quantile(loss, threshold))
    y = loss[loss > u] - u
    n_u = len(y)
    if n_u < 2 or np.ptp(y) == 0.0:
        return u, float("nan"), float("nan"), n_u, n_u / len(loss)
    xi, beta = _gpd_mle(y)
    return u, beta, xi, n_u, n_u / len(loss)


def _gpd_tail(s: pd.Series, confidence: float, threshold: float, min_exceedances: int,
              es: bool) -> float:
    if not threshold < confidence < 1.0:
        raise ValueError("confidence must lie above threshold and below 1")
    u, beta, xi, n_u, zeta = _gpd_params(s, threshold)
    if n_u < min_exceedances or math.isnan(xi):
        return float("nan")
    alpha = 1.0 - confidence
    if xi == 0.0:
        q = u + beta * math.log(zeta / alpha)
    else:
        q = u + beta / xi * ((alpha / zeta) ** (-xi) - 1.0)
    if not es:
        return -q
    if xi >= 1.0:  # the tail mean is infinite
        return float("nan")
    return -(q + beta - xi * u) / (1.0 - xi)


def gpd_fit(returns: Any, threshold: float = 0.95) -> Any:
    """Generalised Pareto fit to the loss tail (peaks over threshold).

    Losses are ``-returns``; the threshold ``u`` is their ``threshold`` quantile (linear
    interpolation) and the excesses ``loss - u`` of the losses strictly above it are fitted by
    maximum likelihood. Returns, per series, ``threshold`` (``u`` as a positive loss), ``scale``
    (beta), ``shape`` (xi; > 0 is a heavy, power-law tail), ``exceedances`` and ``exceed_prob``
    (exceedances / observations): a Series for one series of returns, a DataFrame (one row per
    column) for several."""
    p = prepare(returns, periods_per_year=1)
    keys = ("threshold", "scale", "shape", "exceedances", "exceed_prob")
    rows = {c: dict(zip(keys, _gpd_params(p.returns[c].dropna(), threshold)))
            for c in p.returns.columns}
    out = pd.DataFrame.from_dict(rows, orient="index", columns=list(keys))
    out["exceedances"] = out["exceedances"].astype(int)
    return out if p.multi else out.iloc[0]


def gpd_var(returns: Any, confidence: float = 0.99, threshold: float = 0.95,
            min_exceedances: int = 30) -> Any:
    """Value at Risk from the generalised Pareto loss tail (negative = loss), as ``var``.

    ``VaR = u + beta / xi * (((1 - confidence) / zeta) ** -xi - 1)`` with ``zeta`` the exceedance
    probability (``u + beta * log(zeta / (1 - confidence))`` when xi = 0). Extrapolates beyond the
    sample, which is its purpose at 99.9 per cent; ``confidence`` must exceed ``threshold``. NaN
    when fewer than ``min_exceedances`` losses lie above the threshold."""
    p = prepare(returns, periods_per_year=1)
    return result(p, lambda s: _gpd_tail(s, confidence, threshold, min_exceedances, es=False))


def gpd_cvar(returns: Any, confidence: float = 0.99, threshold: float = 0.95,
             min_exceedances: int = 30) -> Any:
    """Expected Shortfall from the generalised Pareto loss tail (negative = loss), as ``cvar``.

    ``ES = (VaR + beta - xi * u) / (1 - xi)``; NaN when xi >= 1 (infinite tail mean) or when fewer
    than ``min_exceedances`` losses lie above the threshold."""
    p = prepare(returns, periods_per_year=1)
    return result(p, lambda s: _gpd_tail(s, confidence, threshold, min_exceedances, es=True))



# --------------------------------------------------------------------------- VaR back-test
def _xlogy(x: float, y: float) -> float:
    return 0.0 if x == 0 else x * math.log(y)


def _chi2_sf(x: float, df: int) -> float:
    """Chi-square survival function for 1 or 2 degrees of freedom."""
    if df == 1:
        return math.erfc(math.sqrt(max(x, 0.0) / 2.0))
    if df == 2:
        return math.exp(-max(x, 0.0) / 2.0)
    raise ValueError("df must be 1 or 2")


def _binom_two_sided(k: int, n: int, p: float) -> float:
    """Exact two-sided binomial p-value (minimum-likelihood rule, as ``scipy.stats.binomtest``)."""
    if p in (0.0, 1.0):
        return 1.0 if k == round(n * p) else 0.0
    lp = [math.lgamma(n + 1) - math.lgamma(j + 1) - math.lgamma(n - j + 1)
          + j * math.log(p) + (n - j) * math.log1p(-p) for j in range(n + 1)]
    pmf = np.exp(np.array(lp))
    return float(min(1.0, pmf[pmf <= pmf[k] * (1 + 1e-7)].sum()))


def _backtest(r: np.ndarray, f: np.ndarray, confidence: float) -> dict[str, float]:
    ok = ~(np.isnan(r) | np.isnan(f))
    hit = (r[ok] < f[ok]).astype(int)
    n, x, p = len(hit), int(hit.sum()), 1.0 - confidence
    out = {"observations": n, "breaches": x, "expected": n * p,
           "breach_rate": x / n if n else float("nan")}
    if n == 0:
        nan = float("nan")
        return {**out, "kupiec_lr": nan, "kupiec_p": nan, "binom_p": nan, "ind_lr": nan,
                "ind_p": nan, "cc_lr": nan, "cc_p": nan}
    ph = x / n
    lr_uc = -2.0 * (_xlogy(n - x, 1 - p) + _xlogy(x, p) - _xlogy(n - x, 1 - ph) - _xlogy(x, ph))
    prev, cur = hit[:-1], hit[1:]
    n00 = int(((prev == 0) & (cur == 0)).sum())
    n01 = int(((prev == 0) & (cur == 1)).sum())
    n10 = int(((prev == 1) & (cur == 0)).sum())
    n11 = int(((prev == 1) & (cur == 1)).sum())
    p01 = n01 / (n00 + n01) if n00 + n01 else 0.0
    p11 = n11 / (n10 + n11) if n10 + n11 else 0.0
    p1 = (n01 + n11) / max(n00 + n01 + n10 + n11, 1)
    l0 = _xlogy(n00 + n10, 1 - p1) + _xlogy(n01 + n11, p1)
    l1 = (_xlogy(n00, 1 - p01) + _xlogy(n01, p01) + _xlogy(n10, 1 - p11) + _xlogy(n11, p11))
    lr_ind = max(-2.0 * (l0 - l1), 0.0)
    lr_uc = max(lr_uc, 0.0)
    return {**out, "kupiec_lr": lr_uc, "kupiec_p": _chi2_sf(lr_uc, 1),
            "binom_p": _binom_two_sided(x, n, p), "ind_lr": lr_ind, "ind_p": _chi2_sf(lr_ind, 1),
            "cc_lr": lr_uc + lr_ind, "cc_p": _chi2_sf(lr_uc + lr_ind, 2)}


def var_backtest(returns: Any, var_forecast: Any = None, confidence: float = 0.99,
                 window: int = 250) -> Any:
    """Coverage back-test of a VaR forecast: does the loss exceed it as often as it should?

    A breach is a return below the forecast for that period (both as returns, negative = loss).
    ``var_forecast`` has the shape of ``returns`` and must be known before each period; omitted,
    it is the historical VaR (``var``, linear interpolation) of the previous ``window``
    observations, so the forecast never sees its own period. Returns ``observations``,
    ``breaches``, ``expected``, ``breach_rate``, Kupiec's (1995) unconditional-coverage likelihood
    ratio and p-value (``kupiec_lr``, ``kupiec_p``; chi-square, 1 df), the exact two-sided binomial
    p-value (``binom_p``), Christoffersen's (1998) independence test (``ind_lr``, ``ind_p``) and the
    conditional-coverage test (``cc_lr``, ``cc_p``; 2 df). A Series for one series, a DataFrame
    (one row per column) for several."""
    if not 0.0 < confidence < 1.0:
        raise ValueError("confidence must lie strictly between 0 and 1")
    p = prepare(returns, periods_per_year=1)
    r = p.returns
    if var_forecast is None:
        f = r.rolling(window, min_periods=window).quantile(1 - confidence).shift(1)
    else:
        f = (var_forecast.to_frame() if isinstance(var_forecast, pd.Series)
             else pd.DataFrame(var_forecast)).reindex(r.index)
        f.columns = r.columns
    rows = {c: _backtest(r[c].to_numpy(float), f[c].to_numpy(float), confidence)
            for c in r.columns}
    out = pd.DataFrame.from_dict(rows, orient="index")
    out[["observations", "breaches"]] = out[["observations", "breaches"]].astype(int)
    return out if p.multi else out.iloc[0]
