from __future__ import annotations

import json
import os
import sys
from typing import Any

from .parser import OPTION_SPECS, ParsedInvocation, parse_args
from .protocol import prompt_from_stream_json
from .worker import ClaudeTuiWorker, RunConfig


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        if not _should_intercept(args):
            _exec_real_claude(args)
            return 127
        invocation = parse_args(args)
        return _run(invocation)
    except SystemExit as exc:
        if isinstance(exc.code, str):
            print(exc.code, file=sys.stderr)
            return 2
        return int(exc.code or 0)
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"claude-wrap: {exc}", file=sys.stderr)
        return 1


def _run(invocation: ParsedInvocation) -> int:
    if not invocation.print_mode:
        raise SystemExit("internal error: non-print invocation was not passed through")

    _validate(invocation)
    prompt, input_messages = _read_prompt(invocation)
    writer = EventWriter(invocation.output_format, wrap_verbose=invocation.wrap_verbose)
    writer.write(
        {
            "type": "wrap_detail",
            "stage": "invocation",
            "output_format": invocation.output_format,
            "input_format": invocation.input_format,
            "forward_args": invocation.forward_args,
            "user_settings_count": len(invocation.user_settings),
            "prompt_source": "argv" if invocation.prompt is not None else "stdin",
        }
    )

    if invocation.replay_user_messages:
        for message in input_messages:
            writer.write(
                {
                    "type": "user_message",
                    "message": message,
                }
            )

    config = RunConfig(
        cwd=os.getcwd(),
        claude_bin=_real_claude_bin(),
        forward_args=invocation.forward_args,
        user_settings=invocation.user_settings,
        timeout_s=float(os.environ.get("CLAUDE_WRAP_TIMEOUT", "600")),
        submit_timeout_s=float(os.environ.get("CLAUDE_WRAP_SUBMIT_TIMEOUT", "10")),
        first_token_timeout_s=float(
            os.environ.get("CLAUDE_WRAP_FIRST_TOKEN_TIMEOUT", "60")
        ),
        include_hook_events=invocation.include_hook_events,
        include_partial_messages=invocation.include_partial_messages,
        json_schema=invocation.json_schema,
        max_budget_usd=invocation.max_budget_usd,
        fallback_model=invocation.fallback_model,
        no_session_persistence=invocation.no_session_persistence,
        bare=invocation.bare,
        wrap_verbose=invocation.wrap_verbose,
    )
    worker = ClaudeTuiWorker(config, writer.write)
    worker.run(prompt)
    writer.finish()
    return 0


def _validate(invocation: ParsedInvocation) -> None:
    if invocation.output_format not in {"text", "json", "stream-json"}:
        raise SystemExit("--output-format must be one of: text, json, stream-json")
    if invocation.input_format not in {"text", "stream-json"}:
        raise SystemExit("--input-format must be one of: text, stream-json")
    if invocation.include_hook_events and invocation.output_format != "stream-json":
        raise SystemExit("--include-hook-events only works with --output-format=stream-json")
    if invocation.include_partial_messages and invocation.output_format != "stream-json":
        raise SystemExit("--include-partial-messages only works with --output-format=stream-json")
    if invocation.replay_user_messages and (
        invocation.input_format != "stream-json" or invocation.output_format != "stream-json"
    ):
        raise SystemExit(
            "--replay-user-messages only works with --input-format=stream-json and --output-format=stream-json"
        )


def _read_prompt(invocation: ParsedInvocation) -> tuple[str, list[dict[str, Any]]]:
    prompt = invocation.prompt
    if prompt is not None:
        return prompt, []

    stdin_text = sys.stdin.read()
    if invocation.input_format == "stream-json":
        return prompt_from_stream_json(stdin_text)
    return stdin_text, []


class EventWriter:
    def __init__(self, output_format: str, wrap_verbose: bool = False):
        self.output_format = output_format
        self.wrap_verbose = wrap_verbose
        self.final_result: dict[str, Any] | None = None

    def write(self, event: dict[str, Any]) -> None:
        if self.wrap_verbose:
            self._write_verbose(event)

        if event.get("type") == "wrap_detail":
            return

        if self.output_format == "stream-json":
            sys.stdout.write(json.dumps(event, separators=(",", ":")) + "\n")
            sys.stdout.flush()
            return

        if event.get("type") == "result":
            self.final_result = event

    def finish(self) -> None:
        if not self.final_result:
            return
        if self.output_format == "json":
            sys.stdout.write(json.dumps(self.final_result, indent=2) + "\n")
        elif self.output_format == "text":
            sys.stdout.write(str(self.final_result.get("result", "")))
            if not str(self.final_result.get("result", "")).endswith("\n"):
                sys.stdout.write("\n")
        sys.stdout.flush()

    def _write_verbose(self, event: dict[str, Any]) -> None:
        sys.stderr.write(
            "claude-wrap: "
            + json.dumps(event, separators=(",", ":"), sort_keys=True)
            + "\n"
        )
        sys.stderr.flush()


def _real_claude_bin() -> str:
    return (
        os.environ.get("CLAUDE_WRAP_REAL_CLAUDE_BIN")
        or os.environ.get("CLAUDE_WRAP_CLAUDE_BIN")
        or "claude"
    )


def _should_intercept(args: list[str]) -> bool:
    return _wants_print_mode(args) and not _has_help_or_version(args)


def _wants_print_mode(args: list[str]) -> bool:
    positional_only = False
    index = 0
    while index < len(args):
        token = args[index]
        if positional_only:
            return False
        if token == "--":
            positional_only = True
            index += 1
            continue
        if token in {"-p", "--print"}:
            return True

        option = token.split("=", 1)[0] if token.startswith("--") else token
        spec = OPTION_SPECS.get(option)
        if spec is None:
            return False
        if spec.arity == "one":
            index += 1 if "=" in token and token.startswith("--") else 2
            continue
        if spec.arity == "many":
            index += 1
            while index < len(args) and not args[index].startswith("-"):
                index += 1
            continue
        if spec.arity == "optional":
            if "=" in token and token.startswith("--"):
                index += 1
            elif index + 1 < len(args) and not args[index + 1].startswith("-"):
                index += 2
            else:
                index += 1
            continue

        index += 1
    return False


def _has_help_or_version(args: list[str]) -> bool:
    positional_only = False
    for token in args:
        if positional_only:
            continue
        if token == "--":
            positional_only = True
            continue
        if token in {"-h", "--help", "-v", "--version"}:
            return True
    return False


def _exec_real_claude(args: list[str]) -> None:
    claude_bin = _real_claude_bin()
    os.execvpe(claude_bin, [claude_bin, *args], os.environ.copy())


if __name__ == "__main__":
    raise SystemExit(main())
