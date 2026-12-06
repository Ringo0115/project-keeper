# keeper — project-level persistent agent
# Copyright (C) 2026 Orbital Contributors
# SPDX-License-Identifier: GPL-3.0-or-later

"""Kill a probe/worker process together with its children.

Windows npm CLIs are ``.cmd`` shims: killing the shim alone leaves the real
``node``/``*.exe`` child running and its pipes open. The live-model probes
spawn exactly those shims, so every probe teardown must go through here.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys

from keeper.subprocess_flags import hidden_window_kwargs


def kill_process_tree(pid: int | None) -> None:
    """Kill ``pid`` and its descendants. Best-effort; never raises."""
    if not pid:
        return
    try:
        if sys.platform == "win32":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(pid)],
                capture_output=True,
                timeout=10,
                **hidden_window_kwargs(),
            )
        else:
            try:
                os.killpg(os.getpgid(pid), signal.SIGKILL)
            except ProcessLookupError:
                pass
            except OSError:
                os.kill(pid, signal.SIGKILL)
    except Exception:
        pass


__all__ = ["kill_process_tree"]
