#!/usr/bin/env python3
"""In-container wall-clock supervisor for the Research OS sandbox."""
from __future__ import annotations

import os
import signal
import subprocess
import sys


TIMEOUT_MARKER = "__RESEARCH_OS_SANDBOX_TIMEOUT__"


def _kill_process_group(pid: int, sig: int) -> None:
    try:
        os.killpg(pid, sig)
    except ProcessLookupError:
        pass


def main(argv: list[str]) -> int:
    if len(argv) < 3 or argv[1] != "--":
        return 2
    try:
        wall_seconds = float(argv[0])
    except (TypeError, ValueError):
        return 2
    if not 0.1 <= wall_seconds <= 300:
        return 2

    command = argv[2:]
    if not command or not command[0].startswith("/"):
        return 2

    try:
        child = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            close_fds=True,
            start_new_session=True,
        )
    except OSError:
        return 127

    try:
        return int(child.wait(timeout=wall_seconds))
    except subprocess.TimeoutExpired:
        _kill_process_group(child.pid, signal.SIGTERM)
        try:
            child.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            _kill_process_group(child.pid, signal.SIGKILL)
            child.wait()
        print(TIMEOUT_MARKER, file=sys.stderr, flush=True)
        return 124
    finally:
        if child.poll() is None:
            _kill_process_group(child.pid, signal.SIGKILL)
            child.wait()


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
