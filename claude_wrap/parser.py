from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal


Arity = Literal["flag", "one", "many", "optional"]


@dataclass(frozen=True)
class OptionSpec:
    canonical: str
    arity: Arity
    forward: bool = True


@dataclass
class ParsedInvocation:
    print_mode: bool = False
    prompt_parts: list[str] = field(default_factory=list)
    forward_args: list[str] = field(default_factory=list)
    user_settings: list[str] = field(default_factory=list)
    output_format: str = "text"
    input_format: str = "text"
    include_partial_messages: bool = False
    include_hook_events: bool = False
    replay_user_messages: bool = False
    json_schema: str | None = None
    max_budget_usd: str | None = None
    fallback_model: str | None = None
    no_session_persistence: bool = False
    bare: bool = False
    wrap_verbose: bool = False
    help_requested: bool = False
    version_requested: bool = False

    @property
    def prompt(self) -> str | None:
        if not self.prompt_parts:
            return None
        return " ".join(self.prompt_parts)


OPTION_SPECS: dict[str, OptionSpec] = {
    "--add-dir": OptionSpec("--add-dir", "many"),
    "--agent": OptionSpec("--agent", "one"),
    "--agents": OptionSpec("--agents", "one"),
    "--allow-dangerously-skip-permissions": OptionSpec(
        "--allow-dangerously-skip-permissions", "flag"
    ),
    "--allowedTools": OptionSpec("--allowedTools", "many"),
    "--allowed-tools": OptionSpec("--allowed-tools", "many"),
    "--append-system-prompt": OptionSpec("--append-system-prompt", "one"),
    "--bare": OptionSpec("--bare", "flag", forward=False),
    "--betas": OptionSpec("--betas", "many"),
    "--brief": OptionSpec("--brief", "flag"),
    "--chrome": OptionSpec("--chrome", "flag"),
    "-c": OptionSpec("-c", "flag"),
    "--continue": OptionSpec("--continue", "flag"),
    "--dangerously-skip-permissions": OptionSpec(
        "--dangerously-skip-permissions", "flag"
    ),
    "-d": OptionSpec("-d", "optional"),
    "--debug": OptionSpec("--debug", "optional"),
    "--debug-file": OptionSpec("--debug-file", "one"),
    "--disable-slash-commands": OptionSpec("--disable-slash-commands", "flag"),
    "--disallowedTools": OptionSpec("--disallowedTools", "many"),
    "--disallowed-tools": OptionSpec("--disallowed-tools", "many"),
    "--effort": OptionSpec("--effort", "one"),
    "--exclude-dynamic-system-prompt-sections": OptionSpec(
        "--exclude-dynamic-system-prompt-sections", "flag"
    ),
    "--fallback-model": OptionSpec("--fallback-model", "one", forward=False),
    "--file": OptionSpec("--file", "many"),
    "--fork-session": OptionSpec("--fork-session", "flag"),
    "--from-pr": OptionSpec("--from-pr", "optional"),
    "-h": OptionSpec("-h", "flag", forward=False),
    "--help": OptionSpec("--help", "flag", forward=False),
    "--ide": OptionSpec("--ide", "flag"),
    "--include-hook-events": OptionSpec("--include-hook-events", "flag", forward=False),
    "--include-partial-messages": OptionSpec(
        "--include-partial-messages", "flag", forward=False
    ),
    "--input-format": OptionSpec("--input-format", "one", forward=False),
    "--json-schema": OptionSpec("--json-schema", "one", forward=False),
    "--max-budget-usd": OptionSpec("--max-budget-usd", "one", forward=False),
    "--mcp-config": OptionSpec("--mcp-config", "many"),
    "--mcp-debug": OptionSpec("--mcp-debug", "flag"),
    "--model": OptionSpec("--model", "one"),
    "-n": OptionSpec("-n", "one"),
    "--name": OptionSpec("--name", "one"),
    "--no-chrome": OptionSpec("--no-chrome", "flag"),
    "--no-session-persistence": OptionSpec(
        "--no-session-persistence", "flag", forward=False
    ),
    "--output-format": OptionSpec("--output-format", "one", forward=False),
    "--permission-mode": OptionSpec("--permission-mode", "one"),
    "--plugin-dir": OptionSpec("--plugin-dir", "one"),
    "--plugin-url": OptionSpec("--plugin-url", "one"),
    "-p": OptionSpec("-p", "flag", forward=False),
    "--print": OptionSpec("--print", "flag", forward=False),
    "--remote-control": OptionSpec("--remote-control", "optional"),
    "--remote-control-session-name-prefix": OptionSpec(
        "--remote-control-session-name-prefix", "one"
    ),
    "--replay-user-messages": OptionSpec("--replay-user-messages", "flag", forward=False),
    "-r": OptionSpec("-r", "optional"),
    "--resume": OptionSpec("--resume", "optional"),
    "--session-id": OptionSpec("--session-id", "one"),
    "--setting-sources": OptionSpec("--setting-sources", "one"),
    "--settings": OptionSpec("--settings", "one", forward=False),
    "--strict-mcp-config": OptionSpec("--strict-mcp-config", "flag"),
    "--system-prompt": OptionSpec("--system-prompt", "one"),
    "--tmux": OptionSpec("--tmux", "optional"),
    "--tools": OptionSpec("--tools", "many"),
    "--verbose": OptionSpec("--verbose", "flag"),
    "-v": OptionSpec("-v", "flag", forward=False),
    "--version": OptionSpec("--version", "flag", forward=False),
    "-w": OptionSpec("-w", "optional"),
    "--worktree": OptionSpec("--worktree", "optional"),
    "--wrap-verbose": OptionSpec("--wrap-verbose", "flag", forward=False),
}


def parse_args(argv: list[str]) -> ParsedInvocation:
    parsed = ParsedInvocation()
    index = 0
    positional_only = False

    while index < len(argv):
        token = argv[index]

        if positional_only:
            parsed.prompt_parts.append(token)
            index += 1
            continue

        if token == "--":
            positional_only = True
            index += 1
            continue

        option, value_from_equals = _split_equals(token)
        spec = OPTION_SPECS.get(option)
        if spec is None:
            if token.startswith("-") and not parsed.prompt_parts:
                raise SystemExit(f"unknown option: {token}")
            parsed.prompt_parts.append(token)
            index += 1
            continue

        consumed_values: list[str] = []
        if spec.arity == "one":
            value, index = _consume_one(argv, index, value_from_equals, option)
            consumed_values.append(value)
        elif spec.arity == "many":
            if value_from_equals is not None:
                consumed_values.append(value_from_equals)
                index += 1
            else:
                index += 1
                while index < len(argv) and not _looks_like_option(argv[index]):
                    consumed_values.append(argv[index])
                    index += 1
                if not consumed_values:
                    raise SystemExit(f"missing value for option: {option}")
        elif spec.arity == "optional":
            if value_from_equals is not None:
                consumed_values.append(value_from_equals)
                index += 1
            elif index + 1 < len(argv) and not _looks_like_option(argv[index + 1]):
                consumed_values.append(argv[index + 1])
                index += 2
            else:
                index += 1
        else:
            if value_from_equals is not None:
                raise SystemExit(f"option does not take a value: {option}")
            index += 1

        _apply_option(parsed, option, token, consumed_values, spec)

    return parsed


def _apply_option(
    parsed: ParsedInvocation,
    option: str,
    original_token: str,
    values: list[str],
    spec: OptionSpec,
) -> None:
    if option in {"-p", "--print"}:
        parsed.print_mode = True
    elif option in {"-h", "--help"}:
        parsed.help_requested = True
    elif option in {"-v", "--version"}:
        parsed.version_requested = True
    elif option == "--settings":
        parsed.user_settings.extend(values)
    elif option == "--output-format":
        parsed.output_format = values[0]
    elif option == "--input-format":
        parsed.input_format = values[0]
    elif option == "--include-partial-messages":
        parsed.include_partial_messages = True
    elif option == "--include-hook-events":
        parsed.include_hook_events = True
    elif option == "--replay-user-messages":
        parsed.replay_user_messages = True
    elif option == "--json-schema":
        parsed.json_schema = values[0]
    elif option == "--max-budget-usd":
        parsed.max_budget_usd = values[0]
    elif option == "--fallback-model":
        parsed.fallback_model = values[0]
    elif option == "--no-session-persistence":
        parsed.no_session_persistence = True
    elif option == "--bare":
        parsed.bare = True
    elif option == "--wrap-verbose":
        parsed.wrap_verbose = True

    if not spec.forward:
        return

    parsed.forward_args.append(_option_token(original_token, option))
    parsed.forward_args.extend(values)


def _split_equals(token: str) -> tuple[str, str | None]:
    if token.startswith("--") and "=" in token:
        option, value = token.split("=", 1)
        return option, value
    return token, None


def _consume_one(
    argv: list[str], index: int, value_from_equals: str | None, option: str
) -> tuple[str, int]:
    if value_from_equals is not None:
        return value_from_equals, index + 1
    if index + 1 >= len(argv):
        raise SystemExit(f"missing value for option: {option}")
    return argv[index + 1], index + 2


def _looks_like_option(token: str) -> bool:
    return token.startswith("-") and token != "-"


def _option_token(original_token: str, option: str) -> str:
    if original_token.startswith("--") and "=" in original_token:
        return option
    return original_token
