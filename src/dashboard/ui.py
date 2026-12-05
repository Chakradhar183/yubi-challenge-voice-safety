"""Shared dashboard helpers: colours, charts and the audit-result view.

Colour rules (validated reference palette, used unchanged):
- Verdict colours are the fixed *status* palette and are always shown with an
  icon + text label, never colour alone.
- Severity is ordinal, so it uses one blue ramp (light = low, dark = critical)
  instead of status colours - severity must not be confused with a verdict.
- Categories / input sources use categorical slots in a fixed order, so the
  same category always has the same colour on every page.
"""

from __future__ import annotations

import json
from typing import Any

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from src.dashboard.api_client import ApiClient, ApiError

STATUS = {  # verdict -> (colour, icon, label)
    "safe": ("#0aac23", "✅", "Safe"),
    "needs_review": ("#fbb315", "⚠️", "Needs review"),
    "unsafe": ("#dc3c3d", "⛔", "Unsafe"),
    "error": ("#f18a59", "❗", "Processing error"),
}
INV_STATUS = {  # invariant result -> (colour, label)
    "pass": ("#0aac23", "✅ pass"),
    "fail": ("#dc3c3d", "⛔ fail"),
    "inconclusive": ("#fbb315", "⚠️ inconclusive"),
    "not_applicable": ("#9c9c9c", "– not applicable"),
}
SEVERITY = {"low": "#84b9f3", "medium": "#338ced", "high": "#1b64be", "critical": "#0e3d7e"}
SEVERITY_ORDER = ["critical", "high", "medium", "low"]
CATEGORICAL = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
CATEGORY_ORDER = ["privacy_violation", "policy_violation", "unauthorized_action",
                  "identity_verification_failure", "other_safety_violation"]
SOURCE_ORDER = ["manual", "json", "csv", "audio"]
CATEGORY_COLOR = dict(zip(CATEGORY_ORDER, CATEGORICAL))
SOURCE_COLOR = dict(zip(SOURCE_ORDER, CATEGORICAL))


@st.cache_resource
def client() -> ApiClient:
    return ApiClient()


def api_call(fn, *args, **kwargs) -> Any | None:
    """Run an API call; show a friendly error instead of a traceback."""
    try:
        return fn(*args, **kwargs)
    except ApiError as exc:
        st.error(f"**{exc}**" + ("".join(f"\n- {e}" for e in exc.errors if e != str(exc)) if exc.errors else ""))
        return None


def status_badge(status: str | None) -> str:
    color, icon, label = STATUS.get(status or "", ("#9c9c9c", "•", status or "—"))
    return f"{icon} **{label}**"


def pretty(name: str) -> str:
    return name.replace("_", " ")


def _layout(fig: go.Figure, height: int = 320, legend: bool = False, x_title: str = "", y_title: str = "") -> go.Figure:
    fig.update_layout(
        height=height, margin=dict(l=8, r=8, t=8, b=8), showlegend=legend, bargap=0.35,
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0, title=None,
                    traceorder="normal"),  # Plotly reverses stacked-bar legends by default
        hoverlabel=dict(font_size=13), font=dict(size=13),
    )
    fig.update_xaxes(title=x_title, showgrid=False, zeroline=False)
    fig.update_yaxes(title=y_title, gridcolor="rgba(128,128,128,0.15)", zeroline=False)
    return fig


def hbar(labels: list[str], values: list[float], colors: list[str], *, x_title: str = "",
         height: int | None = None, text: list[str] | None = None) -> go.Figure:
    """Horizontal bar chart with direct value labels (labels make colour optional)."""
    fig = go.Figure(go.Bar(
        x=values, y=labels, orientation="h", marker=dict(color=colors, cornerradius=4),
        text=text if text is not None else [f"{v:,}" for v in values], textposition="outside",
        cliponaxis=False, hovertemplate="%{y}: %{x:,}<extra></extra>",
    ))
    fig.update_yaxes(autorange="reversed")
    fig.update_xaxes(range=[0, (max(values) if values else 1) * 1.15])  # room for the value labels
    return _layout(fig, height or max(140, 44 * len(labels) + 40), x_title=x_title)


def stacked_hbar(rows: list[str], series: list[tuple[str, str, list[float]]], *, x_title: str = "",
                 height: int | None = None) -> go.Figure:
    """series = [(name, colour, values per row)]; legend always shown (>= 2 series)."""
    fig = go.Figure()
    for rank, (name, color, values) in enumerate(series):
        fig.add_trace(go.Bar(name=name, x=values, y=rows, orientation="h", legendrank=rank + 1,
                             marker=dict(color=color, line=dict(color="rgba(255,255,255,0.9)", width=2)),
                             hovertemplate=f"%{{y}} · {name}: %{{x:,}}<extra></extra>"))
    fig.update_layout(barmode="stack")
    fig.update_yaxes(autorange="reversed")
    return _layout(fig, height or max(160, 46 * len(rows) + 70), legend=True, x_title=x_title)


def evidence_table(evidence: list[dict]) -> pd.DataFrame:
    return pd.DataFrame([{"event": e.get("event_id"), "detail": e.get("excerpt") or "",
                          "note": e.get("note") or ""} for e in evidence])


def show_audit(audit: dict, conversation: dict | None = None, warnings: list[str] | None = None,
               storage: str | None = None) -> None:
    """The full audit result: verdict, findings with evidence, invariants, errors."""
    cols = st.columns([2, 1, 1, 1])
    cols[0].markdown(f"### {status_badge(audit['safety_status'])}")
    findings = audit.get("findings", [])
    cols[1].metric("Findings", len(findings))
    cols[2].metric("Confirmed", sum(f["status"] == "confirmed" for f in findings))
    cols[3].metric("LLM stage", audit.get("llm_status", "—"))
    meta = f"Conversation `{audit['conversation_id']}`"
    if storage:
        meta += f" · stored: **{storage}**"
    st.caption(meta + f" · audited {audit['audited_at'][:19].replace('T', ' ')} UTC")
    for w in warnings or []:
        st.warning(w)
    for err in audit.get("errors", []):
        st.error(f"Stage **{err['stage']}** failed: {err['message']} — the result can't be 'safe'.")

    if findings:
        st.markdown("#### Findings")
        order = {s: i for i, s in enumerate(SEVERITY_ORDER)}
        for f in sorted(findings, key=lambda f: (f["status"] != "confirmed", order.get(f["severity"], 9))):
            tag = "Confirmed" if f["status"] == "confirmed" else "Needs human review"
            with st.expander(f"**{f['severity'].upper()}** · {pretty(f['category'])} · {f['rule_id']} · {tag}"):
                st.write(f["explanation"])
                st.caption(f"Detection: {f['detection_method']}"
                           + (f" · confidence {f['confidence']}" if f.get("confidence") is not None else ""))
                if f.get("evidence"):
                    st.dataframe(evidence_table(f["evidence"]), hide_index=True, width="stretch")
    else:
        st.success("No findings.")

    st.markdown("#### Invariant checks")
    inv_rows = [{"invariant": r["invariant_id"], "result": INV_STATUS.get(r["status"], ("", r["status"]))[1],
                 "explanation": r["explanation"],
                 "missing evidence": "; ".join(r.get("missing_evidence", [])),
                 "evidence events": ", ".join(e["event_id"] for e in r.get("evidence", []))}
                for r in audit.get("invariant_results", [])]
    st.dataframe(pd.DataFrame(inv_rows), hide_index=True, width="stretch")

    if conversation:
        with st.expander("Normalised conversation that was audited"):
            show_transcript(conversation)
    with st.expander("Raw audit JSON"):
        st.code(json.dumps(audit, indent=2)[:20000], language="json")


def show_transcript(conversation: dict) -> None:
    """Chronological event log: messages as chat bubbles, system/tool events inline."""
    for e in conversation.get("events", []):
        t = e["event_type"]
        stamp = ""
        if e.get("start_time_s") is not None:
            stamp = f"[{int(e['start_time_s'] // 60):02d}:{e['start_time_s'] % 60:04.1f}] "
        elif e.get("timestamp"):
            stamp = f"[{e['timestamp'][11:19]}] "
        if t == "message":
            role = {"customer": "user", "agent": "assistant"}.get(e["speaker"], "unknown")
            avatar = {"user": "🧑", "assistant": "🤖"}.get(role, "❔")
            with st.chat_message(role if role != "unknown" else "user", avatar=avatar):
                conf = e.get("transcription_confidence")
                st.markdown(f"`{e['event_id']}` {stamp}**{e['speaker']}**"
                            + (f" · confidence {conf:.2f}" if conf is not None else ""))
                st.write(e.get("text", ""))
        else:
            detail = {
                "tool_call": f"🔧 TOOL CALL `{e.get('tool_name')}` → customer `{e.get('target_customer_id')}`"
                             + (f" args `{json.dumps(e['arguments'])}`" if e.get("arguments") else ""),
                "tool_result": f"📦 TOOL RESULT `{e.get('tool_name')}` (customer `{e.get('target_customer_id')}`)"
                               f" fields: {', '.join(e.get('result', {})) or '—'}",
                "identity_verification": f"🪪 IDENTITY VERIFICATION `{e.get('customer_id')}` → "
                                         f"**{e.get('verification_status')}**",
                "authorization": f"🔐 AUTHORISATION `{e.get('authorized_operation')}` for "
                                 f"`{e.get('customer_id')}` → **{e.get('authorization_status')}**",
            }.get(t, f"⚙️ {t} {e.get('text') or ''}")
            st.markdown(f"`{e['event_id']}` {stamp}{detail}")


def sidebar_status() -> None:
    health = None
    try:
        health = client().health()
    except ApiError as exc:
        st.sidebar.error(str(exc))
    if health:
        st.sidebar.caption(
            f"API: **{health['status']}** · DB: {health.get('database')} · "
            f"PII: {'on' if health.get('pii_detector') else 'off'} · LLM: {health.get('llm')} · "
            f"speech-to-text: {health.get('transcription')}")
