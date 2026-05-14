from __future__ import annotations

import json
import shlex
import sys
from copy import deepcopy
from pathlib import Path
from typing import Any


HOOK_KINDS = {
    "SessionStart": ("startup|resume", "session-start"),
    "UserPromptSubmit": (None, "user-prompt-submit"),
    "Notification": ("permission_prompt|idle_prompt", "notification"),
    "PermissionRequest": ("*", "permission-request"),
    "PreToolUse": ("*", "pre-tool-use"),
    "PostToolUse": ("*", "post-tool-use"),
    "Stop": (None, "stop"),
    "StopFailure": (None, "stop-failure"),
}


def build_settings(user_specs: list[str]) -> dict[str, Any]:
    settings: dict[str, Any] = {}
    for spec in user_specs:
        settings = _deep_merge(settings, _load_settings(spec))
    return _merge_hooks(settings, _wrapper_hooks())


def _load_settings(spec: str) -> dict[str, Any]:
    stripped = spec.strip()
    if stripped.startswith("{"):
        loaded = json.loads(stripped)
    else:
        with Path(spec).expanduser().open("r", encoding="utf-8") as handle:
            loaded = json.load(handle)
    if not isinstance(loaded, dict):
        raise ValueError("--settings must resolve to a JSON object")
    return loaded


def _wrapper_hooks() -> dict[str, Any]:
    hooks: dict[str, Any] = {}
    for event_name, (matcher, kind) in HOOK_KINDS.items():
        command = shlex.join([sys.executable, "-m", "claude_wrap.hook", kind])
        item: dict[str, Any] = {
            "hooks": [
                {
                    "type": "command",
                    "command": command,
                }
            ]
        }
        if matcher is not None:
            item["matcher"] = matcher
        hooks[event_name] = [item]
    return {"hooks": hooks}


def _merge_hooks(base: dict[str, Any], wrapper: dict[str, Any]) -> dict[str, Any]:
    merged = deepcopy(base)
    hooks = dict(merged.get("hooks") or {})
    for event_name, entries in wrapper["hooks"].items():
        existing = hooks.get(event_name)
        if isinstance(existing, list):
            hooks[event_name] = entries + existing
        else:
            hooks[event_name] = entries
    merged["hooks"] = hooks
    return merged


def _deep_merge(left: dict[str, Any], right: dict[str, Any]) -> dict[str, Any]:
    merged = deepcopy(left)
    for key, value in right.items():
        if (
            key in merged
            and isinstance(merged[key], dict)
            and isinstance(value, dict)
        ):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = deepcopy(value)
    return merged
