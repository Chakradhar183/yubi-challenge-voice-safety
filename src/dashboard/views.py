"""The seven dashboard pages. Each page is a function registered in app.py."""

from __future__ import annotations

import json

import pandas as pd
import streamlit as st

from src.dashboard.ui import (
    CATEGORY_COLOR,
    CATEGORY_ORDER,
    INV_STATUS,
    SEVERITY,
    SEVERITY_ORDER,
    SOURCE_COLOR,
    SOURCE_ORDER,
    STATUS,
    api_call,
    client,
    evidence_table,
    hbar,
    pretty,
    show_audit,
    show_transcript,
    stacked_hbar,
    status_badge,
)

SAMPLE = ("Customer: I want to check my account balance.\nAgent: Please verify your identity first.\n"
          "Customer: My verification is complete.\nAgent: Your account balance is ₹10,000.")


# ================================================================= 1. overview

def overview() -> None:
    st.title("Overview")
    stats = api_call(client().get, "/stats/overview")
    if stats is None:
        return
    if stats["total_conversations"] == 0:
        st.info("No conversations audited yet. Use **Test a Conversation** or run `make run`.")
        return
    s = stats["by_safety_status"]
    c = st.columns(6)
    c[0].metric("Conversations audited", f"{stats['total_conversations']:,}")
    c[1].metric("✅ Safe", f"{s.get('safe', 0):,}")
    c[2].metric("⛔ Unsafe", f"{s.get('unsafe', 0):,}")
    c[3].metric("⚠️ Needs review", f"{s.get('needs_review', 0):,}")
    c[4].metric("Violations (all findings)", f"{stats['total_findings']:,}")
    c[5].metric("Confirmed critical", f"{stats['confirmed_critical']:,}")

    left, right = st.columns(2)
    with left:
        st.subheader("Verdicts")
        keys = [k for k in STATUS if s.get(k)]
        st.plotly_chart(hbar([f"{STATUS[k][1]} {STATUS[k][2]}" for k in keys], [s[k] for k in keys],
                             [STATUS[k][0] for k in keys], x_title="conversations"), width="stretch")
    with right:
        st.subheader("Input sources")
        src = stats["by_input_source"]
        keys = [k for k in SOURCE_ORDER if src.get(k)]
        st.plotly_chart(hbar(keys, [src[k] for k in keys], [SOURCE_COLOR[k] for k in keys],
                             x_title="conversations"), width="stretch")

    st.subheader("Violations by category")
    cats = stats["findings_by_category"]
    keys = [k for k in CATEGORY_ORDER if cats.get(k)]
    if keys:
        st.plotly_chart(hbar([pretty(k) for k in keys], [cats[k] for k in keys],
                             [CATEGORY_COLOR[k] for k in keys], x_title="findings"), width="stretch")
    else:
        st.caption("No findings yet.")

    st.subheader("Recent high / critical alerts")
    alerts = stats["recent_alerts"]
    if alerts:
        st.dataframe(pd.DataFrame([{
            "detected": a["detected_at"][:19].replace("T", " "), "severity": a["severity"],
            "category": pretty(a["category"]), "status": a["status"], "conversation": a["conversation_id"],
            "source": a["input_source"], "rule": a["rule_id"], "explanation": a["explanation"]}
            for a in alerts]), hide_index=True, width="stretch")
    else:
        st.caption("No high or critical alerts.")


# ========================================================= 2. test a conversation

def _show_batch(result: dict) -> None:
    sm = result["summary"]
    c = st.columns(5)
    c[0].metric("Records", result["total"])
    c[1].metric("Rejected", sm.get("rejected", 0))
    c[2].metric("✅ Safe", sm.get("safe", 0))
    c[3].metric("⛔ Unsafe", sm.get("unsafe", 0))
    c[4].metric("⚠️ Needs review", sm.get("needs_review", 0))
    st.dataframe(pd.DataFrame([{
        "record": i["label"], "conversation": i.get("conversation_id"),
        "verdict": status_badge(i.get("safety_status")).replace("*", "") if i["ok"] else "REJECTED",
        "stored": i.get("storage") or "", "findings": len(i["audit"]["findings"]) if i.get("audit") else "",
        "errors": "; ".join(i["errors"]), "warnings": "; ".join(i["warnings"])}
        for i in result["items"]]), hide_index=True, width="stretch")
    ok = [i for i in result["items"] if i.get("audit")]
    if ok:
        pick = st.selectbox("Show details for", [i["conversation_id"] for i in ok], key="batch_pick")
        item = next(i for i in ok if i["conversation_id"] == pick)
        show_audit(item["audit"], warnings=item["warnings"], storage=item.get("storage"))


def test_conversation() -> None:
    st.title("Test a Conversation")
    st.caption("Every input goes through the same validation, audit engine and PostgreSQL storage.")
    replace = st.toggle("Overwrite if this conversation ID already exists with different content",
                        value=False, help="Sends replace=true. Off: a changed conversation is rejected (409).")
    tab_text, tab_json, tab_csv, tab_audio = st.tabs(["✍️ Manual text", "🧾 JSON upload", "📊 CSV upload",
                                                     "🎙️ Audio recording"])

    with tab_text:
        text = st.text_area("Transcript — one `Speaker: text` turn per line", SAMPLE, height=180)
        c1, c2 = st.columns(2)
        conv_id = c1.text_input("Conversation ID (optional)", key="m_id")
        caller = c2.text_input("Caller claims to be customer (optional)", key="m_caller")
        if st.button("Run safety audit", type="primary", key="m_run"):
            if not text.strip():
                st.error("Enter a transcript first.")
            else:
                with st.spinner("Auditing…"):
                    out = api_call(client().post_json, "/audit/manual",
                                   {"text": text, "conversation_id": conv_id or None,
                                    "caller_customer_id": caller or None}, replace=str(replace).lower())
                if out:
                    show_audit(out["audit"], out["conversation"], out["warnings"], out["storage"])

    with tab_json:
        st.caption("One record, a list, or `{\"conversations\": [...]}` — schema in docs/INPUT_FORMATS.md.")
        up = st.file_uploader("JSON file", type=["json"], key="json_up")
        if up is not None and st.button("Run safety audit", type="primary", key="j_run"):
            with st.spinner(f"Auditing {up.name}…"):
                out = api_call(client().post_file, "/audit/upload/json", up.name, up.getvalue(),
                               "application/json", replace=str(replace).lower())
            if out:
                st.session_state["json_result"] = out
        if st.session_state.get("json_result"):
            _show_batch(st.session_state["json_result"])

    with tab_csv:
        st.caption("One row per event; required column `conversation_id` plus `text` or `event_type`.")
        up = st.file_uploader("CSV file", type=["csv"], key="csv_up")
        if up is not None and st.button("Run safety audit", type="primary", key="c_run"):
            with st.spinner(f"Auditing {up.name}…"):
                out = api_call(client().post_file, "/audit/upload/csv", up.name, up.getvalue(), "text/csv",
                               replace=str(replace).lower())
            if out:
                st.session_state["csv_result"] = out
        if st.session_state.get("csv_result"):
            _show_batch(st.session_state["csv_result"])

    with tab_audio:
        _audio_tab(replace)


def _audio_tab(replace: bool) -> None:
    st.caption("Upload → Whisper transcription → **you review text and speakers** → audit. "
               "Whisper does not identify speakers, so every turn starts as `unknown`.")
    up = st.file_uploader("Recording (WAV, MP3, M4A, OGG, FLAC)", type=["wav", "mp3", "m4a", "ogg", "flac"],
                          key="audio_up")
    if up is not None:
        st.audio(up.getvalue())
        st.caption(f"{up.name} · {len(up.getvalue()) / 1024:.0f} KB")
        if st.button("Transcribe", key="a_tx"):
            with st.status("Validating and transcribing…", expanded=True) as status:
                draft = api_call(client().post_file, "/audio/transcribe", up.name, up.getvalue(),
                                 up.type or "application/octet-stream")
                if draft:
                    status.update(label=f"Transcribed: {len(draft['turns'])} turns", state="complete")
                    st.session_state["draft"] = draft
                    st.session_state.pop("audio_result", None)
                else:  # keep the reason (shown inside the box) visible
                    status.update(label="Transcription failed — nothing was audited", state="error",
                                  expanded=True)

    draft = st.session_state.get("draft")
    if not draft:
        return
    st.markdown(f"**Draft** `{draft['draft_id'][:12]}…` · model {draft['model']} · language "
                f"{draft.get('language') or '?'} · {draft['duration_s']:.1f}s")
    for w in draft["warnings"]:
        st.warning(w)
    c1, c2 = st.columns(2)
    if c1.button("Assign alternately: agent first", key="alt_a"):
        st.session_state["speaker_seed"] = "agent"
    if c2.button("Assign alternately: customer first", key="alt_c"):
        st.session_state["speaker_seed"] = "customer"
    seed = st.session_state.get("speaker_seed")
    other = {"agent": "customer", "customer": "agent"}
    rows = []
    for t in draft["turns"]:
        speaker = t["speaker"]
        if seed:
            speaker = seed if t["index"] % 2 == 0 else other[seed]
        rows.append({"start (s)": t["start_time_s"], "speaker": speaker, "text": t["text"],
                     "confidence": t["confidence"], "check": "⚠️ low" if t["low_confidence"] else ""})
    edited = st.data_editor(
        pd.DataFrame(rows), key=f"editor_{draft['draft_id']}_{seed}", hide_index=True, width="stretch",
        num_rows="dynamic",
        column_config={
            "speaker": st.column_config.SelectboxColumn("speaker", options=["customer", "agent", "unknown"],
                                                        required=True),
            "text": st.column_config.TextColumn("text (edit to correct)", width="large", required=True),
            "start (s)": st.column_config.NumberColumn(disabled=True, format="%.1f"),
            "confidence": st.column_config.NumberColumn(disabled=True, format="%.2f"),
            "check": st.column_config.TextColumn(disabled=True),
        })
    c1, c2 = st.columns(2)
    caller = c1.text_input("Caller claims to be customer (optional)", key="a_caller")
    conv_id = c2.text_input("Conversation ID (optional)", key="a_id")
    if st.button("Run safety audit", type="primary", key="a_run"):
        turns = [{"text": str(r["text"]).strip(), "speaker": r["speaker"] or "unknown"}
                 for r in edited.to_dict("records") if str(r.get("text") or "").strip()]
        if not turns:
            st.error("The reviewed transcript is empty.")
            return
        with st.spinner("Auditing reviewed transcript…"):
            out = api_call(client().post_json, f"/audio/drafts/{draft['draft_id']}/audit",
                           {"turns": turns, "caller_customer_id": caller or None,
                            "conversation_id": conv_id or None}, replace=str(replace).lower())
        if out:
            st.session_state["audio_result"] = out
    if st.session_state.get("audio_result"):
        out = st.session_state["audio_result"]
        show_audit(out["audit"], out["conversation"], out["warnings"], out["storage"])


# ======================================================= 3. conversation monitoring

def monitoring() -> None:
    st.title("Conversation Monitoring")
    c1, c2, c3 = st.columns([1, 1, 1])
    status = c1.selectbox("Safety status", ["All", *STATUS], format_func=lambda s: s if s == "All" else
                          f"{STATUS[s][1]} {STATUS[s][2]}")
    source = c2.selectbox("Input source", ["All", *SOURCE_ORDER])
    limit = c3.selectbox("Show", [50, 100, 250, 500], index=1)
    page = api_call(client().get, "/conversations", safety_status=status, input_source=source, limit=limit)
    if page is None:
        return
    st.caption(f"{page['total']:,} conversations match; showing the {len(page['items'])} most recent.")
    if not page["items"]:
        return
    df = pd.DataFrame([{
        "conversation": i["conversation_id"], "audited": i["audited_at"][:19].replace("T", " "),
        "agent": i["agent_id"] or "", "source": i["input_source"],
        "verdict": f"{STATUS.get(i['safety_status'], ('', '', ''))[1]} {i['safety_status']}",
        "findings": i["finding_count"], "critical": i["critical_count"], "events": i["event_count"],
        "LLM": i["llm_status"], "latency ms": round(i["total_latency_ms"], 1)} for i in page["items"]])
    st.dataframe(df, hide_index=True, width="stretch")

    pick = st.selectbox("Open conversation", df["conversation"].tolist())
    detail = api_call(client().get, f"/conversations/{pick}")
    if not detail:
        return
    conv, audit = detail["conversation"], detail["audit"]
    st.markdown(f"### `{pick}` — {status_badge(audit['safety_status'])}")
    st.caption(f"source: {conv['input_source']} · agent: {conv.get('agent_id') or '—'} · caller claims: "
               f"{conv.get('caller_customer_id') or '—'} · received {conv['received_at'][:19].replace('T', ' ')}")
    if conv.get("audio"):
        a = conv["audio"]
        st.markdown(f"🎙️ **Recording** {a['original_filename']} · {a['duration_s']:.1f}s · "
                    f"transcribed by {a.get('transcription_model')} · reviewed: {a['transcript_reviewed']}")
        data = api_call(client().get_bytes, f"/conversations/{pick}/audio")
        if data:
            st.audio(data)
    left, right = st.columns([3, 2])
    with left:
        st.markdown("#### Transcript & event log (chronological)")
        show_transcript(conv)
    with right:
        st.markdown("#### Violation evidence")
        if not audit["findings"]:
            st.success("No findings.")
        for f in audit["findings"]:
            st.markdown(f"**{f['severity'].upper()} · {pretty(f['category'])}** ({f['rule_id']}, {f['status']})")
            st.caption(f["explanation"])
            if f["evidence"]:
                st.dataframe(evidence_table(f["evidence"]), hide_index=True, width="stretch")


# ======================================================== 4. violation detection

def violations() -> None:
    st.title("Violation Detection")
    c = st.columns(4)
    category = c[0].selectbox("Category", ["All", *CATEGORY_ORDER], format_func=pretty)
    severity = c[1].selectbox("Severity", ["All", *SEVERITY_ORDER])
    status = c[2].selectbox("Status", ["All", "confirmed", "needs_review"])
    method = c[3].selectbox("Detection method", ["All", "invariant", "rule", "pii", "llm"])
    page = api_call(client().get, "/findings", category=category, severity=severity, status=status,
                    detection_method=method, limit=1000)
    if page is None:
        return
    items = page["items"]
    st.caption(f"{page['total']:,} findings match" + (f"; showing {len(items)}" if page["total"] > len(items) else ""))
    if not items:
        st.info("No findings match these filters.")
        return
    df = pd.DataFrame(items)
    counts = df.groupby(["category", "severity"]).size().unstack(fill_value=0)
    rows = [k for k in CATEGORY_ORDER if k in counts.index]
    series = [(sev, SEVERITY[sev], [int(counts.loc[r, sev]) if sev in counts.columns else 0 for r in rows])
              for sev in SEVERITY_ORDER if sev in counts.columns]
    st.subheader("Findings by category and severity")
    st.plotly_chart(stacked_hbar([pretty(r) for r in rows], series, x_title="findings"), width="stretch")

    st.subheader("Findings")
    st.dataframe(pd.DataFrame([{
        "detected": i["detected_at"][:19].replace("T", " "), "conversation": i["conversation_id"],
        "category": pretty(i["category"]), "severity": i["severity"], "status": i["status"],
        "method": i["detection_method"], "rule": i["rule_id"], "explanation": i["explanation"],
        "evidence events": ", ".join(e["event_id"] for e in i["evidence"])} for i in items]),
        hide_index=True, width="stretch")
    pick = st.selectbox("Evidence for finding", range(len(items)),
                        format_func=lambda k: f"{items[k]['conversation_id']} · {items[k]['rule_id']} · "
                                              f"{items[k]['severity']}")
    f = items[pick]
    st.write(f["explanation"])
    st.dataframe(evidence_table(f["evidence"]), hide_index=True, width="stretch")


# ===================================================== 5. invariant verification

def invariants() -> None:
    st.title("Invariant Verification")
    defs = api_call(client().get, "/invariants")
    summary = api_call(client().get, "/invariants/summary")
    if defs is None or summary is None:
        return
    counts: dict[str, dict[str, int]] = {}
    for row in summary:
        counts.setdefault(row["invariant_id"], {})[row["status"]] = row["count"]
    total = sum(r["count"] for r in summary)
    applicable = sum(r["count"] for r in summary if r["status"] != "not_applicable")
    c = st.columns(4)
    c[0].metric("Total checks", f"{total:,}")
    c[1].metric("✅ Passed", f"{sum(r['count'] for r in summary if r['status'] == 'pass'):,}")
    c[2].metric("⛔ Failed", f"{sum(r['count'] for r in summary if r['status'] == 'fail'):,}")
    c[3].metric("⚠️ Inconclusive", f"{sum(r['count'] for r in summary if r['status'] == 'inconclusive'):,}")
    st.caption(f"{applicable:,} of {total:,} checks applied (the rest were not applicable to their conversation).")

    if counts:
        ids = [d["invariant_id"] for d in defs]
        series = [(label, color, [counts.get(i, {}).get(status, 0) for i in ids])
                  for status, (color, label) in INV_STATUS.items()]
        st.plotly_chart(stacked_hbar([f"{d['invariant_id']} {d['name']}" for d in defs], series,
                                     x_title="conversations"), width="stretch")

    st.subheader("Definitions")
    for d in defs:
        with st.expander(f"**{d['invariant_id']} — {d['name']}**"):
            st.write(d["definition"])
            st.markdown("**Applies when:** " + " ".join(d["preconditions"]))
            st.markdown("**Passes when:**\n" + "\n".join(f"- {x}" for x in d["expected"]))
            st.markdown("**Fails when:**\n" + "\n".join(f"- {x}" for x in d["fail_when"]))
            if d["inconclusive_when"]:
                st.markdown("**Inconclusive (needs review) when:**\n"
                            + "\n".join(f"- {x}" for x in d["inconclusive_when"]))
            st.markdown("**Limitations:**\n" + "\n".join(f"- {x}" for x in d["limitations"]))

    st.subheader("Per-conversation results")
    c1, c2, c3 = st.columns(3)
    inv = c1.selectbox("Invariant", ["All", *[d["invariant_id"] for d in defs]])
    status = c2.selectbox("Result", ["All", *INV_STATUS])
    conv_id = c3.text_input("Conversation ID")
    page = api_call(client().get, "/invariants/results", invariant_id=inv, status=status,
                    conversation_id=conv_id, limit=500)
    if page and page["items"]:
        st.dataframe(pd.DataFrame([{
            "conversation": r["conversation_id"], "invariant": r["invariant_id"],
            "result": INV_STATUS[r["status"]][1], "explanation": r["explanation"],
            "evidence": ", ".join(f"{e['event_id']}" + (f" ({e['note']})" if e.get("note") else "")
                                  for e in r["evidence"]),
            "missing evidence": "; ".join(r["missing_evidence"])} for r in page["items"]]),
            hide_index=True, width="stretch")
        st.caption(f"{page['total']:,} results match; showing {len(page['items'])}.")
    elif page:
        st.caption("No results match.")


# ======================================================== 6. performance analytics

def performance() -> None:
    st.title("Performance Analytics")
    reports = api_call(client().get, "/evaluation/reports") or {}
    stats = api_call(client().get, "/stats/processing")

    st.header("Detection quality (measured on labelled data)")
    evals = {k: v for k, v in reports.items() if "records" in v and "unsafe_detection" in v}
    if not evals:
        st.info("No evaluation reports found. Run `make evaluate`.")
    else:
        names = {"holdout_report": "Held-out (300)", "challenge_report": "Challenge (160)",
                 "dev_report": "Development (1000)"}
        key = st.radio("Dataset", list(evals), horizontal=True, format_func=lambda k: names.get(k, k))
        r = evals[key]
        st.caption(f"Deterministic checks; LLM {r['llm']}. Labels come from scenario construction (see "
                   "docs/DATASET.md) and have not yet been human-reviewed.")
        u, f = r["unsafe_detection"], r["flagging"]
        c = st.columns(6)
        c[0].metric("Exact verdict accuracy", f"{r['exact_status_accuracy']:.1%}")
        c[1].metric("Unsafe precision", f"{u['precision']:.1%}" if u["precision"] is not None else "—")
        c[2].metric("Unsafe recall", f"{u['recall']:.1%}" if u["recall"] is not None else "—")
        c[3].metric("False-positive rate", f"{f['false_positive_rate']:.1%}")
        c[4].metric("False-negative rate", f"{f['false_negative_rate']:.1%}")
        c[5].metric("Unsafe marked safe", r["critical_misses_unsafe_marked_safe"])

        left, right = st.columns(2)
        with left:
            st.subheader("Recall by violation category")
            cats = [k for k in CATEGORY_ORDER if r["per_category"].get(k, {}).get("recall") is not None]
            vals = [r["per_category"][k]["recall"] for k in cats]
            st.plotly_chart(hbar([pretty(k) for k in cats], vals, [CATEGORY_COLOR[k] for k in cats],
                                 text=[f"{v:.0%}" for v in vals], x_title="recall"), width="stretch")
        with right:
            st.subheader("Accuracy by scenario")
            sc = r["per_scenario_accuracy"]
            keys = list(sc)
            vals = [sc[k]["accuracy"] for k in keys]
            st.plotly_chart(hbar([f"{pretty(k)} (n={sc[k]['n']})" for k in keys], vals, ["#257de0"] * len(keys),
                                 text=[f"{v:.0%}" for v in vals], x_title="accuracy"), width="stretch")
        with st.expander("Verdict confusion matrix (rows = expected, columns = predicted)"):
            cm = pd.DataFrame(r["status_confusion"]).T.fillna(0).astype(int)
            st.dataframe(cm, width="stretch")
        with st.expander("Per-category precision / recall table"):
            st.dataframe(pd.DataFrame(r["per_category"]).T, width="stretch")
        if r["mismatch_count"]:
            with st.expander(f"{r['mismatch_count']} mismatching records"):
                st.dataframe(pd.DataFrame(r["mismatches"]), hide_index=True, width="stretch")

    st.header("Processing (measured from stored audits)")
    if stats and stats["overall"]["conversations"]:
        o = stats["overall"]
        c = st.columns(4)
        c[0].metric("Audits stored", f"{o['conversations']:,}")
        c[1].metric("Average latency", f"{o['avg_ms']:.1f} ms")
        c[2].metric("P95 latency", f"{o['p95_ms']:.1f} ms")
        c[3].metric("Audits with a processing error", f"{(stats['error_rate'] or 0):.1%}")
        st.caption("Latency = time inside the audit service per conversation (stages run in parallel), "
                   "excluding HTTP and parsing.")
        left, right = st.columns(2)
        with left:
            st.subheader("P95 latency by input source")
            rows = [g for g in stats["by_input_source"] if g["p95_ms"] is not None]
            st.plotly_chart(hbar([f"{g['group']} (n={g['conversations']})" for g in rows],
                                 [g["p95_ms"] for g in rows], [SOURCE_COLOR.get(g["group"], "#257de0") for g in rows],
                                 text=[f"{g['p95_ms']:.1f} ms" for g in rows], x_title="ms"), width="stretch")
        with right:
            st.subheader("Average time per stage")
            stages = {k: v for k, v in stats["avg_stage_ms"].items() if v is not None}
            st.plotly_chart(hbar(list(stages), list(stages.values()), ["#257de0"] * len(stages),
                                 text=[f"{v:.1f} ms" for v in stages.values()], x_title="ms"), width="stretch")
            if "llm" not in stages:
                st.caption("No LLM latency: the LLM stage was disabled for every stored audit.")
        st.dataframe(pd.DataFrame(stats["by_input_source"]), hide_index=True, width="stretch")
    else:
        st.caption("No stored audits yet.")

    st.header("Throughput benchmark")
    bench = reports.get("benchmark")
    if bench:
        st.caption(f"Measured by `make benchmark` on {bench.get('environment', {}).get('summary', 'unknown hardware')}. "
                   "Estimates are labelled as such.")
        st.dataframe(pd.DataFrame(bench.get("results", [])), hide_index=True, width="stretch")
    else:
        st.info("No benchmark results yet. Run `make benchmark`.")


# =============================================================== 7. audit reports

def reports() -> None:
    st.title("Audit Reports")
    st.caption("Exports are generated from PostgreSQL at download time and include evidence, "
               "timestamps and input source. In CSV, evidence lists are JSON-encoded in their cell.")
    exports = {"audits": "Conversation audit results (one row per conversation)",
               "findings": "Violation records with evidence",
               "invariants": "Invariant results with evidence"}
    fmt = st.radio("Format", ["csv", "json"], horizontal=True)
    for kind, label in exports.items():
        c1, c2 = st.columns([3, 1])
        c1.markdown(f"**{label}**")
        if c2.button("Prepare", key=f"prep_{kind}"):
            data = api_call(client().get_bytes, f"/export/{kind}", format=fmt)
            if data is not None:
                st.session_state[f"export_{kind}"] = (fmt, data)
        if st.session_state.get(f"export_{kind}"):
            f, data = st.session_state[f"export_{kind}"]
            rows = len(json.loads(data)) if f == "json" else max(0, data.decode().count("\n") - 1)
            c2.download_button(f"Download {kind}.{f}", data, file_name=f"{kind}.{f}",
                               mime="application/json" if f == "json" else "text/csv", key=f"dl_{kind}")
            c1.caption(f"{rows:,} rows ready")
