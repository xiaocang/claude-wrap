# claude-wrap

A `claude -p` compatible wrapper that drives an interactive Claude Code TUI under the hood. Non-`-p` invocations pass straight through to the real `claude` binary, so it is safe to use as a drop-in replacement.

Why: `claude -p` is not available in every distribution, and even when it is, you may want richer event streams (hook events, partial messages, replayed user messages, per-tool events) that the real `-p` does not expose. `claude-wrap` synthesizes a `-p`-shaped JSON / stream-json API by:

- spawning the real interactive `claude` under a PTY,
- injecting wrapper hooks via `--settings`,
- routing hook events through a Unix-domain socket (or file bus fallback),
- using `Stop` hook + transcript + screen-diff as layered sources of truth for the final result.

See `docs/architecture.md` for the full design rationale.

## Installation

```sh
pip install -e .
```

This installs the `claude-wrap` console script (declared in `pyproject.toml`).

Alternatively, use the standalone launcher without installing:

```sh
export PATH="$PWD/bin:$PATH"
```

## Usage

`claude-wrap` accepts the same surface as `claude -p`:

```sh
claude-wrap -p "explain this repo"
claude-wrap -p "explain this repo" --output-format json
claude-wrap -p "explain this repo" --output-format stream-json
cat prompt.md | claude-wrap -p --input-format stream-json --output-format stream-json
```

Wrapper-only flags:

| Flag | Purpose |
|---|---|
| `--include-hook-events` | Emit `hook_event` records (stream-json only) |
| `--include-partial-messages` | Attach `partial_message` to stream deltas |
| `--replay-user-messages` | Re-emit user messages from stream-json stdin |
| `--json-schema <schema>` | Ask the model to constrain its final answer |
| `--max-budget-usd <amount>` | Inject a soft budget hint |
| `--fallback-model <name>` | Hint a fallback model |
| `--no-session-persistence` | Tell the model not to rely on session state |
| `--bare` | Set `CLAUDE_CODE_SIMPLE=1` for the child process |
| `--wrap-verbose` | Emit `wrap_detail` records to stderr |

Environment:

| Variable | Default | Description |
|---|---|---|
| `CLAUDE_WRAP_REAL_CLAUDE_BIN` | `claude` | Path to the real `claude` binary |
| `CLAUDE_WRAP_CLAUDE_BIN` | _(unset)_ | Legacy alias for the above |
| `CLAUDE_WRAP_TIMEOUT` | `600` | Per-request timeout in seconds |
| `CLAUDE_WRAP_TUI_READY_IDLE` | `0.35` | Required PTY quiet interval after `SessionStart` before paste |
| `CLAUDE_WRAP_TUI_READY_TIMEOUT` | `30` | Maximum time to wait for the TUI to settle after `SessionStart` |
| `CLAUDE_WRAP_SUBMIT_TIMEOUT` | `10` | Timeout after paste with no `UserPromptSubmit` hook (prompt not acknowledged); set `0` to disable |
| `CLAUDE_WRAP_FIRST_TOKEN_TIMEOUT` | `60` | Timeout after prompt submit with no assistant output or tool events; set `0` to disable |
| `CLAUDE_WRAP_POLICY` | `allow_readonly` | `allow_all` / `allow_readonly` / `deny` |

### Shell function: alias `claude` to the wrapper

Drop this into your `~/.zshrc` or `~/.bashrc`. It points the wrapper at the real `claude` binary (whatever lives at `~/.local/bin/claude-original`, or wherever your real binary is), then forwards every invocation through `claude-wrap`. Non-`-p` calls passthrough automatically.

```sh
claude() {
    CLAUDE_WRAP_REAL_CLAUDE_BIN="$HOME/.local/bin/claude-original" \
    CLAUDE_WRAP_TIMEOUT="${CLAUDE_WRAP_TIMEOUT:-600}" \
    CLAUDE_WRAP_POLICY="${CLAUDE_WRAP_POLICY:-allow_readonly}" \
        command claude-wrap "$@"
}
```

Adjust `CLAUDE_WRAP_REAL_CLAUDE_BIN` to the path of your real `claude` binary (e.g. `$(which claude)` before the function shadowed it, or wherever your package manager installed it). After reloading the shell, `claude -p "hi"` runs through the wrapper, and `claude mcp list` etc. transparently passthrough.

Verify the wrapper is active by running:

```sh
claude --wrap-verbose -p hello
```

`--wrap-verbose` is a wrapper-only flag, so `wrap_detail` records on stderr confirm the call went through `claude-wrap` rather than passing straight to the real binary.

## Output formats

- `text` (default): writes only the final answer to stdout.
- `json`: writes a single `result` event as pretty JSON at the end.
- `stream-json`: writes one JSON event per line (NDJSON). Event types include `system`, `user_message`, `stream_event`, `tool_use`, `tool_result`, `permission_request`, `notification`, `hook_event`, `result`, `error`.

Final results carry both `result_source` (`stop_hook` / `transcript` / `screen`, optionally suffixed `_partial`) and `stream_source` so callers know which layer the answer came from.

## Development

```sh
make build      # build wheel + sdist into dist/
make install    # editable install into the current Python environment
make test       # run the unittest suite
```
