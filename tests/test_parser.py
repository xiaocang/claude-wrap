from __future__ import annotations

import unittest

from claude_wrap.parser import OPTION_SPECS, parse_args


class ParserTests(unittest.TestCase):
    def test_accepts_native_print_option_surface(self) -> None:
        value_options = {
            "--agent",
            "--agents",
            "--append-system-prompt",
            "--debug-file",
            "--effort",
            "--fallback-model",
            "--json-schema",
            "--max-budget-usd",
            "--model",
            "-n",
            "--name",
            "--output-format",
            "--permission-mode",
            "--plugin-dir",
            "--plugin-url",
            "--remote-control-session-name-prefix",
            "--session-id",
            "--setting-sources",
            "--settings",
            "--system-prompt",
            "--input-format",
        }
        many_options = {
            "--add-dir",
            "--allowedTools",
            "--allowed-tools",
            "--betas",
            "--disallowedTools",
            "--disallowed-tools",
            "--file",
            "--mcp-config",
            "--tools",
        }
        optional_options = {
            "-d",
            "--debug",
            "--from-pr",
            "--remote-control",
            "-r",
            "--resume",
            "--tmux",
            "-w",
            "--worktree",
        }

        for option in OPTION_SPECS:
            if option in {"-h", "--help", "-v", "--version", "-p", "--print"}:
                continue
            with self.subTest(option=option):
                argv = ["-p", option]
                if option in value_options:
                    argv.append("value")
                elif option in many_options:
                    argv.extend(["value1", "value2"])
                elif option in optional_options:
                    argv.append("value")
                parse_args(argv)

    def test_print_only_options_are_consumed_not_forwarded(self) -> None:
        parsed = parse_args(
            [
                "-p",
                "--output-format",
                "stream-json",
                "--input-format",
                "stream-json",
                "--include-hook-events",
                "--include-partial-messages",
                "--replay-user-messages",
                "--json-schema",
                "{}",
                "--max-budget-usd",
                "0.01",
                "--fallback-model",
                "opus",
                "--no-session-persistence",
                "--settings",
                '{"foo":true}',
                "--wrap-verbose",
                "--model",
                "sonnet",
                "prompt",
            ]
        )

        self.assertEqual(parsed.output_format, "stream-json")
        self.assertEqual(parsed.input_format, "stream-json")
        self.assertTrue(parsed.include_hook_events)
        self.assertTrue(parsed.include_partial_messages)
        self.assertTrue(parsed.replay_user_messages)
        self.assertEqual(parsed.json_schema, "{}")
        self.assertEqual(parsed.max_budget_usd, "0.01")
        self.assertEqual(parsed.fallback_model, "opus")
        self.assertTrue(parsed.no_session_persistence)
        self.assertTrue(parsed.wrap_verbose)
        self.assertEqual(parsed.user_settings, ['{"foo":true}'])
        self.assertEqual(parsed.forward_args, ["--model", "sonnet"])
        self.assertEqual(parsed.prompt, "prompt")


if __name__ == "__main__":
    unittest.main()
