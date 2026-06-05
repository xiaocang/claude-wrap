from __future__ import annotations

import errno
import fcntl
import json
import os
import pty
import select
import selectors
import shutil
import signal
import socket
import struct
import tempfile
import termios
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .protocol import (
    clean_result,
    extract_marked,
    markers,
    read_last_assistant_from_transcript,
    strip_ansi,
)
from .settings import build_settings


EventCallback = Callable[[dict[str, Any]], None]

READONLY_TOOLS = frozenset({"Read", "Grep", "Glob", "LS"})

SESSION_START_TIMEOUT_S = 3.0
SUBMIT_NUDGE_INTERVAL_S = 2.0
TUI_READY_IDLE_S = 0.35
TUI_READY_TIMEOUT_S = 30.0


@dataclass
class RunConfig:
    cwd: str
    claude_bin: str = "claude"
    forward_args: list[str] = field(default_factory=list)
    user_settings: list[str] = field(default_factory=list)
    timeout_s: float = 600.0
    submit_timeout_s: float = 10.0
    first_token_timeout_s: float = 60.0
    include_hook_events: bool = False
    include_partial_messages: bool = False
    json_schema: str | None = None
    max_budget_usd: str | None = None
    fallback_model: str | None = None
    no_session_persistence: bool = False
    bare: bool = False
    wrap_verbose: bool = False


class ClaudeTuiWorker:
    def __init__(self, config: RunConfig, on_event: EventCallback):
        self.config = config
        self.on_event = on_event
        self.request_id = str(uuid.uuid4())
        self._begin_marker, self._end_marker = markers(self.request_id)
        self.runtime_dir = Path(tempfile.mkdtemp(prefix="cw-", dir=_runtime_parent()))
        self.socket_path = str(self.runtime_dir / "s")
        self.settings_path = self.runtime_dir / "settings.json"
        self.master_fd: int | None = None
        self.child_pid: int | None = None
        self._stop = threading.Event()
        self._stop_seen = threading.Event()
        self._session_seen = threading.Event()
        self._prompt_seen = threading.Event()
        self._first_progress_seen = threading.Event()
        self._exit_seen = threading.Event()
        self._server_thread: threading.Thread | None = None
        self._reader_thread: threading.Thread | None = None
        self._bus_kind = "socket"
        self._exit_code: int | None = None
        self._screen_text = ""
        self._last_delta_text = ""
        self._streaming_allowed = False
        self._final_message: str | None = None
        self._transcript_path: str | None = None
        self._prompt_submitted_at: float | None = None
        self._last_pty_activity_at = time.monotonic()
        self._completion_timeout_subtype = "timeout"
        self._completion_timeout_message = "Claude TUI request timed out"

    def run(self, prompt: str) -> dict[str, Any]:
        started_at = time.monotonic()
        try:
            self._emit_detail(
                "start",
                cwd=self.config.cwd,
                claude_bin=self.config.claude_bin,
                forward_args=self.config.forward_args,
                timeout_s=self.config.timeout_s,
                first_token_timeout_s=self.config.first_token_timeout_s,
            )
            self._write_settings()
            self._emit_detail(
                "settings",
                settings_path=str(self.settings_path),
                runtime_dir=str(self.runtime_dir),
            )
            self._start_hook_server()
            hook_bus: dict[str, Any] = {
                "bus": self._bus_kind,
                "runtime_dir": str(self.runtime_dir),
            }
            if self._bus_kind == "socket":
                hook_bus["socket_path"] = self.socket_path
            self._emit_detail("hook_bus", **hook_bus)
            self._spawn_claude()
            self._emit(
                {
                    "type": "system",
                    "subtype": "init",
                    "request_id": self.request_id,
                    "engine": "tui",
                }
            )
            self._wait_for_tui_ready()
            framed_prompt = self._frame_prompt(prompt)
            self._emit_detail(
                "prompt",
                prompt_chars=len(prompt),
                framed_prompt_chars=len(framed_prompt),
            )
            self._paste(framed_prompt)
            if not self._wait_for_submit_ack():
                raise TimeoutError(self._completion_timeout_message)

            if not self._wait_for_completion(started_at):
                self._emit_error(
                    self._completion_timeout_subtype,
                    self._completion_timeout_message,
                )
                raise TimeoutError(self._completion_timeout_message)

            result, source = self._final_result()
            event = {
                "type": "result",
                "subtype": "success",
                "request_id": self.request_id,
                "result": result,
                "duration_ms": int((time.monotonic() - started_at) * 1000),
                "result_source": source,
                "stream_source": "tui_screen_diff",
            }
            if self._transcript_path:
                event["transcript_path"] = self._transcript_path
            self._emit_detail(
                "finish",
                result_source=source,
                duration_ms=event["duration_ms"],
                transcript_path=self._transcript_path,
            )
            self._emit(event)
            return event
        finally:
            self.close()

    def close(self) -> None:
        self._stop.set()
        if self.master_fd is not None:
            try:
                os.close(self.master_fd)
            except OSError:
                pass
            self.master_fd = None

        if self.child_pid is not None and not self._exit_seen.is_set():
            try:
                os.kill(self.child_pid, signal.SIGTERM)
            except OSError:
                pass

        if self._server_thread:
            if self._bus_kind == "socket":
                try:
                    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                        client.settimeout(0.1)
                        client.connect(self.socket_path)
                        client.sendall(b"{}\n")
                except OSError:
                    pass
            self._server_thread.join(timeout=1.0)

        shutil.rmtree(self.runtime_dir, ignore_errors=True)

    def _write_settings(self) -> None:
        settings = build_settings(self.config.user_settings)
        self.settings_path.write_text(
            json.dumps(settings, indent=2, sort_keys=True), encoding="utf-8"
        )

    def _start_hook_server(self) -> None:
        try:
            os.unlink(self.socket_path)
        except FileNotFoundError:
            pass

        server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            server.bind(self.socket_path)
        except OSError as exc:
            server.close()
            if exc.errno in {errno.EPERM, errno.EACCES, errno.ENAMETOOLONG}:
                self._start_file_hook_bus()
                return
            raise
        server.listen(16)
        server.settimeout(0.2)

        def run() -> None:
            with server:
                while not self._stop.is_set():
                    try:
                        conn, _ = server.accept()
                    except socket.timeout:
                        continue
                    except OSError:
                        break
                    threading.Thread(
                        target=self._handle_hook_connection,
                        args=(conn,),
                        daemon=True,
                    ).start()

        self._server_thread = threading.Thread(target=run, daemon=True)
        self._server_thread.start()

    def _start_file_hook_bus(self) -> None:
        self._bus_kind = "file"
        (self.runtime_dir / "events").mkdir(parents=True, exist_ok=True)
        (self.runtime_dir / "responses").mkdir(parents=True, exist_ok=True)

        def run() -> None:
            events_dir = self.runtime_dir / "events"
            responses_dir = self.runtime_dir / "responses"
            while not self._stop.is_set():
                handled = False
                for event_path in sorted(events_dir.glob("*.json")):
                    handled = True
                    try:
                        message = json.loads(event_path.read_text(encoding="utf-8"))
                    except (OSError, json.JSONDecodeError):
                        try:
                            event_path.unlink()
                        except OSError:
                            pass
                        continue

                    response = self._on_hook_message(message)
                    response_path = responses_dir / event_path.name
                    tmp_path = response_path.with_suffix(".json.tmp")
                    tmp_path.write_text(
                        json.dumps(response or {}, separators=(",", ":")),
                        encoding="utf-8",
                    )
                    tmp_path.replace(response_path)
                    try:
                        event_path.unlink()
                    except OSError:
                        pass
                if not handled:
                    time.sleep(0.01)

        self._server_thread = threading.Thread(target=run, daemon=True)
        self._server_thread.start()

    def _spawn_claude(self) -> None:
        args = [
            self.config.claude_bin,
            "--settings",
            str(self.settings_path),
            *self.config.forward_args,
        ]

        repo_root = str(Path(__file__).resolve().parents[1])
        env = os.environ.copy()
        env.update(
            {
                "CLAUDE_WRAP_REQUEST_ID": self.request_id,
                "CLAUDE_WRAP_SOCKET": self.socket_path,
                "CLAUDE_WRAP_BUS": self._bus_kind,
                "CLAUDE_WRAP_DIR": str(self.runtime_dir),
                "CLAUDE_WRAP_POLICY": self._permission_policy(),
                "TERM": env.get("TERM", "xterm-256color"),
                "NO_COLOR": "1",
                "FORCE_COLOR": "0",
            }
        )
        env["PYTHONPATH"] = repo_root + os.pathsep + env.get("PYTHONPATH", "")
        if self.config.bare:
            env["CLAUDE_CODE_SIMPLE"] = "1"

        self._emit_detail(
            "spawn",
            argv=args,
            cwd=self.config.cwd,
            env={
                "CLAUDE_WRAP_REQUEST_ID": self.request_id,
                "CLAUDE_WRAP_BUS": self._bus_kind,
                "CLAUDE_WRAP_DIR": str(self.runtime_dir),
                "CLAUDE_WRAP_POLICY": env["CLAUDE_WRAP_POLICY"],
                "CLAUDE_CODE_SIMPLE": env.get("CLAUDE_CODE_SIMPLE"),
            },
        )

        pid, master_fd = pty.fork()
        if pid == 0:
            try:
                os.chdir(self.config.cwd)
                _set_window_size(200, 60)
                os.execvpe(self.config.claude_bin, args, env)
            except BaseException as exc:
                print(f"failed to exec claude: {exc}", flush=True)
                os._exit(127)

        self.child_pid = pid
        self.master_fd = master_fd
        os.set_blocking(master_fd, False)
        self._reader_thread = threading.Thread(target=self._read_pty, daemon=True)
        self._reader_thread.start()

    def _frame_prompt(self, prompt: str) -> str:
        begin, end = self._begin_marker, self._end_marker
        lines = [
            f'<CLAUDE_WRAP_REQUEST id="{self.request_id}">',
            "",
            "You are being called through a CLI wrapper.",
            "Complete the user task and put the final answer between these exact markers:",
            begin,
            "...final answer...",
            end,
            "",
        ]
        if self.config.json_schema:
            lines.extend(
                [
                    "The final answer must be valid JSON that satisfies this JSON Schema:",
                    self.config.json_schema,
                    "",
                ]
            )
        if self.config.max_budget_usd:
            lines.extend(
                [
                    f"Respect this maximum API budget if possible: {self.config.max_budget_usd} USD.",
                    "",
                ]
            )
        if self.config.fallback_model:
            lines.extend(
                [
                    f"If the selected model is unavailable, use this fallback model if the interactive CLI supports it: {self.config.fallback_model}.",
                    "",
                ]
            )
        if self.config.no_session_persistence:
            lines.extend(
                [
                    "Do not rely on session persistence for this request.",
                    "",
                ]
            )

        lines.extend(["User task:", prompt, "", "</CLAUDE_WRAP_REQUEST>"])
        return "\n".join(lines)

    def _paste(self, text: str) -> None:
        payload = "\x1b[200~" + text.replace("\r", "") + "\x1b[201~" + "\r"
        self._write_master(payload.encode("utf-8"))

    def _write_master(self, data: bytes) -> None:
        # The master fd is non-blocking (see _spawn_claude), so a single
        # os.write only accepts what fits in the tty buffer and returns a
        # partial count. A large bracketed paste written in one unchecked
        # os.write loses its tail — including the \x1b[201~ terminator and the
        # submit \r — leaving the TUI stuck in open paste mode so the prompt is
        # never submitted. Drain the whole payload, waiting for writability on
        # EAGAIN.
        if self.master_fd is None:
            raise RuntimeError("PTY has not started")
        view = memoryview(data)
        offset = 0
        deadline = time.monotonic() + 10.0
        while offset < len(view):
            try:
                offset += os.write(self.master_fd, view[offset:])
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("timed out writing to PTY master")
                select.select([], [self.master_fd], [], 0.1)

    def _wait_for_tui_ready(self) -> None:
        session_seen = self._session_seen.wait(timeout=SESSION_START_TIMEOUT_S)
        if not session_seen:
            self._emit_detail(
                "tui_ready_wait",
                session_seen=False,
                elapsed_ms=int(SESSION_START_TIMEOUT_S * 1000),
            )
            return

        idle_s = _env_float("CLAUDE_WRAP_TUI_READY_IDLE", TUI_READY_IDLE_S)
        timeout_s = _env_float("CLAUDE_WRAP_TUI_READY_TIMEOUT", TUI_READY_TIMEOUT_S)
        if idle_s <= 0 or timeout_s <= 0:
            self._emit_detail(
                "tui_ready_wait",
                session_seen=True,
                skipped=True,
                idle_s=idle_s,
                timeout_s=timeout_s,
            )
            return

        started_at = time.monotonic()
        deadline = started_at + timeout_s
        min_ready_at = started_at + idle_s
        timed_out = False

        while True:
            now = time.monotonic()
            ready_at = max(min_ready_at, self._last_pty_activity_at + idle_s)
            if now >= ready_at:
                break
            if now >= deadline:
                timed_out = True
                break
            time.sleep(min(0.05, ready_at - now, deadline - now))

        self._emit_detail(
            "tui_ready_wait",
            session_seen=True,
            idle_s=idle_s,
            timeout_s=timeout_s,
            elapsed_ms=int((time.monotonic() - started_at) * 1000),
            timed_out=timed_out,
        )

    def _wait_for_submit_ack(self) -> bool:
        budget = self.config.submit_timeout_s
        if budget <= 0:
            return True
        try:
            interval = float(
                os.environ.get(
                    "CLAUDE_WRAP_SUBMIT_NUDGE_INTERVAL", SUBMIT_NUDGE_INTERVAL_S
                )
            )
        except ValueError:
            interval = SUBMIT_NUDGE_INTERVAL_S

        deadline = time.monotonic() + budget
        next_nudge = time.monotonic() + interval
        while True:
            if self._prompt_seen.is_set():
                return True
            if self._exit_seen.is_set():
                # Child died before acknowledging the prompt; let the completion
                # path surface process_exit instead of a misleading submit_timeout.
                return True
            now = time.monotonic()
            if (
                interval > 0
                and now >= next_nudge
                and not self._prompt_seen.is_set()
                and self.master_fd is not None
                and not self._exit_seen.is_set()
            ):
                self._nudge_submit()
                next_nudge = now + interval
            if now >= deadline:
                self._completion_timeout_subtype = "submit_timeout"
                self._completion_timeout_message = (
                    "Claude TUI did not acknowledge the prompt "
                    "(no UserPromptSubmit hook) within "
                    f"{budget:g}s after paste; the prompt may not have been submitted"
                )
                self._emit_error(
                    self._completion_timeout_subtype,
                    self._completion_timeout_message,
                )
                return False
            time.sleep(0.05)

    def _nudge_submit(self) -> None:
        if self.master_fd is None:
            return
        self._write_master(b"\r")
        self._emit_detail("submit_nudge")

    def _wait_for_completion(self, started_at: float) -> bool:
        while True:
            now = time.monotonic()
            if self._stop_seen.is_set():
                time.sleep(0.5)
                return True
            if self._exit_seen.is_set():
                return bool(self._final_message or self._screen_text)
            if self._first_token_timed_out(now):
                self._completion_timeout_subtype = "first_token_timeout"
                self._completion_timeout_message = (
                    "Claude TUI request produced no assistant output or tool events "
                    f"within {self.config.first_token_timeout_s:g}s after prompt submit"
                )
                return False
            if now - started_at > self.config.timeout_s:
                self._completion_timeout_subtype = "timeout"
                self._completion_timeout_message = "Claude TUI request timed out"
                return False
            time.sleep(0.05)

    def _first_token_timed_out(self, now: float) -> bool:
        timeout = self.config.first_token_timeout_s
        if timeout <= 0 or self._first_progress_seen.is_set():
            return False
        if self._prompt_submitted_at is None:
            return False
        return now - self._prompt_submitted_at > timeout

    def _final_result(self) -> tuple[str, str]:
        candidates = [
            (self._final_message, "stop_hook"),
            (read_last_assistant_from_transcript(self._transcript_path), "transcript"),
            (self._screen_text, "screen"),
        ]
        for text, source in candidates:
            if not text:
                continue
            marked, complete = extract_marked(text, self.request_id)
            if marked is not None:
                return clean_result(marked), source if complete else f"{source}_partial"
            if source != "screen":
                return clean_result(text), source
        return clean_result(self._screen_text), "screen"

    def _handle_hook_connection(self, conn: socket.socket) -> None:
        with conn:
            chunks: list[bytes] = []
            while True:
                data = conn.recv(65536)
                if not data:
                    break
                chunks.append(data)
                if b"\n" in data:
                    break
            if not chunks:
                return
            raw = b"".join(chunks).decode("utf-8", errors="replace").strip()
            if raw == "{}":
                return

            try:
                message = json.loads(raw)
            except json.JSONDecodeError:
                conn.sendall(b'{"behavior":"deny","message":"invalid hook message"}\n')
                return

            response = self._on_hook_message(message)
            conn.sendall(json.dumps(response or {}, separators=(",", ":")).encode("utf-8"))
            conn.sendall(b"\n")

    def _on_hook_message(self, message: dict[str, Any]) -> dict[str, Any]:
        kind = message.get("kind")
        hook = message.get("hook") if isinstance(message.get("hook"), dict) else {}
        request_id = message.get("request_id") or self.request_id

        if self.config.include_hook_events:
            self._emit(
                {
                    "type": "hook_event",
                    "request_id": request_id,
                    "hook_event": kind,
                    "hook": hook,
                }
            )

        if kind == "session-start":
            self._transcript_path = hook.get("transcript_path") or self._transcript_path
            self._session_seen.set()
            self._emit(
                {
                    "type": "system",
                    "subtype": "session_start",
                    "request_id": request_id,
                    "session_id": hook.get("session_id"),
                    "transcript_path": hook.get("transcript_path"),
                }
            )
        elif kind == "user-prompt-submit":
            submitted_prompt = hook.get("prompt")
            if (
                isinstance(submitted_prompt, str)
                and self.request_id not in submitted_prompt
            ):
                self._emit_detail(
                    "prompt_submit_ignored",
                    reason="request_marker_missing",
                    prompt_chars=len(submitted_prompt),
                )
                return {}
            self._prompt_seen.set()
            self._prompt_submitted_at = time.monotonic()
            self._screen_text = ""
            self._last_delta_text = ""
            self._streaming_allowed = True
            self._emit(
                {
                    "type": "system",
                    "subtype": "prompt_submitted",
                    "request_id": request_id,
                }
            )
        elif kind == "notification":
            self._emit(
                {
                    "type": "notification",
                    "request_id": request_id,
                    "notification_type": hook.get("notification_type"),
                    "message": hook.get("message"),
                }
            )
        elif kind == "permission-request":
            self._first_progress_seen.set()
            self._emit(
                {
                    "type": "permission_request",
                    "request_id": request_id,
                    "tool_name": hook.get("tool_name"),
                    "tool_input": hook.get("tool_input"),
                }
            )
            return self._decide_permission(hook)
        elif kind == "pre-tool-use":
            self._first_progress_seen.set()
            self._emit(
                {
                    "type": "tool_use",
                    "request_id": request_id,
                    "tool_name": hook.get("tool_name"),
                    "tool_input": hook.get("tool_input"),
                }
            )
        elif kind == "post-tool-use":
            self._first_progress_seen.set()
            self._emit(
                {
                    "type": "tool_result",
                    "request_id": request_id,
                    "tool_name": hook.get("tool_name"),
                    "ok": True,
                }
            )
        elif kind == "stop":
            self._first_progress_seen.set()
            self._final_message = hook.get("last_assistant_message")
            self._transcript_path = hook.get("transcript_path") or self._transcript_path
            self._stop_seen.set()
        elif kind == "stop-failure":
            self._emit_error("stop_failure", hook.get("error") or "StopFailure hook fired")

        return {}

    def _read_pty(self) -> None:
        selector = selectors.DefaultSelector()
        assert self.master_fd is not None
        selector.register(self.master_fd, selectors.EVENT_READ)
        decoder_buffer = b""

        while not self._stop.is_set():
            try:
                events = selector.select(timeout=0.1)
            except OSError:
                break
            if not events:
                self._poll_child()
                if self._exit_seen.is_set():
                    break
                continue
            for key, _ in events:
                try:
                    chunk = os.read(key.fd, 65536)
                except BlockingIOError:
                    continue
                except OSError as exc:
                    if exc.errno in {errno.EIO, errno.EBADF}:
                        self._exit_seen.set()
                        return
                    raise
                if not chunk:
                    self._exit_seen.set()
                    return
                self._last_pty_activity_at = time.monotonic()
                decoder_buffer += chunk
                try:
                    text = decoder_buffer.decode("utf-8")
                    decoder_buffer = b""
                except UnicodeDecodeError as exc:
                    text = decoder_buffer[: exc.start].decode("utf-8", errors="replace")
                    decoder_buffer = decoder_buffer[exc.start :]
                self._on_pty_text(text)
            self._poll_child()

    def _on_pty_text(self, text: str) -> None:
        plain = strip_ansi(text)
        if not plain:
            return
        self._screen_text += plain

        if not self._streaming_allowed:
            return

        partial, _complete = extract_marked(self._screen_text, self.request_id)
        if partial is None:
            return
        self._first_progress_seen.set()
        current = clean_result(partial)
        if current.startswith(self._last_delta_text):
            delta = current[len(self._last_delta_text) :]
            self._last_delta_text = current
            if delta:
                event: dict[str, Any] = {
                    "type": "stream_event",
                    "request_id": self.request_id,
                    "event": {
                        "type": "content_block_delta",
                        "delta": {"type": "text_delta", "text": delta},
                    },
                }
                if self.config.include_partial_messages:
                    event["partial_message"] = current
                self._emit(event)
        else:
            self._last_delta_text = current

    def _poll_child(self) -> None:
        if self.child_pid is None or self._exit_seen.is_set():
            return
        try:
            pid, status = os.waitpid(self.child_pid, os.WNOHANG)
        except ChildProcessError:
            self._exit_seen.set()
            return
        if pid == 0:
            return
        if os.WIFEXITED(status):
            self._exit_code = os.WEXITSTATUS(status)
        elif os.WIFSIGNALED(status):
            self._exit_code = 128 + os.WTERMSIG(status)
        self._exit_seen.set()
        if self._exit_code not in (0, None) and not self._stop_seen.is_set():
            self._emit_error("process_exit", f"Claude exited with code {self._exit_code}")

    def _permission_policy(self) -> str:
        args = self.config.forward_args
        if "--dangerously-skip-permissions" in args:
            return "allow_all"
        for index, token in enumerate(args):
            if token == "--permission-mode" and index + 1 < len(args):
                if args[index + 1] == "bypassPermissions":
                    return "allow_all"
                if args[index + 1] == "dontAsk":
                    return "deny"
        return os.environ.get("CLAUDE_WRAP_POLICY", "allow_readonly")

    def _decide_permission(self, hook: dict[str, Any]) -> dict[str, Any]:
        policy = self._permission_policy()
        tool_name = str(hook.get("tool_name") or "")

        if policy == "allow_all" or (policy == "allow_readonly" and tool_name in READONLY_TOOLS):
            return {"behavior": "allow"}
        return {
            "behavior": "deny",
            "message": f"Denied by claude-wrap permission policy: {tool_name or 'unknown tool'}",
            "interrupt": True,
        }

    def _emit_error(self, subtype: str, message: str) -> None:
        self._emit(
            {
                "type": "error",
                "subtype": subtype,
                "request_id": self.request_id,
                "error": message,
            }
        )

    def _emit_detail(self, stage: str, **details: Any) -> None:
        if not self.config.wrap_verbose:
            return
        self._emit(
            {
                "type": "wrap_detail",
                "stage": stage,
                "request_id": self.request_id,
                **details,
            }
        )

    def _emit(self, event: dict[str, Any]) -> None:
        self.on_event(event)


def _set_window_size(cols: int, rows: int) -> None:
    winsize = struct.pack("HHHH", rows, cols, 0, 0)
    try:
        fcntl.ioctl(0, termios.TIOCSWINSZ, winsize)
    except OSError:
        pass


def _runtime_parent() -> str:
    for candidate in ("/tmp", tempfile.gettempdir()):
        if os.path.isdir(candidate) and os.access(candidate, os.W_OK):
            return candidate
    return tempfile.gettempdir()


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, str(default)))
    except ValueError:
        return default
