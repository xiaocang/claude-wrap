#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import re
import select
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def main() -> int:
    if "-p" in sys.argv or "--print" in sys.argv:
        print("fake_claude must not be invoked with print mode", file=sys.stderr)
        return 9

    settings_path = _option_value("--settings")
    if not settings_path:
        print("missing --settings", file=sys.stderr)
        return 2

    settings = json.loads(Path(settings_path).read_text(encoding="utf-8"))
    transcript_path = Path(tempfile.gettempdir()) / f"fake-claude-{os.getpid()}.jsonl"
    session_id = "fake-session"

    run_hooks(
        settings,
        "SessionStart",
        {
            "hook_event_name": "SessionStart",
            "session_id": session_id,
            "transcript_path": str(transcript_path),
            "cwd": os.getcwd(),
            "permission_mode": "default",
        },
    )

    simulate_resume_render()

    sys.stdout.write("Fake Claude ready\n")
    sys.stdout.flush()

    prompt = read_paste()

    if os.environ.get("FAKE_CLAUDE_NEVER_SUBMIT") == "1":
        while True:
            time.sleep(1)

    if os.environ.get("FAKE_CLAUDE_REQUIRE_NUDGE") == "1":
        if not wait_for_enter(timeout=8):
            print("nudge enter not received", file=sys.stderr)
            return 5

    run_hooks(
        settings,
        "UserPromptSubmit",
        {
            "hook_event_name": "UserPromptSubmit",
            "session_id": session_id,
            "prompt": prompt,
        },
    )

    if os.environ.get("FAKE_CLAUDE_STALL_AFTER_PROMPT") == "1":
        while True:
            time.sleep(1)

    request_id = extract_request_id(prompt)
    if not request_id:
        print("request id not found", file=sys.stderr)
        return 3

    permission = run_hooks(
        settings,
        "PermissionRequest",
        {
            "hook_event_name": "PermissionRequest",
            "session_id": session_id,
            "tool_name": "Read",
            "tool_input": {"file_path": "plan.md"},
        },
    )
    if permission and permission.get("behavior") != "allow":
        print(f"unexpected permission decision: {permission}", file=sys.stderr)
        return 4

    run_hooks(
        settings,
        "PreToolUse",
        {
            "hook_event_name": "PreToolUse",
            "session_id": session_id,
            "tool_name": "Read",
            "tool_input": {"file_path": "plan.md"},
        },
    )
    run_hooks(
        settings,
        "PostToolUse",
        {
            "hook_event_name": "PostToolUse",
            "session_id": session_id,
            "tool_name": "Read",
            "tool_input": {"file_path": "plan.md"},
            "tool_response": "ok",
        },
    )

    task = extract_user_task(prompt)
    answer = f"Fake answer for: {task}"
    begin = f"<<<CLAUDE_WRAP_BEGIN:{request_id}>>>"
    end = f"<<<CLAUDE_WRAP_END:{request_id}>>>"
    final_message = begin + answer + end

    sys.stdout.write(begin)
    sys.stdout.flush()
    time.sleep(0.05)
    sys.stdout.write(answer[:12])
    sys.stdout.flush()
    time.sleep(0.05)
    sys.stdout.write(answer[12:])
    sys.stdout.flush()
    time.sleep(0.05)
    sys.stdout.write(end + "\n")
    sys.stdout.flush()

    transcript_path.write_text(
        json.dumps(
            {
                "type": "assistant",
                "message": {
                    "role": "assistant",
                    "content": [{"type": "text", "text": final_message}],
                },
            }
        )
        + "\n",
        encoding="utf-8",
    )
    run_hooks(
        settings,
        "Stop",
        {
            "hook_event_name": "Stop",
            "session_id": session_id,
            "transcript_path": str(transcript_path),
            "last_assistant_message": final_message,
        },
    )
    return 0


def _option_value(name: str) -> str | None:
    for index, token in enumerate(sys.argv):
        if token == name and index + 1 < len(sys.argv):
            return sys.argv[index + 1]
    return None


def run_hooks(settings: dict, event: str, payload: dict) -> dict | None:
    last_decision = None
    for entry in settings.get("hooks", {}).get(event, []):
        for hook in entry.get("hooks", []):
            command = hook.get("command")
            if not command:
                continue
            completed = subprocess.run(
                command,
                shell=True,
                input=json.dumps(payload),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                env=os.environ.copy(),
                timeout=5,
            )
            if completed.returncode != 0:
                sys.stderr.write(completed.stderr)
                raise SystemExit(completed.returncode)
            if completed.stdout.strip():
                data = json.loads(completed.stdout)
                decision = (
                    data.get("hookSpecificOutput", {})
                    .get("decision")
                )
                if decision:
                    last_decision = decision
    return last_decision


def read_paste() -> str:
    chunks: list[bytes] = []
    deadline = time.monotonic() + 5
    end = b"\x1b[201~"
    while time.monotonic() < deadline:
        ready, _, _ = select.select([sys.stdin], [], [], 0.1)
        if not ready:
            continue
        chunk = os.read(sys.stdin.fileno(), 4096)
        if not chunk:
            break
        chunks.append(chunk)
        if end in b"".join(chunks):
            break
    raw = b"".join(chunks).decode("utf-8", errors="replace")
    body = raw.split("\x1b[200~", 1)[-1].split("\x1b[201~", 1)[0]
    return body.replace("\r", "").strip("\n")


def simulate_resume_render() -> None:
    delay = float(os.environ.get("FAKE_CLAUDE_RESUME_RENDER_DELAY", "0") or "0")
    if delay <= 0:
        return

    deadline = time.monotonic() + delay
    index = 0
    while time.monotonic() < deadline:
        sys.stdout.write(f"rendering resume transcript {index}\r")
        sys.stdout.flush()
        drain_stdin()
        index += 1
        time.sleep(0.02)

    drain_stdin()


def drain_stdin() -> None:
    while True:
        ready, _, _ = select.select([sys.stdin], [], [], 0)
        if not ready:
            return
        chunk = os.read(sys.stdin.fileno(), 4096)
        if not chunk:
            return


def wait_for_enter(timeout: float = 8) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        ready, _, _ = select.select([sys.stdin], [], [], 0.1)
        if not ready:
            continue
        chunk = os.read(sys.stdin.fileno(), 4096)
        if not chunk:
            return False
        if b"\r" in chunk or b"\n" in chunk:
            return True
    return False


def extract_request_id(prompt: str) -> str | None:
    match = re.search(r'<CLAUDE_WRAP_REQUEST id="([^"]+)">', prompt)
    return match.group(1) if match else None


def extract_user_task(prompt: str) -> str:
    match = re.search(r"User task:\n(.*?)\n\n</CLAUDE_WRAP_REQUEST>", prompt, re.S)
    if not match:
        return ""
    return match.group(1).strip()


if __name__ == "__main__":
    raise SystemExit(main())
