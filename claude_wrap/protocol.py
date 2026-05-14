from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any


BEGIN_TEMPLATE = "<<<CLAUDE_WRAP_BEGIN:{request_id}>>>"
END_TEMPLATE = "<<<CLAUDE_WRAP_END:{request_id}>>>"


def markers(request_id: str) -> tuple[str, str]:
    return (
        BEGIN_TEMPLATE.format(request_id=request_id),
        END_TEMPLATE.format(request_id=request_id),
    )


def extract_marked(text: str, request_id: str) -> tuple[str | None, bool]:
    begin, end = markers(request_id)
    start_index = text.rfind(begin)
    if start_index < 0:
        return None, False

    content_start = start_index + len(begin)
    end_index = text.find(end, content_start)
    if end_index < 0:
        return text[content_start:], False
    return text[content_start:end_index], True


def clean_result(text: str) -> str:
    return text.strip("\r\n ")


ANSI_RE = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]|\x1b[()][A-Za-z0-9]")


def strip_ansi(text: str) -> str:
    return ANSI_RE.sub("", text)


def assistant_text_from_message(message: Any) -> str | None:
    if message is None:
        return None
    if isinstance(message, str):
        return message
    if not isinstance(message, dict):
        return None

    content = message.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") in {None, "text"}:
                text = block.get("text")
                if isinstance(text, str):
                    parts.append(text)
        if parts:
            return "".join(parts)
    return None


def read_last_assistant_from_transcript(path: str | None) -> str | None:
    if not path:
        return None

    transcript = Path(path)
    if not transcript.is_file():
        return None

    last: str | None = None
    try:
        with transcript.open("r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                except json.JSONDecodeError:
                    continue

                candidates = [item.get("message"), item]
                for candidate in candidates:
                    if not isinstance(candidate, dict):
                        continue
                    if candidate.get("role") != "assistant":
                        continue
                    text = assistant_text_from_message(candidate)
                    if text is not None:
                        last = text
    except OSError:
        return None

    return last


def prompt_from_stream_json(stdin_text: str) -> tuple[str, list[dict[str, Any]]]:
    prompts: list[str] = []
    messages: list[dict[str, Any]] = []

    for raw_line in stdin_text.splitlines():
        if not raw_line.strip():
            continue
        item = json.loads(raw_line)
        if not isinstance(item, dict):
            continue
        messages.append(item)

        text = _text_from_stream_item(item)
        if text:
            prompts.append(text)

    return "\n".join(prompts), messages


def _text_from_stream_item(item: dict[str, Any]) -> str | None:
    if isinstance(item.get("prompt"), str):
        return item["prompt"]
    if isinstance(item.get("text"), str):
        return item["text"]

    message = item.get("message")
    if isinstance(message, dict):
        text = assistant_text_from_message(message)
        if text:
            return text

    content = item.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return assistant_text_from_message({"content": content})
    return None
