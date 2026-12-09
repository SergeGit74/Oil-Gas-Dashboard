"""Subset-sum assignment of a payment to open postings: meet in the middle over at most `cap` candidates.

A candidate list longer than the cap is truncated to the `cap` nearest in time and the truncation is COUNTED by the caller (a
cap hit),
not skipped. Up to `solutions` equal-sum subsets are returned: two means the assignment is ambiguous.
"""

from __future__ import annotations


def _sums(items: list, offset: int) -> dict:
    out: dict = {}
    for mask in range(1 << len(items)):
        s, idx = 0, []
        for b in range(len(items)):
            if mask >> b & 1:
                s += items[b]
                idx.append(offset + b)
        out.setdefault(s, []).append(tuple(idx))
    return out


def subset_sum(amounts_cents: list, target_cents: int, solutions: int = 2) -> list:
    """Index tuples (non-empty subsets) of `amounts_cents` summing to `target_cents`; at most `solutions` of them."""
    n = len(amounts_cents)
    if n == 0 or target_cents <= 0:
        return []
    h = n // 2
    left, right = _sums(amounts_cents[:h], 0), _sums(amounts_cents[h:], h)
    found: list = []
    for s, ls in left.items():
        for rs in right.get(target_cents - s, []):
            for lidx in ls:
                combo = lidx + rs
                if combo and combo not in found:
                    found.append(combo)
                    if len(found) >= solutions:
                        return found
    return found


def truncate_nearest(indices: list, distance: list, cap: int) -> tuple:
    """(kept indices, truncated?): the `cap` indices with the smallest distance, ties by original order."""
    if len(indices) <= cap:
        return list(indices), False
    order = sorted(range(len(indices)), key=lambda k: (distance[k], k))[:cap]
    return [indices[k] for k in sorted(order)], True
