import asyncio
import base64
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from agy_backend import AgyBackend, agy_available, _parse_models, _parse_usage_json, _append_history_update, _tool_event
from nexus import Agent, send_file, safe_detail


async def test_unit():
    res = {
        "configOptions": [
            {
                "id": "model",
                "currentValue": "gemini-helium",
                "options": [
                    {"value": "gemini-helium", "name": "Gemini Helium"},
                    {"value": "gemini-4-hydrogen", "name": "Gemini Hydrogen"},
                ],
            },
            {
                "id": "thought_level",
                "currentValue": "high",
                "options": [
                    {"value": "low", "name": "Low"},
                    {"value": "medium", "name": "Medium"},
                    {"value": "high", "name": "High"},
                    {"value": "xhigh", "name": "Extra"},
                ],
            },
        ]
    }
    models, labels, default_model = _parse_models(res)
    assert default_model == "gemini-helium"
    assert models["gemini-4-hydrogen"] == ["low", "medium", "high", "xhigh"]
    assert labels["gemini-helium"] == "Gemini Helium"

    ev = _tool_event({
        "toolCallId": "c1",
        "kind": "execute",
        "name": "run_command",
        "args": {"CommandLine": "echo sk-" + "x" * 16},
        "status": "completed",
    }, running=True, safe_detail=safe_detail)
    assert ev["kind"] == "commandExecution" and not ev["running"]
    assert ev["detail"] == "含敏感字段，已隐藏"

    ev_edit = _tool_event({
        "toolCallId": "c2",
        "kind": "edit",
        "name": "edit_file",
        "args": {"Path": "/tmp/demo/app.py"},
        "status": "in_progress",
    }, running=True, safe_detail=safe_detail)
    assert ev_edit["kind"] == "fileChange" and ev_edit["running"] and ev_edit["detail"] == "app.py"

    ev_other = _tool_event({
        "toolCallId": "c3",
        "name": "read_file",
        "args": {"Path": "/tmp/demo/notes.md"},
        "status": "completed",
    }, running=False, safe_detail=safe_detail)
    assert ev_other["kind"] == "commandExecution" and "notes.md" in ev_other["detail"]

    rows = []
    state = {"turn": 0, "last": None, "tools": {}, "thought_seq": 0}
    _append_history_update(rows, {"sessionUpdate": "user_message_chunk", "content": {"type": "text", "text": "hi "}}, safe_detail, state)
    _append_history_update(rows, {"sessionUpdate": "user_message_chunk", "content": {"type": "text", "text": "there"}}, safe_detail, state)
    _append_history_update(rows, {"sessionUpdate": "agent_thought_chunk", "content": {"type": "text", "text": "plan "}}, safe_detail, state)
    _append_history_update(rows, {"sessionUpdate": "tool_call", "toolCallId": "t1", "kind": "execute", "args": {"CommandLine": "ls"}, "status": "in_progress"}, safe_detail, state)
    _append_history_update(rows, {"sessionUpdate": "tool_call_update", "toolCallId": "t1", "kind": "execute", "args": {"CommandLine": "ls"}, "status": "completed"}, safe_detail, state)
    _append_history_update(rows, {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "ok"}}, safe_detail, state)
    assert len(rows) == 4
    assert rows[0] == {"role": "user", "text": "hi there", "turn": "t1"}
    assert rows[1]["role"] == "activity" and rows[1]["event"]["kind"] == "reasoning"
    assert rows[2]["role"] == "activity" and rows[2]["event"]["id"] == "t1" and not rows[2]["event"]["running"]
    assert rows[3] == {"role": "assistant", "text": "ok", "turn": "t1"}
    q = _parse_usage_json(json.dumps({
        "command": {
            "name": "usage",
            "data": {
                "groups": [{
                    "name": "Gemini Models",
                    "description": "Models within this group: Gemini Helium, Gemini Hydrogen",
                    "buckets": [
                        {"window": "weekly", "remaining_fraction": 0.59895, "reset_time": "2026-12-29T15:58:41Z"},
                        {"window": "5h", "remaining_fraction": 0.24556, "reset_time": "2026-12-25T22:37:19Z"},
                    ],
                }]
            },
        }
    }))
    assert q["version"] == 1 and q["five"]["left"] == 24.6 and q["week"]["left"] == 59.9
    assert q["groups"][0]["name"] == "Gemini Models"
    print("Unit parsing and history aggregation OK")


async def test_routing():
    sent = []

    class FakeWS:
        def __init__(self, incoming):
            self._incoming = incoming

        async def send(self, data):
            sent.append(json.loads(data))

        def __aiter__(self):
            return self._iter()

        async def _iter(self):
            for item in self._incoming:
                yield json.dumps(item)

    class FakeAgy:
        def __init__(self):
            self.calls = []
            self.threads = {"agy-1": {"cwd": "/tmp"}}
            self.busy = False

        async def phone(self, msg):
            self.calls.append(msg)

    agy = FakeAgy()
    ws = FakeWS([
        {"op": "list", "backend": "antigravity", "_phone": "usb"},
        {"op": "download", "threadId": "agy-1", "path": "a.txt", "request": "r1", "_phone": "usb"},
    ])
    agent = Agent(None, ws, agy=agy)
    await agent.read_phone()
    assert len(agy.calls) == 2
    assert agy.calls[0]["op"] == "list"
    assert agy.calls[1]["op"] == "download"
    assert agent.backends == ["codex", "antigravity"]
    print("Multi-backend routing and download fallback OK")


async def main():
    await test_unit()
    await test_routing()



asyncio.run(main())
