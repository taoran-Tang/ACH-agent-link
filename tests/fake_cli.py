#!/usr/bin/env python3
"""Offline fake Codex/Antigravity CLI used by the test suite."""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path


def _answer(target: str, scenario: str) -> str:
    if scenario == "echo_cwd":
        return f"cwd={os.getcwd()}"
    configured = os.environ.get("FAKE_AGENT_ANSWER")
    if configured is not None:
        return configured
    return f"OK:{target}"


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8")
    target = Path(sys.argv[0]).name
    args = sys.argv[1:]
    raw = sys.stdin.buffer.read() if sys.stdin is not None else b""
    record = os.environ.get("FAKE_AGENT_RECORD")
    if record:
        entry = {
            "target": target,
            "args": args,
            "cwd": os.getcwd(),
            "stdin": raw.decode("utf-8", "replace"),
        }
        with open(record, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
    legacy = os.environ.get("FAKE_AGENT_LEGACY") == "1"
    if args == ["exec", "--help"] or args == ["--help"]:
        if target == "codex":
            flags = (
                "--sandbox --json --ephemeral --skip-git-repo-check "
                "--model --config --ignore-user-config"
            )
        elif legacy:
            flags = "--sandbox --mode --output-format --disable-slash-commands --print"
        else:
            flags = (
                "--sandbox --mode --output-format --disable-slash-commands "
                "--input-format stream-json --effort --model --project --conversation "
                "--print-timeout --version"
            )
        print("Usage: fake provider\n" + flags)
        return 0
    if args == ["--version"]:
        print("codex-cli 9.9.9" if target == "codex" else "agy 1.2.3")
        return 0
    if target == "agy" and args == ["models"]:
        print("Fetching models...")
        print("model-a\tModel A")
        print("model-b Model B")
        print("model-a\tModel A")
        print("bad!id")
        return 0
    scenario = os.environ.get("FAKE_AGENT_SCENARIO", "ok")
    if scenario == "timeout":
        time.sleep(30)
    if scenario == "fail_quota":
        print("quota exceeded for this account", file=sys.stderr)
        return 1
    if scenario == "fail_exit":
        print("provider crashed", file=sys.stderr)
        return 3
    if target == "codex":
        if scenario == "partial":
            print(
                json.dumps(
                    {"type": "item.completed", "item": {"type": "agent_message", "text": "partial"}}
                )
            )
            return 0
        if scenario == "empty":
            return 0
        answer = _answer(target, scenario)
        print(json.dumps({"type": "thread.started", "thread_id": "t1"}, ensure_ascii=False))
        print(
            json.dumps(
                {"type": "item.completed", "item": {"type": "agent_message", "text": answer}},
                ensure_ascii=False,
            )
        )
        print(json.dumps({"type": "turn.completed", "usage": {}}, ensure_ascii=False))
        return 0
    if target == "agy":
        if scenario == "partial":
            print(
                json.dumps(
                    {
                        "event": "result",
                        "result": {
                            "status": "SUCCESS",
                            "response": "partial",
                            "conversation_id": "conv_123",
                        },
                    }
                )
            )
            print(json.dumps({"event": "trailing", "data": 1}))
            return 0
        if scenario == "empty":
            return 0
        answer = _answer(target, scenario)
        if scenario == "session_mismatch":
            session = "other_conv"
        else:
            session = os.environ.get("FAKE_AGENT_SESSION") or "conv_123"
        result = {"status": "SUCCESS", "response": answer, "conversation_id": session}
        if legacy:
            print(json.dumps(result, ensure_ascii=False))
        else:
            print(json.dumps({"event": "assistant", "text": "working"}, ensure_ascii=False))
            print(json.dumps({"event": "result", "result": result}, ensure_ascii=False))
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
