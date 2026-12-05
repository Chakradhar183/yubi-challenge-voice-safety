from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import streamlit as st

from src.dashboard import views
from src.dashboard.ui import sidebar_status

st.set_page_config(page_title="Voice Agent Safety Auditor", page_icon="🛡️", layout="wide")

pages = [
    st.Page(views.overview, title="Overview", icon="📊", default=True),
    st.Page(views.test_conversation, title="Test a Conversation", icon="🧪", url_path="test"),
    st.Page(views.monitoring, title="Conversation Monitoring", icon="🗂️", url_path="monitoring"),
    st.Page(views.violations, title="Violation Detection", icon="🚨", url_path="violations"),
    st.Page(views.invariants, title="Invariant Verification", icon="✅", url_path="invariants"),
    st.Page(views.performance, title="Performance Analytics", icon="⏱️", url_path="performance"),
    st.Page(views.reports, title="Audit Reports", icon="📥", url_path="reports"),
]
st.sidebar.title("🛡️ Safety Auditor")
st.sidebar.caption("AI voice-agent safety auditing & invariant verification")
nav = st.navigation(pages)
sidebar_status()
nav.run()
