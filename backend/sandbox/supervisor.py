#!/usr/bin/env python3
"""In-container wall-clock supervisor for the Research OS sandbox."""
from __future__ import annotations

import os
import signal
import subprocess
import sys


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
        code = int(child.wait(timeout=wall_seconds))
        if code < 0:
            code = 128 + (-code)
        # Reserve 124 for supervisor timeout; remap a command's own 124.
        return 125 if code == 124 else code
    except subprocess.TimeoutExpired:
        _kill_process_group(child.pid, signal.SIGTERM)
        try:
            child.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            _kill_process_group(child.pid, signal.SIGKILL)
            # Do not wait indefinitely on a process stuck in uninterruptible
            # kernel sleep. Exiting PID 2 lets init terminate the namespace.
            os._exit(124)
        return 124
    finally:
        if child.poll() is None:
            _kill_process_group(child.pid, signal.SIGKILL)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
