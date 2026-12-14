# ruff: noqa: E501
"""Deal Finance page: portfolio, margin walk, data quality, reconciliation, forecast, anomaly review, exposure and cash, method. SYNTHETIC DATA ONLY.
A thin shell: every figure comes from finance_views (pure functions) over the `latest` published run or the committed snapshot (finance_source). Read-only."""
import altair as alt
import pandas as pd
import streamlit as st

import auth
import demo_mode
import finance_source as fsrc
from finance_views import views as V
from finance_views import wording as W

st.set_page_config(page_title="Deal Finance | Oil & Gas Morning Intelligence", layout="wide")
auth.require_login()
demo_mode.start_page()

st.title("Deal Finance")
st.warning(W.SYNTH)
src = fsrc.choose()
if src.kind == "none":
    st.info("No finance run has been published yet and no finance snapshot is available. " + (src.problem or ""))
    st.stop()
m = fsrc.manifest(src)
res = fsrc.results(src)
age = fsrc.age_hours(m)
st.caption(f"Source: {'live: latest published run' if src.kind == 'live' else 'frozen snapshot'} | run {m['run_id']} | desk day {m['desk_day']} | code {m['code_version']}")
if src.kind == "live" and age is not None and age > 36:
    st.warning(f"This run is {age:.0f} hours old: the finance refresh may be stale or failing.")

pnl_view, pnl_def = fsrc.table(src, "deal_pnl_view"), fsrc.pnl_snapshot(src)
if pnl_view.empty:
    pnl_view = pnl_def
n_w = int((m.get("withheld") or {}).get("n_withheld", 0))
tabs = st.tabs(["Portfolio", "Margin Walk", "Data Quality", "Reconciliation", "Forecast", "Anomaly Review", "Exposure and Cash", "Method and Data"])


def banner():
    if n_w:
        st.info(W.WITHHELD.format(n=n_w))


with tabs[0]:
    banner()
    dt = V.deal_table(pnl_view, pnl_def)
    dist = V.distribution(dt)
    if dist:
        c = st.columns(3)
        c[0].metric("Median margin per tonne (USD)", f"{dist['median_margin_per_tonne']:,.2f}")
        c[1].metric("Deals with a negative margin", f"{dist['negative']:,} of {dist['deals']:,} ({dist['share_negative']:.0%})")
        c[2].metric("Deals not yet final", f"{dist['not_final']:,}")
        st.caption("Early-lifecycle deals carry cost before revenue, so some negative margins are timing, not loss. Some are data damage: the table below is sorted by revenue (largest first), not by margin.")
        pm = res.get("portfolio", {})
        if pm:
            st.caption(f"Measured on synthetic worlds: {pm['median_error_text']}; share of deals within 0.25 USD/t of the clean world: "
                       + "; ".join(f"{r['profile']} {r['deals']} of {r['of']}" for r in res.get("data_quality", {}).get("deal_level_within_tolerance", []) if r["state"].startswith("cleaned + re-link")) + ".")
    t = V.totals(dt)
    if t:
        c = st.columns(4)
        c[0].metric("Deals", f"{t['deals']:,}")
        c[1].metric("Loaded tonnes", f"{t['quantity_mt']:,.0f}")
        c[2].metric("Revenue (USD)", f"{t['revenue']:,.0f}")
        c[3].metric("Summed gross margin (USD), a fragile total", f"{t['gross_margin']:,.0f}")
        if t["changed_by_withholding"]:
            st.caption(f"{t['changed_by_withholding']} deals have a different margin because of the withheld postings.")
    st.warning(res.get("portfolio_totals", {}).get("text", ""))
    st.dataframe(dt, width="stretch", hide_index=True)

with tabs[1]:
    banner()
    walk = m.get("walk", {})
    if walk.get("status") != "computed" or not walk.get("deals"):
        st.info("Margin walk not available for this run: no deal matching the TERM-0001 scenario was found in the cleaned trades.")
    else:
        d = walk["deals"][0]
        st.subheader(f"Deal {d['deal_id']} (TERM-0001 scenario): from the booked netback to the final netback")
        st.write(V.walk_sentence(d))
        if d["entry_netback"] < 0 or d["final_netback"] < 0:
            st.caption("A negative netback means the cost lines in this run are large compared with the sale lots: remaining data damage in the cleaned costs, not a trading result.")
        wf = V.waterfall(d)
        lo, hi = min(wf["start"].min(), wf["end"].min()), max(wf["start"].max(), wf["end"].max())
        colour = alt.Color("colour:N", scale=alt.Scale(domain=["booked/final", "decrease", "increase", "no change"], range=["#4f81bd", "#c0504d", "#7a9a3a", "#9e9e9e"]), legend=alt.Legend(title=None))
        base = alt.Chart(wf).encode(x=alt.X("step:N", sort=None, title=None, axis=alt.Axis(labelAngle=-45)))
        bars = base.mark_bar().encode(y=alt.Y("start:Q", scale=alt.Scale(domain=[min(0, lo) - 1, hi + 1]), title="USD per tonne"), y2="end:Q", color=colour, tooltip=["step", "delta", "end"])
        labels = base.mark_text(dy=-6, fontSize=11).encode(y="end:Q", text="label:N")
        chart = bars + labels
        st.altair_chart(chart, width="stretch")
        st.dataframe(wf.round(2), hide_index=True, width="stretch")
        st.subheader("What supports each step")
        st.caption(W.STATUS_DEFINITION)
        st.dataframe(V.status_table(d), hide_index=True, width="stretch")
        if V.adds_up(d):
            st.info(f"The bridge adds up in this run (residual {d['residual']:+.2f} USD/t). That is arithmetic only: the steps are not checked against the truth, and this is one run on one synthetic world.")
        else:
            st.warning(f"The bridge does not add up in this run: {d['residual']:+.2f} USD/t is unexplained; the Unexplained bar above is real, not rounded away.")
        st.caption(W.BRIDGE_VS_CLOSES)
    fx_ = res.get("walk_failure_example", {})
    if fx_:
        st.subheader(fx_["title"])
        st.caption(fx_["text"])
        st.dataframe(V.failure_example(res), hide_index=True, width="stretch")
    st.subheader("Walks that close on cleaned data, across synthetic worlds (evaluation definition)")
    st.caption(res.get("walks_closing", {}).get("text", ""))
    st.dataframe(V.across_worlds(res), hide_index=True, width="stretch")

with tabs[2]:
    st.subheader("Defect profile of this run (what the cleaning changed or flagged)")
    prof = V.profile_display(fsrc.table(src, "dq_profile"))
    st.dataframe(prof, hide_index=True, width="stretch", height=min(36 * (len(prof) + 1) + 4, 620))
    q = fsrc.table(src, "review_queue")
    st.subheader("Review queue by kind")
    st.dataframe(V.queue_kinds(q), hide_index=True, width="stretch")
    st.subheader("Name strings to review (one row per distinct string)")
    st.caption("Bands, not probabilities: a proposed canonical name with a confidence band. Read-only.")
    st.dataframe(V.review_by_name(q), hide_index=True, width="stretch")
    st.subheader("Measured on synthetic worlds where the truth is known")
    dq = res.get("data_quality", {})
    st.caption(dq.get("text", ""))
    st.dataframe(pd.DataFrame([{"profile": r["profile"], "state": r["state"], "deals within tolerance": f"{r['deals']} of {r['of']}"} for r in dq.get("deal_level_within_tolerance", [])]), hide_index=True, width="stretch")
    rl = dq.get("relink")
    if rl:
        st.write(f"Line re-linking: {rl['right']} of {rl['changes']} changes right; {rl['orphans_right']} of {rl['orphans']} orphan lines re-linked right.")

with tabs[3]:
    rv = V.recon_view(fsrc.table(src, "recon_layers").drop(columns=["top_break_reasons"], errors="ignore"), m)
    st.dataframe(V.recon_layers_display(rv["layers"]), hide_index=True, width="stretch")
    if rv["gl_allowed"]:
        st.write(rv["gl_text"])
        st.write(res.get("recon_gl_note", {}).get("text", ""))
        st.dataframe(V.recon_items_display(fsrc.table(src, "recon_to_gl_items")), hide_index=True, width="stretch")
    else:
        st.info(rv["gl_text"])

with tabs[4]:
    fc = fsrc.table(src, "forecasts")
    st.caption("A forecast of synthetic data. It is not evidence of what a model would earn on a real ledger; no value is claimed.")
    st.caption("Amount series: accuracy is bounded by data damage (cleaned versus clean-world error, below).")
    names = V.forecast_series(fc)
    if not names:
        st.info("No forecast in this run (not enough history).")
    else:
        pick = st.selectbox("Series", names)
        f = V.forecast_frame(fc, pick)
        st.write(V.forecast_explain(fc, pick))
        hist, fcf = V.forecast_chart_frames(fc, fsrc.table(src, "forecast_history"), pick)
        if hist.empty:
            st.caption("The last 28 days of actuals are not in this run's tables; only the forecast is shown.")
        band = alt.Chart(fcf).mark_area(opacity=0.25, color="#4f81bd").encode(x=alt.X("date:T", title=None), y=alt.Y("lo:Q", title="value"), y2="hi:Q")
        line_f = alt.Chart(fcf).mark_line(strokeDash=[5, 3], color="#4f81bd").encode(x="date:T", y="pred:Q", tooltip=["date:T", "pred:Q", "lo:Q", "hi:Q"])
        layers = [band, line_f]
        if not hist.empty:
            layers.insert(0, alt.Chart(hist).mark_line(color="#333333").encode(x="date:T", y="actual:Q", tooltip=["date:T", "actual:Q"]))
        st.altair_chart(alt.layer(*layers), width="stretch")
        st.caption("Black line: the last 28 days of actuals (first release). Dashed line: the forecast. Shaded band: the 80% interval; its lower edge is clipped at 0 for count and amount series.")
        st.dataframe(fcf[["target_date", "pred", "lo", "hi", "model", "interval_basis"]], hide_index=True, width="stretch")
        if pick == "inv_paid_amount":
            st.write("Cash timing is explained down to the invoice: the model expects each open invoice to be paid on a day drawn from the vendor's own payment-delay history (or all vendors if the vendor has too few). Open invoices are listed on the Exposure and Cash tab.")
    fr = res.get("forecast", {})
    st.subheader("Measured on synthetic worlds")
    st.write(fr.get("weekday_pattern", {}).get("text", ""))
    st.dataframe(pd.DataFrame([{"class": v["class"], "improvement over seasonal naive": f"{v['improvement_pct']}%", "needs": f"{v['needs_pct']}%", "verdict": v["verdict"]} for v in fr.get("value_claim", [])]), hide_index=True, width="stretch")
    st.write(fr.get("damage_bound", {}).get("text", ""))
    st.write(fr.get("cash_timing", {}).get("text", ""))

with tabs[5]:
    st.caption(W.CANDIDATE)
    a = fsrc.table(src, "anomalies")
    if a.empty:
        st.info("No candidates in this run.")
    else:
        c = st.columns(2)
        types = c[0].multiselect("Type", sorted(a["anomaly_type"].unique()))
        pr = c[1].multiselect("Priority", ["High", "Medium", "Low"])
        st.dataframe(V.anomaly_candidates(a, types, pr), hide_index=True, width="stretch")
    st.subheader("How well each rule found the planted cases (fresh synthetic worlds, scored once)")
    st.dataframe(pd.DataFrame([{"rule": r["label"], "found of planted": f"{r['found']} of {r['of']}", "line": r["line"], "verdict": r["verdict"], "note": r["note"]} for r in res.get("anomaly_realistic", [])]), hide_index=True, width="stretch")
    st.write("Planted impact captured: with R8 " + res.get("anomaly_impact", {}).get("with_r8", "") + "; without R8 " + res.get("anomaly_impact", {}).get("without_r8", "") + ".")
    st.caption("Stress profile (reported, not a rule):")
    st.dataframe(pd.DataFrame([{"rule": r["label"], "found of planted": f"{r['found']} of {r['of']}", "verdict": r["verdict"]} for r in res.get("anomaly_stress", [])]), hide_index=True, width="stretch")

with tabs[6]:
    banner()
    op = fsrc.table(src, "open_invoices")
    st.subheader("Open invoices by vendor and age (USD)")
    st.caption(W.LOOKALIKES)
    st.dataframe(V.open_by_vendor(op), hide_index=True, width="stretch")
    st.subheader("Vendor name variants not yet resolved")
    st.caption("Name variants not yet resolved are listed separately.")
    st.dataframe(V.unresolved_vendors(op), hide_index=True, width="stretch")
    st.subheader("Expected cash paid out, next 7 days (cash timing model)")
    co = V.cash_out(fsrc.table(src, "forecasts"))
    if len(co):
        st.bar_chart(co.set_index("target_date")["pred"].astype(float))
    st.caption("Payment and timing candidates (R9) are switched off in this run.")

with tabs[7]:
    st.write(W.SYNTH)
    st.write("The data are produced by a generator with known defects; the cleaning, linking, P&L, forecast and anomaly code were scored against that known truth. A real ledger will be worse.")
    st.subheader("Known limitations")
    for line in W.LIMITS:
        st.write("- " + line)
    st.write(W.NOT_BUILT)
    st.write(W.BRIDGE_VS_CLOSES)
    fx_ = res.get("walk_failure_example", {})
    if fx_:
        st.subheader(fx_["title"])
        st.caption(fx_["text"])
        st.dataframe(V.failure_example(res), hide_index=True, width="stretch")
    st.subheader("Walks that close on cleaned data, across synthetic worlds (evaluation definition)")
    st.dataframe(V.across_worlds(res), hide_index=True, width="stretch")
    st.subheader("This run")
    st.json({k: m.get(k) for k in ("run_id", "desk_day", "code_version", "config_hash", "seed", "status")})
    st.write(res.get("about", ""))
