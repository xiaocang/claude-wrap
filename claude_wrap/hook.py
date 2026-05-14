from __future__ import annotations

import json
import os
import socket
import sys
import time
import uuid
from pathlib import Path
from typing import Any


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1:
        print("usage: python -m claude_wrap.hook <kind>", file=sys.stderr)
        return 2

    kind = args[0]
    try:
        payload = json.loads(sys.stdin.read() or "{}")
    except json.JSONDecodeError as exc:
        print(f"invalid hook payload: {exc}", file=sys.stderr)
        return 1

    response = _send_to_supervisor(kind, payload)
    if kind == "permission-request":
        decision = {
            "behavior": response.get("behavior", "deny"),
        }
        if response.get("message"):
            decision["message"] = response["message"]
        if "interrupt" in response:
            decision["interrupt"] = response["interrupt"]

        sys.stdout.write(
            json.dumps(
                {
                    "hookSpecificOutput": {
                        "hookEventName": "PermissionRequest",
                        "decision": decision,
                    }
                },
                separators=(",", ":"),
            )
        )
    return 0


def _send_to_supervisor(kind: str, hook: dict[str, Any]) -> dict[str, Any]:
    if os.environ.get("CLAUDE_WRAP_BUS") == "file":
        return _send_to_file_bus(kind, hook)

    socket_path = os.environ.get("CLAUDE_WRAP_SOCKET")
    if not socket_path:
        return {}

    event = {
        "kind": kind,
        "request_id": os.environ.get("CLAUDE_WRAP_REQUEST_ID"),
        "hook": hook,
    }
    data = json.dumps(event, separators=(",", ":")).encode("utf-8") + b"\n"

    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
        client.connect(socket_path)
        client.sendall(data)
        client.shutdown(socket.SHUT_WR)
        chunks: list[bytes] = []
        while True:
            chunk = client.recv(65536)
            if not chunk:
                break
            chunks.append(chunk)

    if not chunks:
        return {}
    try:
        response = json.loads(b"".join(chunks).decode("utf-8"))
    except json.JSONDecodeError:
        return {}
    return response if isinstance(response, dict) else {}


def _send_to_file_bus(kind: str, hook: dict[str, Any]) -> dict[str, Any]:
    bus_dir = os.environ.get("CLAUDE_WRAP_DIR")
    if not bus_dir:
        return {}

    event_id = uuid.uuid4().hex
    root = Path(bus_dir)
    event_path = root / "events" / f"{event_id}.json"
    response_path = root / "responses" / f"{event_id}.json"
    event = {
        "event_id": event_id,
        "kind": kind,
        "request_id": os.environ.get("CLAUDE_WRAP_REQUEST_ID"),
        "hook": hook,
    }

    tmp_path = event_path.with_suffix(".json.tmp")
    tmp_path.write_text(json.dumps(event, separators=(",", ":")), encoding="utf-8")
    tmp_path.replace(event_path)

    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            text = response_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            time.sleep(0.01)
            continue
        try:
            response_path.unlink()
        except OSError:
            pass
        try:
            response = json.loads(text)
        except json.JSONDecodeError:
            return {}
        return response if isinstance(response, dict) else {}

    return {
        "behavior": "deny",
        "message": "Timed out waiting for claude-wrap hook bus",
        "interrupt": True,
    }


if __name__ == "__main__":
    raise SystemExit(main())
