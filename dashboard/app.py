"""HFTSIM console: Streamlit front end for the simulation.

The left rail is a session manager, grouped by machine. Opening a session shows the screen of the
software that machine really runs (see views_nodes / views_clients):

  noc       ops status page            client-1/2  broker web app (retail)
  colo-a    feed daemon terminal,      client-3    EMS (institution)
            matching engine desktop,   research    post-trade analysis
            HFT engineering consoles
  wan-b     relay terminal

Two ways to run it (run.py does this for you):
  one console per node    HFT_CONSOLE=feed streamlit run dashboard/app.py   -> only that node's screen,
                          no session list, like the screen of that one machine (run.py starts all of
                          them, each on its own port, and opens each in its own browser tab)
  all-in-one              HFT_CONSOLE unset -> session list on the left, any screen in one tab
"""
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

import streamlit as st

CONSOLE = os.environ.get("HFT_CONSOLE", "")          # "" = all-in-one console with the session list
st.set_page_config(page_title=f"{CONSOLE} - hftsim" if CONSOLE else "hftsim", layout="wide",
                   initial_sidebar_state="collapsed" if CONSOLE else "expanded")

import collector
import ui
import views_analytics as va
import views_clients as vc
import views_nodes as vn
from hftsim import config
from hftsim.agents.__main__ import REGISTRY

st.markdown(ui.CSS, unsafe_allow_html=True)
C = collector.shared()
SYMS = list(config.SYMBOLS)

RETAIL = [n for n, cls in REGISTRY.items() if cls.kind != "hft"]
HFT = [n for n, cls in REGISTRY.items() if cls.kind == "hft"]

# machine -> [(view key, label, draw function)]
SESSIONS = {
    "noc": [("overview", "status page", vn.overview)],
    "colo-a": [("feed", "feedd", vn.feed), ("exchange", "match01", vn.exchange)]
              + [(n, f"{n}", lambda n=n: vc.client(n)) for n in HFT],
    "wan-b": [("relay", "relayd", vn.relay)],
}
for n in RETAIL:
    SESSIONS.setdefault(vn.MACHINE.get(n, "client"), []).append((n, n, lambda n=n: vc.client(n)))
SESSIONS["research"] = [("market", "market", None), ("participants", "participants", None),
                        ("cost", "cost & toxicity", None), ("infra", "infrastructure", None)]
ANALYSIS = {"market": va.market, "participants": va.participants, "cost": va.cost, "infra": va.infra}


def sidebar():
    if "view" not in st.session_state:
        st.session_state.view = "overview"
    with st.sidebar:
        st.markdown('<div class="brand">sessions</div>', unsafe_allow_html=True)
        for host, items in SESSIONS.items():
            st.markdown(f'<div class="navh">{host}</div>', unsafe_allow_html=True)
            for key, label, _ in items:
                active = st.session_state.view == key
                if st.button(label, key=f"nav_{key}", type="primary" if active else "secondary", width="stretch"):
                    st.session_state.view = key
                    st.rerun()


@st.fragment(run_every=1.0)
def analysis(key):
    tel = C.latest_tel()
    if not tel or not tel.get("agents") or not all((tel.get("symbols") or {}).get(s, {}).get("mid") for s in SYMS):
        ui.panel("WAITING", ui.notes(["Waiting for the exchange to publish telemetry and for all instruments to quote.",
                                      "Start everything with  start.bat  (or  python run.py)."]))
        return
    ANALYSIS[key](tel)


def single(node):
    """This process is the console of one machine: draw only that node's screen."""
    st.markdown('<style>[data-testid="stSidebar"], [data-testid="stSidebarCollapsedControl"], '
                '[data-testid="stExpandSidebarButton"] {display:none !important;}</style>', unsafe_allow_html=True)
    if node == "research":
        names = {"market": "Market", "participants": "Participants", "cost": "Cost & toxicity", "infra": "Infrastructure"}
        key = st.radio("screen", list(names), horizontal=True, format_func=names.get, key="research_tab",
                       label_visibility="collapsed")
        analysis(key)
        return
    for items in SESSIONS.values():
        for key, _, fn in items:
            if key == node and fn is not None:
                return fn()
    if node == "noc":
        return vn.overview()
    st.error(f"unknown console '{node}'")


if CONSOLE:
    single(CONSOLE)
    st.stop()

sidebar()
view = st.session_state.view
for items in SESSIONS.values():
    for key, _, fn in items:
        if key == view:
            if fn is None:
                analysis(view)
            else:
                fn()
