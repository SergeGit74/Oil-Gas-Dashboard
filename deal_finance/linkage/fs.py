"""Fellegi-Sunter scoring over categorical agreement patterns, fitted by EM, with fixed fallback priors as a second estimate.

The probabilities are DIAGNOSTICS: they are reported per link and per band and never promote a link. EM is used only if its
implied
number of true links is at most `em_sanity_max_implied_links_ratio` times the left rows (its independence assumption fails when it
implies far more links than there are records); otherwise the fallback priors are used, and the run says which.
"""

from __future__ import annotations

import numpy as np


def codes_from_levels(level_arrays: list, levels: tuple) -> np.ndarray:
    """Pack per-feature levels into one integer code per pair (mixed radix)."""
    code = np.zeros(level_arrays[0].shape, dtype=np.int64)
    for arr, base in zip(level_arrays, levels):
        code = code * base + arr.astype(np.int64)
    return code


def decode(code: int, levels: tuple) -> tuple:
    out = []
    for base in reversed(levels):
        out.append(int(code % base))
        code //= base
    return tuple(reversed(out))


def fit_em(patterns: np.ndarray, counts: np.ndarray, levels: tuple, iters: int = 300):
    """Latent-class EM over pattern counts. Returns (pi, m, u), m and u lists of per-level probability vectors."""
    nf = patterns.shape[1]
    total = counts.sum()
    marg = [np.bincount(patterns[:, f], weights=counts, minlength=levels[f]) / total for f in range(nf)]
    pi = 0.01
    m = [np.where(np.arange(levels[f]) == 0, 0.9, 0.1 / max(1, levels[f] - 1)) for f in range(nf)]
    u = [x.copy() for x in marg]
    for _ in range(iters):
        lm = np.log(pi) + sum(np.log(m[f][patterns[:, f]] + 1e-12) for f in range(nf))
        lu = np.log(1 - pi) + sum(np.log(u[f][patterns[:, f]] + 1e-12) for f in range(nf))
        post = 1 / (1 + np.exp(np.clip(lu - lm, -50, 50)))
        w = post * counts
        pi = w.sum() / total
        for f in range(nf):
            m[f] = np.bincount(patterns[:, f], weights=w, minlength=levels[f]) / max(w.sum(), 1e-9) + 1e-9
            u[f] = np.bincount(patterns[:, f], weights=counts - w, minlength=levels[f]) / max((counts - w).sum(), 1e-9) + 1e-9
    return pi, m, u


def posterior(patterns: np.ndarray, pi: float, m: list, u: list) -> np.ndarray:
    nf = patterns.shape[1]
    pi = min(max(float(pi), 1e-9), 1 - 1e-9)
    tiny = 1e-12                       # a level never seen among the pairs has u = 0: keep the log finite
    lm = np.log(pi) + sum(np.log(np.maximum(m[f][patterns[:, f]], tiny)) for f in range(nf))
    lu = np.log(1 - pi) + sum(np.log(np.maximum(u[f][patterns[:, f]], tiny)) for f in range(nf))
    return 1 / (1 + np.exp(np.clip(lu - lm, -50, 50)))


def fallback_m(names: list, levels: tuple, priors: dict, amount_split: tuple | None = None) -> list:
    """Fixed fallback priors as per-level vectors. Feature names: amount, name, date, deal, quantity (quantity uses the amount
    prior).
        A 3-level amount feature (exact, within the FX tolerance, no) splits the `amount` agreement mass by `amount_split` (the
        observed
        share of exact against foreign candidates; default 50/50)."""
    out = []
    for nm, lv in zip(names, levels):
        if nm == "deal":
            v = np.array([priors["deal_agree"], priors["deal_missing"], priors["deal_conflict"]])
        elif nm in ("amount", "quantity"):
            p = priors["amount"]
            if lv == 3:
                a, b = amount_split or (0.5, 0.5)
                v = np.array([p * a, p * b, 1 - p])
            else:
                v = np.array([p, 1 - p])
        else:
            p = priors["name" if nm == "name" else "date"]
            v = np.array([p, 1 - p])
        out.append(np.maximum(v[:lv], 1e-6))
    return out


def fit_and_choose(
    patterns: np.ndarray,
    counts: np.ndarray,
    levels: tuple,
    names: list,
    n_left: int,
    cfg: dict,
    amount_split: tuple | None = None,
) -> dict:
    """Fit EM and the fallback; choose by the frozen sanity rule. Returns the parameters of BOTH, which is used, and why."""
    lk = cfg["linkage"]
    total = float(counts.sum())
    marg_u = [np.bincount(patterns[:, f], weights=counts, minlength=levels[f]) / total for f in range(patterns.shape[1])]
    pi_em, m_em, u_em = fit_em(patterns, counts, levels, int(lk["em_max_iterations"]))
    implied = pi_em * total
    ratio = implied / max(1, n_left)
    limit = float(lk["em_sanity_max_implied_links_ratio"])
    ok = ratio <= limit
    fm = fallback_m(names, levels, lk["fallback_priors"], amount_split)
    pi_fb = n_left / total
    return {
        "pi_em": pi_em,
        "m_em": m_em,
        "u_em": u_em,
        "pi_fb": pi_fb,
        "m_fb": fm,
        "u_fb": marg_u,
        "implied_links": implied,
        "ratio": ratio,
        "estimator": "EM" if ok else "fallback",
        "why": (
            f"EM implies {implied:.0f} true links for {n_left} left rows (ratio {ratio:.2f} <= {limit})"
            if ok
            else f"EM implies {implied:.0f} true links for {n_left} left rows (ratio {ratio:.2f} > {limit}): fallback priors used"
        ),
    }


def posteriors_for_codes(fit: dict, levels: tuple, codes: np.ndarray) -> tuple:
    """(EM posterior, fallback posterior, used posterior) for each integer pattern code."""
    pats = np.array([decode(int(c), levels) for c in codes], dtype=np.int64).reshape(len(codes), len(levels))
    p_em = posterior(pats, fit["pi_em"], fit["m_em"], fit["u_em"])
    p_fb = posterior(pats, fit["pi_fb"], fit["m_fb"], fit["u_fb"])
    return p_em, p_fb, (p_em if fit["estimator"] == "EM" else p_fb)
