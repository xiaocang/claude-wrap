#!/usr/bin/env python3
from __future__ import annotations

import json
import os
import sys


def main() -> int:
    if "exit-seven" in sys.argv:
        return 7
    stdin = "" if sys.stdin.isatty() else sys.stdin.read()

    sys.stdout.write(
        json.dumps(
            {
                "argv": sys.argv[1:],
                "stdin": stdin,
                "real_env": os.environ.get("CLAUDE_WRAP_REAL_CLAUDE_BIN"),
                "legacy_env": os.environ.get("CLAUDE_WRAP_CLAUDE_BIN"),
            },
            sort_keys=True,
        )
        + "\n"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
