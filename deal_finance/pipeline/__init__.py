# ruff: noqa: E501
"""Phase 6: the finance refresh (one run per desk day) and its publish gate. SYNTHETIC DATA ONLY.

This package is imported only by the CHILD process (jobs/run_finance_refresh.py): it pulls in pandas, DuckDB, scikit-learn and statsmodels, none of which the
scheduler process or the dashboard image may load. The scheduler side (jobs/finance_hook.py) never imports it.
"""
