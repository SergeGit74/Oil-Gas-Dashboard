"""Probabilistic linkage between the cleaned source tables (checkpoint 3c).

Imports neither the generator nor the truth stores (tests/finance enforce it): a linker sees only standardised data, the ledger
and
the market layer's FX table. Bands are RULE-GATED; probabilities are diagnostics (see config/quality.yaml, `linkage`).
"""
