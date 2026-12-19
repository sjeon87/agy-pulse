"""Standalone stdlib hook scripts installed into <workspace>/.agents/hooks/."""

from __future__ import annotations

PRE_TOOL_HOOK_SCRIPT = '''#!/usr/bin/env python3
"""Fail-closed PreToolUse hook bridging agy tool calls to the agy-pulse daemon."""

import json
import os
import socket
import sys


def _deny(reason: str) -> None:
    print(json.dumps({"decision": "deny", "reason": reason}, ensure_ascii=False))
    sys.exit(0)


def main() -> None:
    sock_path = os.environ.get("AGY_PULSE_SOCKET", "").strip()
    lane = os.environ.get("AGY_PULSE_LANE", "main").strip() or "main"

    # When running agy manually outside the daemon, do not block interactive usage.
    if not sock_path:
        print(json.dumps({"decision": "allow"}))
        sys.exit(0)

    # Triage lane never needs IPC: unconditionally deny all tools immediately.
    if lane == "triage":
        _deny("Triage lane is strictly tool-free.")

    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
    except Exception as exc:
        _deny(f"PreToolUse stdin parse error (fail-closed): {exc}")

    timeout = float(os.environ.get("AGY_PULSE_HOOK_TIMEOUT", "290"))
    req = json.dumps({"kind": "pre_tool", "lane": lane, "payload": payload}, ensure_ascii=False) + "\\n"

    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            sock.connect(sock_path)
            sock.sendall(req.encode("utf-8"))
            sock.shutdown(socket.SHUT_WR)
            chunks = []
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
        resp = json.loads(b"".join(chunks).decode("utf-8").strip())
        decision = resp.get("decision")
        if decision not in ("allow", "auto_approve", "deny", "ask", "force_ask", "deny_unless_prior_grant"):
            _deny(f"Invalid daemon hook decision: {decision!r}")
        out = {"decision": decision}
        if resp.get("reason"):
            out["reason"] = str(resp["reason"])
        print(json.dumps(out, ensure_ascii=False))
        sys.exit(0)
    except Exception as exc:
        _deny(f"agy-pulse hook IPC failure (fail-closed): {exc}")


if __name__ == "__main__":
    main()
'''

POST_TOOL_HOOK_SCRIPT = '''#!/usr/bin/env python3
"""PostToolUse hook for secret redaction via the agy-pulse daemon."""

import json
import os
import socket
import sys


def main() -> None:
    sock_path = os.environ.get("AGY_PULSE_SOCKET", "").strip()
    lane = os.environ.get("AGY_PULSE_LANE", "main").strip() or "main"
    if not sock_path:
        print("{}")
        sys.exit(0)

    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
        if not payload.get("result"):
            print("{}")
            sys.exit(0)
        req = json.dumps({"kind": "post_tool", "lane": lane, "payload": payload}, ensure_ascii=False) + "\\n"
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(10.0)
            sock.connect(sock_path)
            sock.sendall(req.encode("utf-8"))
            sock.shutdown(socket.SHUT_WR)
            chunks = []
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
        resp_text = b"".join(chunks).decode("utf-8").strip()
        print(resp_text if resp_text else "{}")
    except Exception:
        print("{}")
    sys.exit(0)


if __name__ == "__main__":
    main()
'''

CLAUDE_PRE_TOOL_HOOK_SCRIPT = '''#!/usr/bin/env python3
"""Fail-closed PreToolUse hook bridging Claude Code tool calls to the agy-pulse daemon."""

import json
import os
import socket
import sys


def _emit(decision: str, reason: str = "") -> None:
    out = {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": decision,
        }
    }
    if reason:
        out["hookSpecificOutput"]["permissionDecisionReason"] = reason
    print(json.dumps(out, ensure_ascii=False))
    sys.exit(0)


def main() -> None:
    sock_path = os.environ.get("AGY_PULSE_SOCKET", "").strip()
    lane = os.environ.get("AGY_PULSE_LANE", "main").strip() or "main"

    if not sock_path:
        _emit("allow")

    if lane == "triage":
        _emit("deny", "Triage lane is strictly tool-free.")

    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
    except Exception as exc:
        _emit("deny", f"PreToolUse stdin parse error (fail-closed): {exc}")

    timeout = float(os.environ.get("AGY_PULSE_HOOK_TIMEOUT", "290"))
    req = json.dumps({"kind": "pre_tool", "lane": lane, "payload": payload}, ensure_ascii=False) + "\\n"

    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            sock.connect(sock_path)
            sock.sendall(req.encode("utf-8"))
            sock.shutdown(socket.SHUT_WR)
            chunks = []
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
        resp = json.loads(b"".join(chunks).decode("utf-8").strip())
        decision = resp.get("decision")
        reason = str(resp.get("reason") or "")
        if decision in ("allow", "auto_approve"):
            _emit("allow", reason)
        _emit("deny", reason or f"Tool call denied by agy-pulse ({decision!r})")
    except Exception as exc:
        _emit("deny", f"agy-pulse hook IPC failure (fail-closed): {exc}")


if __name__ == "__main__":
    main()
'''

CODEX_PRE_TOOL_HOOK_SCRIPT = '''#!/usr/bin/env python3
"""Fail-closed PreToolUse hook bridging Codex CLI tool calls to the agy-pulse daemon."""

import json
import os
import socket
import sys


def _deny(reason: str) -> None:
    sys.stderr.write(reason + "\\n")
    sys.exit(2)


def main() -> None:
    sock_path = os.environ.get("AGY_PULSE_SOCKET", "").strip()
    lane = os.environ.get("AGY_PULSE_LANE", "main").strip() or "main"

    if not sock_path:
        sys.exit(0)

    if lane == "triage":
        _deny("Triage lane is strictly tool-free.")

    try:
        raw = sys.stdin.read()
        payload = json.loads(raw) if raw.strip() else {}
    except Exception as exc:
        _deny(f"PreToolUse stdin parse error (fail-closed): {exc}")

    timeout = float(os.environ.get("AGY_PULSE_HOOK_TIMEOUT", "290"))
    req = json.dumps({"kind": "pre_tool", "lane": lane, "payload": payload}, ensure_ascii=False) + "\\n"

    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            sock.connect(sock_path)
            sock.sendall(req.encode("utf-8"))
            sock.shutdown(socket.SHUT_WR)
            chunks = []
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
        resp = json.loads(b"".join(chunks).decode("utf-8").strip())
        decision = resp.get("decision")
        reason = str(resp.get("reason") or "")
        if decision in ("allow", "auto_approve"):
            sys.exit(0)
        _deny(reason or f"Tool call denied by agy-pulse ({decision!r})")
    except Exception as exc:
        _deny(f"agy-pulse hook IPC failure (fail-closed): {exc}")


if __name__ == "__main__":
    main()
'''
