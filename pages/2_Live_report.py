"""Live report page: password-gated, on-demand collection + brief, optionally emailed to an address typed here.

Runs the pipeline in a subprocess (see live_mode.py), so it works from the read-only demo deployment too and
never writes to the demo snapshot. Spends API money, so it is off unless LIVE_REPORT_PASSWORD is set."""
import streamlit as st

import auth
import config
import live_mode

st.set_page_config(page_title="Live report | Oil & Gas Morning Intelligence", layout="wide")
auth.require_login()  # the dashboard password, if one is set
# No demo_mode.start_page() here: its "frozen snapshot, nothing is live" banner would contradict this page.

live_mode.hide_nav_link_if_disabled()
st.title("Live report")
if not live_mode.enabled():
    st.info("The live report is not enabled on this deployment. Set LIVE_REPORT_PASSWORD to turn it on.")
    st.stop()
st.caption("Collects today's news and writes a verified, evaluated brief on demand. "
           "AI-generated content, not investment advice.")
if not auth.live_unlocked():
    st.stop()

missing = live_mode.missing_keys()
if missing:
    st.error("This deployment is missing API settings: " + ", ".join(missing))
    st.stop()

st.write(f"A report costs about $0.11 and takes a few minutes. Limit: {config.LIVE_MAX_PER_DAY} a day, "
         f"{config.LIVE_COOLDOWN_MIN} minutes apart, for everyone together.")
if st.button("Generate live report", key="live_generate"):
    with st.spinner("Collecting news and writing the brief (a few minutes)..."):
        result = live_mode.run_report()
    st.session_state["live_result"] = result
    st.session_state.pop("live_email_msg", None)

result = st.session_state.get("live_result")
if result:
    if not result["ok"]:
        st.error(result["error"])
    else:
        brief = result["brief"]
        if result["status"] == "published":
            st.success(f"Published. Groundedness {brief['groundedness']:.2f}.")
        else:
            st.warning("Held for review: this brief failed its checks. Read it with care; it cannot be emailed.")
        st.markdown(brief["text"])
        if live_mode.email_available():
            st.subheader("Email this report")
            with st.form("live_email_form"):
                address = st.text_input("Send to (one email address)")
                send = st.form_submit_button("Send", disabled=result["status"] != "published")
            if send:
                ok, message = live_mode.send_report(brief, result["status"], address)
                st.session_state["live_email_msg"] = (ok, message)
            msg = st.session_state.get("live_email_msg")
            if msg:
                (st.success if msg[0] else st.error)(msg[1])
