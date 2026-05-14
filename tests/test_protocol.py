from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from claude_wrap.protocol import (
    clean_result,
    extract_marked,
    prompt_from_stream_json,
    read_last_assistant_from_transcript,
)


class ProtocolTests(unittest.TestCase):
    def test_extract_marked_complete_and_partial(self) -> None:
        complete, complete_done = extract_marked("x<<<CLAUDE_WRAP_BEGIN:req>>>ok<<<CLAUDE_WRAP_END:req>>>y", "req")
        partial, partial_done = extract_marked("x<<<CLAUDE_WRAP_BEGIN:req>>>ok", "req")

        self.assertEqual(complete, "ok")
        self.assertTrue(complete_done)
        self.assertEqual(partial, "ok")
        self.assertFalse(partial_done)

    def test_transcript_reader_finds_last_assistant_message(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "transcript.jsonl"
            path.write_text(
                json.dumps({"message": {"role": "user", "content": "ignored"}})
                + "\n"
                + json.dumps(
                    {
                        "message": {
                            "role": "assistant",
                            "content": [{"type": "text", "text": "first"}],
                        }
                    }
                )
                + "\n"
                + json.dumps({"role": "assistant", "content": "second"})
                + "\n",
                encoding="utf-8",
            )

            self.assertEqual(read_last_assistant_from_transcript(str(path)), "second")

    def test_stream_json_prompt_reader(self) -> None:
        prompt, messages = prompt_from_stream_json(
            '{"type":"user","message":{"role":"user","content":[{"type":"text","text":"hello"}]}}\n'
            '{"prompt":"world"}\n'
        )

        self.assertEqual(prompt, "hello\nworld")
        self.assertEqual(len(messages), 2)
        self.assertEqual(clean_result("\n hello \r\n"), "hello")


if __name__ == "__main__":
    unittest.main()
