"""Streamlit chat UI: the assistant-api SSE stream as tokens and tool boxes, feedback, notices."""

from __future__ import annotations

import os
import uuid

import streamlit as st

from ui import client

API_URL = os.environ.get("ASSISTANT_API_URL", "http://localhost:8080")
EXAMPLES = [
    "Can I fly from Berlin to Lisbon directly?",
    "Flights from Portland to San Jose?",
    "München → Lisboa direct?",
    "How could I get from Berlin Tegel (TXL) to Lisbon with a stop?",
    "List the airports in Portugal",
    "Are there seats tomorrow, and what does it cost?",
]
NOTICE = (
    "**Historical data.** Routes are an OpenFlights snapshot from about June 2014 (airports about "
    "2017). This is not live availability: no times, prices or seats. Check current schedules."
)
REASONS = ["Wrong facts", "Incomplete", "Should have answered", "Other"]
LIMITS = """
- Routes stopped being updated in **June 2014**; airports are from about 2017.
- Berlin Brandenburg (BER) is **missing**; Tegel and Schönefeld (closed 2020) are present.
- Airline "active" flags are unreliable; about one route in five is a codeshare.
- Some route rows could not be linked to an airport and are skipped.
- No schedules, times, prices or seat availability exist in this data.
- "Direct" means a route with zero stops. One-stop alternatives are *not verified*.
- Data: [OpenFlights](https://openflights.org/data.php), ODbL.
"""
st.set_page_config(page_title="Flight Route Discovery", page_icon="✈️", layout="centered")


def state() -> None:
    st.session_state.setdefault("session_id", uuid.uuid4().hex)
    st.session_state.setdefault(
        "messages", []
    )  # {"role", "text", "segments", "trace_id", "feedback", "noted"}
    st.session_state.setdefault("pending", None)


def api_history() -> list[dict[str, str]]:
    msgs = st.session_state.messages[-20:]
    return [{"role": m["role"], "content": m["text"]} for m in msgs if m["text"]]


def render_tool(seg: dict, box=None) -> None:
    ok = seg.get("ok")
    state_name = "running" if ok is None else ("complete" if ok else "error")
    label = f"🔧 {seg['name']}" + (
        f" · {seg['summary']} · {seg['latency_ms']} ms" if ok is not None else ""
    )
    box = box or st.status(label, state=state_name)
    box.update(label=label, state=state_name)
    box.json({"arguments": seg["arguments"], "result": seg.get("data")}, expanded=False)


def feedback_form(i: int, msg: dict) -> None:
    """After a 👎 (already sent): an optional reason, posted again as the score comment."""
    with st.form(f"why{i}", border=False):
        reason = st.radio("What was wrong?", REASONS, index=None, horizontal=True, key=f"why{i}r")
        text = st.text_input("Anything to add? (optional)", max_chars=500, key=f"why{i}t")
        if st.form_submit_button("Send"):
            comment = ": ".join(x for x in (reason, text.strip()) if x)
            client.send_feedback(API_URL, msg["trace_id"], 0, comment)
            msg["noted"] = True
            st.rerun()


def render_message(i: int, msg: dict) -> None:
    with st.chat_message(msg["role"]):
        for seg in msg["segments"]:
            if seg["type"] == "text":
                st.markdown(seg["text"])
            else:
                render_tool(seg)
        if msg.get("error"):
            st.error(msg["error"])
        if msg["role"] == "assistant" and msg.get("trace_id"):
            if msg.get("feedback") is None:
                up, down, _ = st.columns([1, 1, 8])
                for col, value, icon in ((up, 1, "👍"), (down, 0, "👎")):
                    if col.button(icon, key=f"fb{i}{value}"):
                        client.send_feedback(API_URL, msg["trace_id"], value)
                        msg["feedback"] = value
                        st.rerun()
            elif msg["feedback"] and not msg.get("noted"):
                st.caption("Thanks for the feedback.")
            elif not msg.get("noted"):
                feedback_form(i, msg)
            else:
                st.caption("Thanks, noted.")
        if msg.get("retry") and st.button("Retry", key=f"retry{i}"):
            st.session_state.pending = msg["retry"]
            st.session_state.messages = st.session_state.messages[: i - 1]  # drop the failed turn
            st.rerun()


def run_turn(question: str) -> None:
    history = api_history()
    st.session_state.messages.append(
        {"role": "user", "text": question, "segments": [{"type": "text", "text": question}]}
    )
    with st.chat_message("user"):
        st.markdown(question)
    msg = {"role": "assistant", "text": "", "segments": [], "trace_id": None, "feedback": None}
    with st.chat_message("assistant"):
        text_box, tools = st.empty(), {}
        current = ""
        for event, data in client.stream_chat(
            API_URL, st.session_state.session_id, question, history
        ):
            if event == "token":
                current += data["text"]
                msg["text"] += data["text"]
                text_box.markdown(current + "▌")
            elif event == "tool_call":
                if current:
                    msg["segments"].append({"type": "text", "text": current})
                    text_box.markdown(current)
                current = ""
                seg = {
                    "type": "tool",
                    "id": data["id"],
                    "name": data["name"],
                    "arguments": data["arguments"],
                }
                msg["segments"].append(seg)
                tools[data["id"]] = (seg, st.status(f"🔧 {data['name']}", state="running"))
                text_box = st.empty()
            elif event == "tool_result":
                seg, box = tools.get(data["id"], (None, None))
                if seg is not None:
                    seg.update(
                        ok=data["ok"],
                        summary=data["summary"],
                        latency_ms=data["latency_ms"],
                        data=data.get("data"),
                    )
                    render_tool(seg, box)
            elif event == "final":
                msg["trace_id"] = data["trace_id"]
            elif event == "error":
                msg["error"] = data["message"]
                if data.get("retryable"):
                    msg["retry"] = question
        if current:
            msg["segments"].append({"type": "text", "text": current})
        text_box.markdown(current)
    st.session_state.messages.append(msg)
    st.rerun()


def sidebar() -> None:
    with st.sidebar:
        st.header("Try asking")
        for q in EXAMPLES:
            if st.button(q, use_container_width=True):
                st.session_state.pending = q
        st.divider()
        health = client.get_health(API_URL)
        if health is None:
            st.error("Assistant API unreachable")
        else:
            st.caption(
                f"Model: `{health.get('model')}`  \nTracing: **{health.get('tracing')}** · "
                f"Scores: **{health.get('scores')}**  \nReady: **{health.get('ready')}**"
            )
        with st.expander("Data limitations", expanded=False):
            st.markdown(LIMITS)
        if st.button("New conversation"):
            st.session_state.messages, st.session_state.session_id = [], uuid.uuid4().hex
            st.rerun()


def main() -> None:
    state()
    st.title("✈️ Flight Route Discovery")
    st.warning(NOTICE, icon="🕰️")
    sidebar()
    for i, msg in enumerate(st.session_state.messages):
        render_message(i, msg)
    typed = st.chat_input("Ask about airports and direct routes…")
    question = typed or st.session_state.pending
    st.session_state.pending = None
    if question:
        run_turn(question)


main()
