from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
FAKE_CLAUDE = ROOT / "tests" / "fakes" / "fake_claude.py"
PASSTHROUGH_CLAUDE = ROOT / "tests" / "fakes" / "passthrough_claude.py"


class E2ETests(unittest.TestCase):
    def run_cli(self, args: list[str], stdin: str | None = None) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env["CLAUDE_WRAP_REAL_CLAUDE_BIN"] = str(FAKE_CLAUDE)
        env["CLAUDE_WRAP_TIMEOUT"] = "10"
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
        return subprocess.run(
            [sys.executable, "-m", "claude_wrap.cli", *args],
            input=stdin,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=ROOT,
            env=env,
            timeout=15,
        )

    def test_json_output_uses_stop_hook_and_never_native_print_mode(self) -> None:
        completed = self.run_cli(
            [
                "-p",
                "--output-format",
                "json",
                "--model",
                "sonnet",
                "--settings",
                '{"env":{"TEST_SETTING":"1"}}',
                "--bare",
                "--fallback-model",
                "opus",
                "--max-budget-usd",
                "0.01",
                "--no-session-persistence",
                "say hi",
            ]
        )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        event = json.loads(completed.stdout)
        self.assertEqual(event["type"], "result")
        self.assertEqual(event["result"], "Fake answer for: say hi")
        self.assertEqual(event["result_source"], "stop_hook")

    def test_stream_json_emits_replay_hook_tool_delta_and_result_events(self) -> None:
        stdin = (
            '{"type":"user","message":{"role":"user","content":[{"type":"text","text":"stream task"}]}}\n'
        )
        completed = self.run_cli(
            [
                "-p",
                "--input-format",
                "stream-json",
                "--output-format",
                "stream-json",
                "--include-hook-events",
                "--include-partial-messages",
                "--replay-user-messages",
            ],
            stdin=stdin,
        )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        events = [json.loads(line) for line in completed.stdout.splitlines() if line.strip()]
        event_types = [event["type"] for event in events]

        self.assertIn("user_message", event_types)
        self.assertIn("hook_event", event_types)
        self.assertIn("tool_use", event_types)
        self.assertIn("tool_result", event_types)
        self.assertIn("stream_event", event_types)
        result = next(event for event in events if event["type"] == "result")
        self.assertEqual(result["result"], "Fake answer for: stream task")

        deltas = [
            event["event"]["delta"]["text"]
            for event in events
            if event["type"] == "stream_event"
        ]
        self.assertTrue("".join(deltas).startswith("Fake answer"))

    def test_text_output_reads_prompt_from_stdin(self) -> None:
        completed = self.run_cli(["-p"], stdin="stdin task")

        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stdout, "Fake answer for: stdin task\n")

    def test_wrap_verbose_writes_wrapper_details_to_stderr(self) -> None:
        completed = self.run_cli(["-p", "--wrap-verbose", "verbose task"])

        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stdout, "Fake answer for: verbose task\n")
        self.assertIn('"type":"wrap_detail"', completed.stderr)
        self.assertIn('"stage":"invocation"', completed.stderr)
        self.assertIn('"stage":"spawn"', completed.stderr)
        self.assertIn('"type":"tool_use"', completed.stderr)
        self.assertNotIn("--wrap-verbose", completed.stderr)

    def test_non_print_invocation_passthrough_to_real_claude(self) -> None:
        env = os.environ.copy()
        env["CLAUDE_WRAP_REAL_CLAUDE_BIN"] = str(PASSTHROUGH_CLAUDE)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")

        completed = subprocess.run(
            [
                sys.executable,
                "-m",
                "claude_wrap.cli",
                "mcp",
                "list",
                "--future-native-option",
                "value",
            ],
            input="passthrough stdin",
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=ROOT,
            env=env,
            timeout=5,
        )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(
            payload["argv"],
            ["mcp", "list", "--future-native-option", "value"],
        )
        self.assertEqual(payload["stdin"], "passthrough stdin")
        self.assertEqual(payload["real_env"], str(PASSTHROUGH_CLAUDE))

    def test_subcommand_print_option_is_not_intercepted(self) -> None:
        env = os.environ.copy()
        env["CLAUDE_WRAP_REAL_CLAUDE_BIN"] = str(PASSTHROUGH_CLAUDE)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")

        completed = subprocess.run(
            [sys.executable, "-m", "claude_wrap.cli", "mcp", "list", "--print"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=ROOT,
            env=env,
            timeout=5,
        )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["argv"], ["mcp", "list", "--print"])

    def test_print_help_is_passthrough_to_real_claude(self) -> None:
        env = os.environ.copy()
        env["CLAUDE_WRAP_REAL_CLAUDE_BIN"] = str(PASSTHROUGH_CLAUDE)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")

        completed = subprocess.run(
            [sys.executable, "-m", "claude_wrap.cli", "-p", "--help"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=ROOT,
            env=env,
            timeout=5,
        )

        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["argv"], ["-p", "--help"])

    def test_passthrough_preserves_real_claude_exit_code(self) -> None:
        env = os.environ.copy()
        env["CLAUDE_WRAP_REAL_CLAUDE_BIN"] = str(PASSTHROUGH_CLAUDE)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")

        completed = subprocess.run(
            [sys.executable, "-m", "claude_wrap.cli", "exit-seven"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=ROOT,
            env=env,
            timeout=5,
        )

        self.assertEqual(completed.returncode, 7)


if __name__ == "__main__":
    unittest.main()
