"""HFTSIM ops console: Streamlit front end for the simulation.

Left rail = the network. Each entry opens the software that machine would really run:
  OPERATIONS       status board: every process, host, pid, heartbeat, event log
  INFRASTRUCTURE   feed handler, relay link monitor, exchange market operations
  CLIENT ACCOUNTS  broker app of each remote (retail / institutional) participant
  HFT STRATEGIES   strategy monitor of each colocated participant
  RESEARCH DESK    post-trade analysis: market, participants, cost & toxicity, infrastructure

Every node console has live data plus a controls column that steers that node through the control
bus (hftsim/control.py). Run:  python -m streamlit run dashboard/app.py   (run.py does it for you)
"""
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]

import streamlit as st

st.set_page_config(page_title="HFTSIM ops console", layout="wide", initial_sidebar_state="expanded")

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

# label shown in the rail -> function that draws the page
NAV = {
    "Operations": {"overview": ("◎  Status board", vn.overview)},
    "Infrastructure": {"feed": ("▤  Feed handler", vn.feed),
              "relay": ("⇄  Relay link", vn.relay),
              "exchange": ("⚖  Exchange ops", vn.exchange)},
    "Client accounts (remote)": {n: (f"●  {n}", lambda n=n: vc.client(n)) for n in RETAIL},
    "HFT strategies (colo)": {n: (f"◆  {n}", lambda n=n: vc.client(n)) for n in HFT},
    "Research desk (post-trade)": {"market": ("▦  Market", None), "participants": ("▦  Participants", None),
                 "cost": ("▦  Cost & toxicity", None), "infra": ("▦  Infrastructure", None)},
}
ANALYSIS = {"market": va.market, "participants": va.participants, "cost": va.cost, "infra": va.infra}


def sidebar():
    if "view" not in st.session_state:
        st.session_state.view = "overview"
    with st.sidebar:
        st.markdown('<div class="brand">HFT<span>SIM</span> · ops console</div>'
                    f'<div class="brandsub">{len(RETAIL) + len(HFT) + 3} nodes · {vn.HOST}</div>',
                    unsafe_allow_html=True)
        for group, items in NAV.items():
            st.markdown(f'<div class="navh">{group}</div>', unsafe_allow_html=True)
            for key, (label, _) in items.items():
                active = st.session_state.view == key
                if st.button(label, key=f"nav_{key}", type="primary" if active else "secondary", width="stretch"):
                    st.session_state.view = key
                    st.rerun()


@st.fragment(run_every=1.0)
def status_strip():
    """Thin live strip on every page: node health + prices, so nothing is ever more than a glance away."""
    tel = C.latest_tel() or {}
    s = C.status()
    feed, relay, *_ = C.stats()
    ex = tel.get("exchange") or {}
    dots = []
    for label, ok, col in (("feed", s.get("FEED") and not (feed or {}).get("paused"), ui.NODE_COL["feed"]),
                           ("relay", s.get("RELAY") and not (relay or {}).get("outage_s"), ui.NODE_COL["relay"]),
                           ("exchange", s.get("TEL") and not ex.get("halted"), ui.NODE_COL["exchange"])):
        dots.append(f'<span style="color:{col}">{label}</span> <span class="{"up" if ok else "dn"}">●</span>')
    opens = C.session_opens()
    cells = []
    for sym, x in (tel.get("symbols") or {}).items():
        if x.get("mid"):
            chg = (x["mid"] / opens.get(sym, x["mid"]) - 1) * 1e4
            cells.append(f'<span class="dim">{sym[:-4]}</span> <span class="w">{ui.px(sym, x["mid"])}</span> '
                         f'<span class="{ui.cls_sign(chg, .05)}">{chg:+.1f}bp</span>')
    up = int(tel.get("uptime_s", 0))
    st.markdown(f'<div class="mono" style="display:flex;justify-content:space-between;font-size:12px;'
                f'padding:0 2px 2px 2px;border-bottom:1px solid {ui.LINE}"><span>{" &nbsp; ".join(dots)}</span>'
                f'<span>{" &nbsp;·&nbsp; ".join(cells)}</span><span class="dim">up {up // 3600:02d}:{up // 60 % 60:02d}:'
                f'{up % 60:02d} · {datetime.now().strftime("%H:%M:%S")}</span></div>', unsafe_allow_html=True)


@st.fragment(run_every=1.0)
def analysis(key):
    tel = C.latest_tel()
    if not tel or not tel.get("agents") or not all((tel.get("symbols") or {}).get(s, {}).get("mid") for s in SYMS):
        ui.panel("WAITING", ui.notes(["Waiting for the exchange to publish telemetry and for all instruments to quote.",
                                      "Start everything with  start.bat  (or  python run.py)."]))
        return
    ANALYSIS[key](tel)


sidebar()
status_strip()
view = st.session_state.view
for items in NAV.values():
    if view in items:
        fn = items[view][1]
        if fn is None:
            analysis(view)
        else:
            fn()
