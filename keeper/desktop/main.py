# keeper — persistent project memory for AI agents
# Copyright (C) 2026 Orbital Contributors
# SPDX-License-Identifier: GPL-3.0-or-later

import sys
import os
import time
import threading
import socket


def _get_log_path() -> str:
    """Return the platform-appropriate log directory path for error messages.

    Defined before the stderr redirect below so the redirect and the
    "Failed to start daemon" dialog point at the same directory.
    """
    if sys.platform == "win32":
        return os.path.join(os.environ.get("APPDATA", ""), "keeper", "logs")
    elif sys.platform == "darwin":
        return os.path.join(os.path.expanduser("~"), "Library", "Logs", "keeper")
    else:
        return os.path.join(os.path.expanduser("~"), ".keeper", "logs")


#: Spec 134 A4: the stderr log is appended across launches, and moves to
#: ``keeper-stderr.log.1`` once it passes this size.
STDERR_LOG_MAX_BYTES = 1024 * 1024
#: The first line each launch writes, so the failure dialog reads only this
#: launch's lines.
_LAUNCH_MARKER = "=== keeper launch"


def _open_stderr_log(log_dir: str):
    """Open ``keeper-stderr.log`` for this launch: append, size-capped.

    It used to be opened ``"w"``, so a relaunch that failed against a frozen
    instance overwrote the frozen run's stderr — the one piece of evidence
    (spec 134 W6). The rotation is best-effort: on Windows a running
    instance may still hold the file, and then this launch just appends.
    """
    path = os.path.join(log_dir, "keeper-stderr.log")
    try:
        if os.path.getsize(path) > STDERR_LOG_MAX_BYTES:
            os.replace(path, path + ".1")
    except OSError:
        pass
    # utf-8: tracebacks can carry non-ANSI text (e.g. Chinese filenames);
    # the platform-default codec would raise while writing the evidence.
    f = open(path, "a", encoding="utf-8", errors="replace")
    f.write(f"\n{_LAUNCH_MARKER} {time.strftime('%Y-%m-%d %H:%M:%S')} "
            f"pid {os.getpid()} ===\n")
    f.flush()
    return f


# PyInstaller windowed mode (console=False) sets sys.stdout/stderr to None.
# Uvicorn's log formatter calls sys.stderr.isatty() on init and crashes.
# Redirect to a log file so errors are visible for debugging.
if getattr(sys, "frozen", False) and sys.stderr is None:
    _log_dir = _get_log_path()
    os.makedirs(_log_dir, exist_ok=True)
    _log_file = _open_stderr_log(_log_dir)
    sys.stdout = _log_file
    sys.stderr = _log_file

# Set AppUserModelID so Windows taskbar shows the keeper icon, not Python's
if sys.platform == "win32":
    import ctypes
    ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("keeper.desktop.app")


def find_free_port(preferred: int = 8000) -> int:
    # Probe BOTH addresses the app depends on: uvicorn binds the wildcard, and
    # the health probe + SPA connect via 127.0.0.1. Bind semantics differ per
    # platform. Windows only conflicts EXACT-duplicate binds (specific-over-
    # wildcard and wildcard-over-specific both coexist by default) — so the
    # old loopback-only probe bound 127.0.0.1:8000 clean OVER a foreign
    # 0.0.0.0:8000 socket and uvicorn's own wildcard bind then died on the
    # duplicate with WSAEADDRINUSE (bug #75); the loopback leg also catches a
    # foreign loopback server that would otherwise steal 127.0.0.1 routing
    # from a "successful" wildcard bind. On macOS/Linux wildcard-vs-specific
    # conflicts both ways, so the wildcard leg covers specific-interface
    # occupants too. A port counts as free only when both legs bind cleanly.
    # Bind only, never listen() (listening triggers the macOS app-firewall
    # prompt on unsigned dev builds), and no SO_REUSEADDR (it would mask the
    # very conflicts this probe exists to detect). When the preferred port
    # fails only because of the last instance's TIME_WAIT, POSIX keeps it
    # (``_only_time_wait_holds``).
    def _binds_cleanly(candidate: int):
        port = candidate
        for addr in ("0.0.0.0", "127.0.0.1"):
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                sock.bind((addr, port))
                port = sock.getsockname()[1]
            except OSError:
                return None
            finally:
                sock.close()
        return port

    port = _binds_cleanly(preferred)
    if port is not None:
        return port
    for _ in range(5):
        port = _binds_cleanly(0)
        if port is not None:
            return port
    # Last resort: a wildcard-bindable ephemeral port; boot_daemon_with_retry
    # covers any residual conflict.
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("0.0.0.0", 0))
        return sock.getsockname()[1]
    finally:
        sock.close()


def _local_opener():
    """urllib opener for loopback health probes, bypassing every proxy.

    A bare urlopen honors http_proxy env vars and the Windows registry proxy —
    on machines running Clash/V2Ray/corp agents that routes the 127.0.0.1
    probe through the proxy and reports a healthy daemon as down.
    """
    import urllib.request
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _keeper_settings(port: int, timeout: float = 2) -> dict | None:
    """The daemon's settings payload, or None when the port is not keeper's.

    keeper and Orbital share the ``/api/v2/settings`` health route, and a
    machine with Orbital installed has its daemon on the same default port.
    The ``app`` marker is what tells the two apart.
    """
    import json

    try:
        resp = _local_opener().open(
            f"http://127.0.0.1:{port}/api/v2/settings", timeout=timeout)
        if resp.status != 200:
            return None
        data = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None
    return data if isinstance(data, dict) and data.get("app") == "keeper" else None


def is_already_running(port: int = 8123) -> bool:
    return _keeper_settings(port) is not None


def _frozen_base_dir() -> str:
    """Return the base directory for bundled resources.

    On macOS .app bundles the executable lives in Contents/MacOS/ but
    manually-copied resources (web/, assets/) live in Contents/Resources/.
    On Windows the resources sit alongside the executable.
    """
    exe_dir = os.path.dirname(sys.executable)
    resources_dir = os.path.join(os.path.dirname(exe_dir), "Resources")
    if os.path.isdir(resources_dir):
        return resources_dir
    return exe_dir


def resolve_spa_dir() -> str:
    if getattr(sys, "frozen", False):
        spa = os.path.join(_frozen_base_dir(), "web")
    else:
        spa = os.path.join(os.path.dirname(__file__), "..", "..", "web", "dist")
    return os.path.abspath(spa)


def start_daemon(port: int):
    os.environ["KEEPER_SPA_DIR"] = resolve_spa_dir()
    os.environ["KEEPER_PORT"] = str(port)
    import uvicorn
    from keeper import pid_file
    from keeper.web.app import create_app
    pid_file.acquire_pid_file()
    app = create_app()
    config = uvicorn.Config(app, host="0.0.0.0", port=port, log_level="info")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    return server, thread


def wait_for_daemon(port: int, timeout: int = 15, server=None, thread=None) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _keeper_settings(port) is not None:
            return True
        # Fail fast on a dead daemon: a failed uvicorn bind logs ERROR and
        # returns from server.run() without raising, so the thread dies with
        # server.started False — polling HTTP for the rest of the window only
        # delays the error dialog (bug #75).
        if (
            thread is not None
            and not thread.is_alive()
            and (server is None or not getattr(server, "started", False))
        ):
            return False
        time.sleep(0.5)
    return False


def boot_daemon_with_retry(preferred: int):
    """Start the daemon, retrying once on a fresh random port if the first
    attempt dies outright (bug #75).

    The port probe is inherently TOCTOU-racy, and bind failures can have
    probe-invisible causes (Windows excluded port ranges, races) — one retry
    converts every port-conflict variant into a working app. A live-but-slow
    daemon is NOT retried: a second daemon beside it would just lose the
    pid-file race. Returns (port, server, thread); port is None on failure.
    """
    port = find_free_port(preferred)
    server, thread = start_daemon(port)
    if wait_for_daemon(port, server=server, thread=thread):
        return port, server, thread
    if not thread.is_alive():
        port = find_free_port(0)
        server, thread = start_daemon(port)
        if wait_for_daemon(port, server=server, thread=thread):
            return port, server, thread
    return None, server, thread


def resolve_icon_path() -> str:
    if getattr(sys, "frozen", False):
        base = _frozen_base_dir()
    else:
        base = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    # Always use .png — higher quality, works cross-platform.
    # NOTE: this is the *source* PNG for _png_to_hicon() (the Windows HICON
    # fallback decodes it via PIL). Do not make this return .ico — that would
    # reroute the working HICON path through PIL's ICO decoder. The webview
    # window icon is resolved separately by resolve_window_icon_path().
    icon = os.path.join(base, "assets", "icon.png")
    return os.path.abspath(icon)


def resolve_window_icon_path() -> str:
    """Icon path to hand to webview.start(icon=...).

    On Windows, pywebview forwards this to .NET System.Drawing.Icon, which only
    accepts .ico — a .png raises ArgumentException and crashes the main thread
    before any window is created, which in turn kills the daemon thread (GH
    #37/#38). Other backends (Cocoa on macOS, GTK on Linux) accept the .png.
    Falls back to the .png if icon.ico is missing from the bundle.
    """
    png = resolve_icon_path()
    if sys.platform == "win32":
        ico = os.path.join(os.path.dirname(png), "icon.ico")
        if os.path.exists(ico):
            return ico
    return png


def _png_to_hicon(png_path: str, size: int):
    """Convert a PNG file to a Windows HICON handle at the given size."""
    import ctypes
    from PIL import Image as PILImage

    img = PILImage.open(png_path).convert("RGBA").resize((size, size), PILImage.LANCZOS)
    # BGRA byte order for Windows HBITMAP
    pixels = img.tobytes("raw", "BGRA")

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", ctypes.c_uint32),
            ("biWidth", ctypes.c_int32),
            ("biHeight", ctypes.c_int32),
            ("biPlanes", ctypes.c_uint16),
            ("biBitCount", ctypes.c_uint16),
            ("biCompression", ctypes.c_uint32),
            ("biSizeImage", ctypes.c_uint32),
            ("biXPelsPerMeter", ctypes.c_int32),
            ("biYPelsPerMeter", ctypes.c_int32),
            ("biClrUsed", ctypes.c_uint32),
            ("biClrImportant", ctypes.c_uint32),
        ]

    class ICONINFO(ctypes.Structure):
        _fields_ = [
            ("fIcon", ctypes.c_bool),
            ("xHotspot", ctypes.c_uint32),
            ("yHotspot", ctypes.c_uint32),
            ("hbmMask", ctypes.c_void_p),
            ("hbmColor", ctypes.c_void_p),
        ]

    gdi32 = ctypes.windll.gdi32
    user32 = ctypes.windll.user32

    bmi = BITMAPINFOHEADER()
    bmi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    bmi.biWidth = size
    bmi.biHeight = -size  # top-down
    bmi.biPlanes = 1
    bmi.biBitCount = 32
    bmi.biCompression = 0  # BI_RGB

    # Create color bitmap
    dc = user32.GetDC(0)
    data_ptr = ctypes.c_void_p()
    hbm_color = gdi32.CreateDIBSection(
        dc, ctypes.byref(bmi), 0, ctypes.byref(data_ptr), None, 0)
    ctypes.memmove(data_ptr, pixels, len(pixels))
    user32.ReleaseDC(0, dc)

    # Create mask bitmap (all zeros = fully opaque, alpha in color bitmap)
    hbm_mask = gdi32.CreateBitmap(size, size, 1, 1, None)

    ii = ICONINFO()
    ii.fIcon = True
    ii.hbmMask = hbm_mask
    ii.hbmColor = hbm_color
    hicon = user32.CreateIconIndirect(ctypes.byref(ii))

    gdi32.DeleteObject(hbm_color)
    gdi32.DeleteObject(hbm_mask)
    return hicon


def _set_window_icon():
    """Set the keeper icon on the pywebview window (Windows only)."""
    try:
        import ctypes
        user32 = ctypes.windll.user32
        icon_path = resolve_icon_path()
        if not os.path.exists(icon_path):
            return
        WM_SETICON = 0x0080
        ICON_SMALL = 0
        ICON_BIG = 1
        sm_cxsmicon = user32.GetSystemMetrics(49)  # SM_CXSMICON
        sm_cxicon = user32.GetSystemMetrics(11)     # SM_CXICON
        hicon_sm = _png_to_hicon(icon_path, sm_cxsmicon)
        hicon_lg = _png_to_hicon(icon_path, sm_cxicon)
        if not hicon_sm and not hicon_lg:
            return
        for _ in range(50):
            hwnd = user32.FindWindowW(None, "keeper")
            if hwnd:
                if hicon_sm:
                    user32.SendMessageW(hwnd, WM_SETICON, ICON_SMALL, hicon_sm)
                if hicon_lg:
                    user32.SendMessageW(hwnd, WM_SETICON, ICON_BIG, hicon_lg)
                break
            time.sleep(0.1)
    except Exception:
        pass


# pywebview chrome strings (macOS menu bar, quit dialog, file pickers).
# Keyed off the OS language — the menu bar should match the system, which
# is also what the SPA's own zh auto-detect assumes.
_ZH_LOCALIZATION = {
    'global.quitConfirmation': '确定要退出吗？',
    'global.ok': '好',
    'global.quit': '退出',
    'global.cancel': '取消',
    'global.saveFile': '存储文件',
    'cocoa.menu.about': '关于',
    'cocoa.menu.services': '服务',
    'cocoa.menu.view': '显示',
    'cocoa.menu.edit': '编辑',
    'cocoa.menu.hide': '隐藏',
    'cocoa.menu.hideOthers': '隐藏其他',
    'cocoa.menu.showAll': '全部显示',
    'cocoa.menu.quit': '退出',
    'cocoa.menu.fullscreen': '进入全屏幕',
    'cocoa.menu.cut': '剪切',
    'cocoa.menu.copy': '拷贝',
    'cocoa.menu.paste': '粘贴',
    'cocoa.menu.selectAll': '全选',
    'windows.fileFilter.allFiles': '所有文件',
    'windows.fileFilter.otherFiles': '其他文件类型',
    'linux.openFile': '打开文件',
    'linux.openFiles': '打开多个文件',
    'linux.openFolder': '打开文件夹',
}


def _os_localization() -> dict | None:
    """pywebview localization dict for the OS language (None = English)."""
    import locale as sys_locale
    import warnings

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)
            lang = (sys_locale.getdefaultlocale()[0] or "").lower()
    except Exception:
        lang = ""
    if lang.startswith("zh"):
        return _ZH_LOCALIZATION
    return None


# Correct Evergreen Runtime client GUID — the installer's old probe used
# {F3017226-FE2A-4295-8BEE-13A6279B0638}, which does not exist, so it
# always reported the runtime as missing.
_WEBVIEW2_RUNTIME_GUID = "{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
_WEBVIEW2_DOWNLOAD_URL = "https://developer.microsoft.com/microsoft-edge/webview2/"


def _webview2_available() -> bool:
    """True when a WebView2 runtime (any channel) is registered.

    Without it pywebview silently degrades to the IE11 engine (MSHTML),
    which cannot execute the SPA bundle — the user gets a blank window
    with no error. Mirrors pywebview's own registry probe
    (webview/platforms/winforms.py `_is_chromium`).
    """
    if sys.platform != "win32":
        return True
    import winreg

    client_guids = [
        _WEBVIEW2_RUNTIME_GUID,                       # Evergreen runtime
        "{2CD8A007-E189-409D-A2C8-9AF4EF3C72AA}",     # Beta
        "{0D50BFEC-CD6A-4F9A-964C-C7416E3ACB10}",     # Dev
        "{65C35B14-6C1D-4122-AC46-7148CC9D6497}",     # Canary
    ]
    roots = [
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\EdgeUpdate\Clients"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\EdgeUpdate\Clients"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients"),
    ]
    for root, base in roots:
        for guid in client_guids:
            try:
                with winreg.OpenKey(root, base + "\\" + guid) as key:
                    pv, _ = winreg.QueryValueEx(key, "pv")
                    if pv and pv != "0.0.0.0":
                        return True
            except OSError:
                continue
    return False


def _fail_missing_webview2() -> None:
    """Native dialog (bilingual by OS language) + download page, then exit.

    Must not use pywebview for the dialog — pywebview IS the broken layer.
    """
    import ctypes
    import webbrowser

    if _os_localization() is not None:
        title = "keeper 需要 WebView2"
        msg = (
            "未检测到 Microsoft Edge WebView2 运行时，keeper 无法显示界面。\n\n"
            "点击“确定”将打开下载页面，安装后请重新启动 keeper。"
        )
    else:
        title = "keeper needs WebView2"
        msg = (
            "The Microsoft Edge WebView2 Runtime was not found, so keeper "
            "cannot display its interface.\n\n"
            "Click OK to open the download page, then restart keeper after "
            "installing the runtime."
        )
    try:
        ctypes.windll.user32.MessageBoxW(0, msg, title, 0x00000040)  # MB_ICONINFORMATION
    except Exception:
        pass
    try:
        webbrowser.open(_WEBVIEW2_DOWNLOAD_URL)
    except Exception:
        pass
    sys.exit(1)


#: Whether the window is currently hidden *by the close button* (as opposed
#: to minimized by the user, which AppKit restores on its own).
_close_state: dict[str, bool] = {"hidden": False}


def _quit_jobs_prompt(n: int, agents: int = 0) -> tuple[str, str, str, str]:
    """(title, message, quit label, cancel label) in the OS language.
    ``n`` running background jobs, ``agents`` projects with an agent mid-turn
    or a worker running."""
    if _os_localization() is not None:
        if agents > 0:
            return ("退出 keeper？", "智能体还在工作。退出会结束它们。", "退出", "取消")
        return ("退出 keeper？", f"还有 {n} 个后台任务正在运行。退出会结束它们。",
                "退出", "取消")
    if agents > 0:
        return ("Quit keeper?", "Agents are still working. Quitting stops them.",
                "Quit", "Cancel")
    return ("Quit keeper?",
            f"{n} background job(s) are still running. Quitting stops them.",
            "Quit", "Cancel")


def _ask_quit_with_jobs(n: int, agents: int = 0) -> bool:
    """Native Quit / Cancel. True = quit. Any failure to ask quits (a broken
    dialog must never trap the user in the app)."""
    title, message, quit_label, cancel_label = _quit_jobs_prompt(n, agents)
    try:
        if sys.platform == "win32":
            import ctypes

            MB_OKCANCEL, MB_ICONWARNING, MB_SETFOREGROUND, IDOK = 0x1, 0x30, 0x10000, 1
            answer = ctypes.windll.user32.MessageBoxW(
                0, message, title, MB_OKCANCEL | MB_ICONWARNING | MB_SETFOREGROUND)
            return answer == IDOK
    except Exception:
        _boot_logger().exception("Could not show the quit-with-jobs dialog")
    return True


def _running_task_count() -> int:
    """Number of tasks currently marked running across all registered
    projects (TaskStore 口径: status == "running")."""
    try:
        from keeper.projects import load_registry
        from keeper.tasks import TaskStore

        return sum(
            1
            for project in load_registry().projects.values()
            for task in TaskStore.load(project.root).tasks
            if task.status == "running"
        )
    except Exception:
        return 0


def confirm_quit() -> bool:
    """True when keeper may quit now: no background task is running, or the
    user chose Quit."""
    n = _running_task_count()
    if n <= 0:
        return True
    return _ask_quit_with_jobs(n)


def _exit_app(port: int) -> None:
    """The desktop's one way out: end every worker tree, release the PID
    file, exit (``os._exit`` skips the app's shutdown hooks, so the workers
    are ended here)."""
    from keeper import dispatch, pid_file

    try:
        dispatch.kill_live_workers()
    except Exception:
        _boot_logger().exception("Could not stop background workers on quit")
    pid_file.release_pid_file()  # os._exit skips atexit (spec 134 W7)
    os._exit(0)


def _handle_window_close(window) -> bool:
    """pywebview ``closing`` handler: False keeps the window (hidden), True
    lets it close. The WebView is not torn down while hidden, so the
    WebSocket state is live on reshow."""
    try:
        window.hide()
        _close_state["hidden"] = True
    except Exception:
        pass
    return False


def _stderr_log_tail(max_lines: int = 5) -> str:
    """Last ERROR lines (or last lines) of keeper-stderr.log, for the failure
    dialog — the generic "check logs" message points at a folder Windows hides
    by default, which cost a full support round-trip on bug #75.
    """
    try:
        try:
            sys.stderr.flush()  # the frozen build's stderr IS this file
        except Exception:
            pass
        path = os.path.join(_get_log_path(), "keeper-stderr.log")
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = [line.rstrip() for line in f if line.strip()]
        # The file is appended across launches: only this launch's lines.
        for i in range(len(lines) - 1, -1, -1):
            if lines[i].startswith(_LAUNCH_MARKER):
                lines = lines[i + 1:]
                break
        errors = [line for line in lines if "ERROR" in line]
        return "\n".join((errors or lines)[-max_lines:])
    except Exception:
        return ""


# Every desktop shell puts its own icon in the Windows notification area, so
# "one keeper" has to mean one process (bug #54). The name is unprefixed and
# therefore lives in the caller's *session* namespace ("Local\"), not "Global\":
# a second logged-in user (fast user switching, RDP) has their own notification
# area and must get their own keeper, not a refusal.
SINGLE_INSTANCE_MUTEX_NAME = "KeeperDesktopShell"

# The mutex is owned by its handle, and a kernel mutex dies with the process
# holding it — that is why this beats the daemon PID file, which needs a
# liveness dance. Parked in a module global so it is never garbage collected.
_single_instance_mutex = None


def _acquire_single_instance(name: str = SINGLE_INSTANCE_MUTEX_NAME) -> bool:
    """Claim the desktop-shell mutex. True means this process is the only shell.

    Non-Windows platforms and any ctypes failure return True: the guard must
    never be the reason keeper refuses to start.
    """
    global _single_instance_mutex

    if sys.platform != "win32":
        return True

    try:
        import ctypes

        ERROR_ALREADY_EXISTS = 183
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.CreateMutexW(None, False, name)
        last_error = kernel32.GetLastError()
        if not handle:
            return True
        _single_instance_mutex = handle
        return last_error != ERROR_ALREADY_EXISTS
    except Exception:
        return True


def _activate_existing_window(title: str = "keeper") -> bool:
    """Surface the already-running shell's window. True if one was found.

    The running instance may have been hidden by the close-to-tray path
    (`window.hide()`), so this both un-hides and un-minimizes it. FindWindowW
    enumerates by title regardless of visibility.
    """
    if sys.platform != "win32":
        return False

    try:
        import ctypes

        SW_SHOW = 5
        SW_RESTORE = 9
        user32 = ctypes.windll.user32
        hwnd = user32.FindWindowW(None, title)
        if not hwnd:
            return False
        user32.ShowWindow(hwnd, SW_SHOW)
        user32.ShowWindow(hwnd, SW_RESTORE)
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Spec 134 A4 — always come back
# ---------------------------------------------------------------------------
#
# A frozen keeper stays alive (on Windows the close button hides it to the
# tray), keeps the single-instance mutex and the daemon PID file, and every
# relaunch used to either re-show the frozen window or die on an uncaught
# ``DaemonAlreadyRunning``. Now: a frozen instance is detected (hung window,
# or its daemon does not answer), the user is asked "End it and start
# again", and any boot failure is logged at ERROR and shown in a window.

_DAEMON_ANSWER_TIMEOUT_S = 5.0


def _boot_logger():
    import logging

    return logging.getLogger("keeper.desktop")


def _can_offer_end_and_restart() -> bool:
    """Only the packaged app offers to end another instance. A run from
    source (tests start this module) never kills a process on a click."""
    return bool(getattr(sys, "frozen", False))


def _recorded_daemon() -> tuple[int | None, dict | None]:
    """The PID in the daemon PID file and its identity sidecar."""
    from keeper import pid_file

    path = pid_file._DEFAULT_PID_PATH
    try:
        pid = int(path.read_text().strip())
    except (OSError, ValueError):
        return None, None
    return pid, pid_file.read_pid_meta(path)


def _daemon_answers(meta: dict | None,
                    timeout: float = _DAEMON_ANSWER_TIMEOUT_S) -> bool:
    """Whether the recorded daemon serves its health route in *timeout* s."""
    port = 8123
    try:
        if meta and meta.get("port"):
            port = int(meta["port"])
    except (TypeError, ValueError):
        pass
    return _keeper_settings(port, timeout=timeout) is not None


def _window_is_hung(title: str = "keeper") -> bool:
    """Windows: the running shell's window exists and is not answering."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes

        user32 = ctypes.windll.user32
        hwnd = user32.FindWindowW(None, title)
        return bool(hwnd) and bool(user32.IsHungAppWindow(hwnd))
    except Exception:
        return False


def _existing_instance_is_responsive() -> bool:
    """The running shell can be handed the launch: its window answers and,
    when a daemon is recorded, the daemon answers too."""
    if _window_is_hung():
        return False
    pid, meta = _recorded_daemon()
    if pid is None:
        return True
    return _daemon_answers(meta)


def _unresponsive_prompt() -> tuple[str, str, str, str]:
    """(title, message, end label, cancel label) in the OS language."""
    if _os_localization() is not None:
        return (
            "keeper 没有响应",
            "keeper 正在运行，但没有响应。\n\n要结束它并重新启动吗？"
            "它正在运行的命令也会被结束。",
            "结束并重新启动", "取消",
        )
    return (
        "keeper is not responding",
        "keeper is running but not responding.\n\nEnd it and start again? "
        "Commands it is running will be stopped too.",
        "End and Start Again", "Cancel",
    )


def _confirm_end_unresponsive() -> bool:
    """Native Yes/No: "keeper is not responding — End it and start again"."""
    title, message, end_label, cancel_label = _unresponsive_prompt()
    try:
        if sys.platform == "win32":
            import ctypes

            MB_YESNO, MB_ICONWARNING, MB_SETFOREGROUND, IDYES = 0x4, 0x30, 0x10000, 6
            answer = ctypes.windll.user32.MessageBoxW(
                0, message, title, MB_YESNO | MB_ICONWARNING | MB_SETFOREGROUND)
            return answer == IDYES
    except Exception:
        _boot_logger().exception("Could not show the not-responding dialog")
    return False


def _looks_like_orbital(proc) -> bool:
    # Only packaged builds offer to end a process, and there the daemon is
    # the keeper binary itself, never a Python interpreter: a reused PID now
    # held by someone's python script must not be ended.
    try:
        name = (proc.name() or "").lower()
    except Exception:
        return False
    return name.startswith("keeper")


def _end_process_tree(pid: int, meta: dict | None) -> bool:
    """End the unresponsive instance and what it started. True when gone.

    Only the process the PID file describes: with a sidecar its create time
    must match (a reused PID is left alone and counts as gone); without one
    (an older build) it must at least look like keeper.
    """
    import psutil

    try:
        proc = psutil.Process(pid)
        if meta and meta.get("pid") == pid and meta.get("create_time") is not None:
            if abs(proc.create_time() - float(meta["create_time"])) > 1.0:
                return True
        elif not _looks_like_orbital(proc):
            _boot_logger().error("PID %d does not look like keeper; not ending it", pid)
            return False
        procs = proc.children(recursive=True) + [proc]
    except psutil.NoSuchProcess:
        return True
    except Exception:
        _boot_logger().exception("Could not inspect PID %d", pid)
        return False
    for p in procs:
        try:
            p.kill()
        except psutil.NoSuchProcess:
            pass
        except Exception:
            _boot_logger().warning("Could not end PID %s", getattr(p, "pid", "?"))
    _gone, alive = psutil.wait_procs(procs, timeout=10)
    if proc in alive:
        _boot_logger().error("PID %d did not exit after being ended", pid)
        return False
    _boot_logger().warning("Ended the unresponsive keeper (PID %d)", pid)
    return True


def _offer_end_and_restart(pid: int, meta: dict | None) -> bool:
    """Ask, then end. True when the old instance is gone and boot may go on."""
    if not _can_offer_end_and_restart():
        return False
    if not _confirm_end_unresponsive():
        _boot_logger().info("User kept the unresponsive keeper (PID %d)", pid)
        return False
    return _end_process_tree(pid, meta)


def _show_boot_failure(headline: str, message: str | None = None) -> None:
    """The "could not start" window (pywebview), with the stderr tail."""
    import html as _html
    import webview

    detail = _stderr_log_tail()
    message_html = f"<p>{_html.escape(message)}</p>" if message else ""
    detail_html = (
        f"<pre style='white-space:pre-wrap'>{_html.escape(detail)}</pre>"
        if detail
        else ""
    )
    webview.create_window(
        "keeper \\u2014 Error",
        html=f"<h2>{_html.escape(headline)}</h2>{message_html}{detail_html}"
        f"<p>Check logs in {_get_log_path()}</p>",
    )
    webview.start()


def _boot_or_report(preferred: int, _retried: bool = False):
    """Boot the daemon; on failure log at ERROR, show a window, return None.

    ``DaemonAlreadyRunning`` means another instance owns the PID file. If its
    daemon answers, this launch opens a window on it. If not, the user may
    end it and this launch boots in its place.
    """
    from keeper.pid_file import DaemonAlreadyRunning

    try:
        port, _server, _thread = boot_daemon_with_retry(preferred)
    except DaemonAlreadyRunning as exc:
        _boot_logger().error("keeper could not start: %s", exc)
        pid, meta = _recorded_daemon()
        # No PID in the error: another instance held the claim lock and had
        # not recorded one yet. Use what the file says now, if anything.
        owner = exc.existing_pid if exc.existing_pid is not None else pid
        if owner is None:
            _show_boot_failure(
                "keeper is already starting",
                "Another keeper is starting. Wait a moment, then start "
                "keeper again.",
            )
            return None
        if meta is not None and meta.get("pid") == owner and _daemon_answers(meta):
            return int(meta.get("port") or preferred)
        if not _retried and _offer_end_and_restart(owner, meta):
            return _boot_or_report(preferred, _retried=True)
        _show_boot_failure(
            "keeper is already running",
            f"Another keeper (PID {owner}) is running but not "
            "responding. End it in Task Manager (Windows) or Activity Monitor "
            "(macOS), then start keeper again.",
        )
        return None
    except Exception as exc:
        _boot_logger().exception("keeper could not start")
        try:
            import traceback

            traceback.print_exc()  # the frozen build's stderr is the log file
        except Exception:
            pass
        _show_boot_failure("Failed to start daemon", str(exc) or type(exc).__name__)
        return None
    if port is None:
        _boot_logger().error("keeper could not start: the daemon did not answer")
        _show_boot_failure("Failed to start daemon")
    return port


def local_file_entries(paths) -> list[dict]:
    """The composer's path attachments for these picked/dropped paths.

    Desktop app only: a file is attached by its absolute local path, never
    uploaded. Each entry is ``{path, name, size, mime}``; ``path`` is the
    realpath, ``name`` the file's own name. Folders, missing paths and
    anything that is not a regular file are left out.
    """
    import mimetypes
    import stat as _stat
    out: list[dict] = []
    for p in paths or ():
        if not isinstance(p, str) or not p or not os.path.isabs(p):
            continue
        real = os.path.realpath(p)
        try:
            st = os.stat(real)
        except OSError:
            continue
        if not _stat.S_ISREG(st.st_mode):
            continue
        out.append({
            "path": real,
            "name": os.path.basename(p),
            "size": st.st_size,
            "mime": mimetypes.guess_type(real)[0] or "application/octet-stream",
        })
    return out


def pick_files_with(open_dialog) -> list[dict]:
    """Run the native multi-select open dialog and return the picked files
    as :func:`local_file_entries`. ``open_dialog()`` → paths or None (cancel)."""
    try:
        picked = open_dialog()
    except Exception:
        return []
    return local_file_entries(list(picked or ()))


def dropped_file_entries(event) -> list[dict]:
    """The real paths of files dropped on the window, from pywebview's
    serialized drop event (``dataTransfer.files[i].pywebviewFullPath``)."""
    try:
        files = (event or {}).get("dataTransfer", {}).get("files", []) or []
    except AttributeError:
        return []
    paths = [f.get("pywebviewFullPath") for f in files if isinstance(f, dict)]
    return local_file_entries([p for p in paths if p])


# The SPA listens for this event to turn a drop into path attachments.
NATIVE_DROP_EVENT = "keeper:native-drop"


def native_drop_js(entries: list[dict]) -> str:
    """JS that hands dropped files' real paths to the SPA."""
    import json
    return (f"window.dispatchEvent(new CustomEvent({json.dumps(NATIVE_DROP_EVENT)}, "
            f"{{detail: {json.dumps(entries)}}}))")


def pick_files_in(window) -> list[dict]:
    """The native multi-select open dialog of ``window``, as path entries."""
    import webview
    open_kind = getattr(getattr(webview, "FileDialog", None), "OPEN", None)
    if open_kind is None:
        open_kind = webview.OPEN_DIALOG
    return pick_files_with(lambda: window.create_file_dialog(
        open_kind,
        directory=os.path.expanduser("~"),
        allow_multiple=True,
    ))


def install_native_drop(window) -> None:
    """Drag and drop onto a composer attaches by real path (desktop app).

    A file dropped into the web view arrives as a File with no path. With a
    Python drop listener registered, pywebview records the pasteboard's file
    URLs natively and puts each file's real path on the serialized drop event
    (``pywebviewFullPath``); this handler hands those paths to the SPA.
    ``__keeperNativeDrop`` tells the SPA to wait for them; a file that comes
    back without a path is uploaded as before.

    Runs on every ``loaded``: a reload drops the page's JS listener. After
    one, pywebview may call more than one Python handler per drop; the SPA
    takes the first event per drop and ignores the rest.
    """
    try:
        from webview.dom import DOMEventHandler
    except Exception:
        return

    def _on_drop(event):
        entries = dropped_file_entries(event)
        try:
            window.evaluate_js(native_drop_js(entries))
        except Exception:
            pass

    try:
        window.dom.document.events.drop += DOMEventHandler(_on_drop, False, False)
        window.evaluate_js("window.__keeperNativeDrop = true")
    except Exception:
        # Older pywebview / no DOM API: drops keep uploading.
        pass


def _is_foreign_url(url: str | None, port: int) -> bool:
    """Return True iff `url` is an http(s) URL whose origin is not this app's.

    Used by open_window()'s `loaded` guard to detect a same-frame navigation
    that escaped the SPA (pywebview only routes NEW-WINDOW navigations to the
    system browser; same-frame navigations sail through unchecked). None,
    empty, `about:blank`, `data:`, `file:`, and the app's own origin
    (127.0.0.1 or localhost, defensively, at `port`) are all "not foreign" —
    only a navigation that would actually leave the SPA counts.

    Origin comparison is a real URL parse (scheme/host/port), not a
    startswith — a lookalike host like `127.0.0.1:{port}.evil.com` must count
    as foreign rather than matching a naive prefix check.
    """
    import urllib.parse

    if not url:
        return False
    try:
        parsed = urllib.parse.urlsplit(url)
    except ValueError:
        return True
    if parsed.scheme not in ("http", "https"):
        return False
    if parsed.hostname not in ("127.0.0.1", "localhost"):
        return True
    try:
        parsed_port = parsed.port
    except ValueError:
        # e.g. "127.0.0.1:8000.evil.com" — host matches but the port segment
        # isn't a real port, so this is not actually our app origin.
        return True
    app_port = parsed_port if parsed_port is not None else (443 if parsed.scheme == "https" else 80)
    return app_port != port


def webview_storage_kwargs(data_dir: str) -> dict:
    """``webview.start`` options that keep the window's web storage.

    pywebview defaults to private mode, whose WebView2 profile is a fresh
    temporary folder each launch, so localStorage did not survive a restart:
    the language choice (``keeper.locale``) and the first-journey tour state
    were forgotten every time. Persisted under the app's data dir instead.
    """
    return {"private_mode": False,
            "storage_path": os.path.join(data_dir, "webview")}


_window = None


def open_window(port: int):
    global _window
    import webview

    # Fail LOUDLY when the WebView2 runtime is absent — pywebview would
    # otherwise fall back to the IE11 engine and show a blank window.
    if not _webview2_available():
        _fail_missing_webview2()

    # If window already exists (hidden), just show it
    if _window is not None:
        try:
            _window.show()
        except Exception:
            pass
        return

    class Api:
        def report_error(self, text):
            """Frontend crash reporter: append render errors to a log file.

            Injected from _install_error_reporter below so ErrorBoundary's
            console.error survives in a windowed build (no devtools).
            """
            try:
                log_dir = _get_log_path()
                os.makedirs(log_dir, exist_ok=True)
                path = os.path.join(log_dir, "ui-errors.log")
                with open(path, "a", encoding="utf-8") as handle:
                    handle.write(
                        f"\n=== {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n{text}\n"
                    )
            except Exception:
                pass
            return {"status": "ok"}

        def pick_folder(self):
            result = window.create_file_dialog(
                webview.FOLDER_DIALOG,
                directory=os.path.expanduser("~"),
            )
            return result[0] if result else None

        def pick_files(self):
            """Composer attach button (desktop app): pick files, get their
            absolute paths. Nothing is uploaded and there is no size cap."""
            return pick_files_in(window)

        def set_titlebar_theme(self, theme):
            """The page's theme ("light" / "dark"), reported by
            ``win_titlebar.THEME_WATCH_JS``: the native Windows title bar
            follows it. A no-op on the other systems."""
            if sys.platform != "win32":
                return False
            from keeper.desktop import win_titlebar
            return win_titlebar.apply_titlebar_theme(
                win_titlebar.window_handle(window), theme)

    # Set icon in background thread (needs window to exist first)
    icon_thread = threading.Thread(target=_set_window_icon, daemon=True)
    icon_thread.start()

    def _install_error_reporter(window):
        """Forward renderer errors to Api.report_error (windowed builds have
        no devtools). Idempotent: `loaded` re-fires on reload."""
        try:
            window.evaluate_js(
                """
                (function(){
                  if (window.__keeperErrHook) return;
                  window.__keeperErrHook = true;
                  const send = (s) => { try { window.pywebview.api.report_error(String(s)); } catch(e){} };
                  const orig = console.error;
                  console.error = function(...args){
                    try {
                      send(args.map(a => (a && a.stack) ? a.stack : String(a)).join(' '));
                    } catch(e){}
                    return orig.apply(console, args);
                  };
                  window.addEventListener('error', e => send('window.error: ' + ((e.error && e.error.stack) || e.message)));
                  window.addEventListener('unhandledrejection', e => send('unhandledrejection: ' + ((e.reason && e.reason.stack) || e.reason)));
                })();
                """
            )
        except Exception:
            pass

    def _on_closing():
        """Intercept window close — hide instead of closing (spec 115 §6).

        On Windows/Linux: hidden to the tray; quit happens via the tray menu
        (os._exit).
        """
        return _handle_window_close(window)

    def _on_loaded():
        """Origin guard: catch a same-frame navigation that escaped the SPA.

        Fix A (MarkdownContent.tsx) already externalizes known external links
        via target="_blank", which pywebview routes to the system browser. This
        is defense-in-depth for anything that slips past it (a stray anchor
        without target=_blank, a window.location script, a future component) —
        the desktop shell has no browser chrome, so an in-place navigation away
        from the SPA would otherwise strand the user with no way back short of
        quit + reopen. Reloading the SPA below re-fires `loaded`, but at the
        app's own origin, which is a no-op — no re-entry loop.
        """
        import webbrowser

        try:
            current = window.get_current_url()
            if not _is_foreign_url(current, port):
                return
        except Exception:
            # Never let the guard crash pywebview's event dispatch — an
            # unclassifiable URL just means we leave the window alone.
            return
        try:
            webbrowser.open(current)
        except Exception:
            pass
        try:
            window.load_url(app_url)
        except Exception:
            pass

    app_url = f"http://127.0.0.1:{port}"

    _window = webview.create_window(
        title="keeper",
        url=app_url,
        width=1200,
        height=800,
        min_size=(800, 600),
        text_select=True,
        js_api=Api(),
        frameless=False,
        # Must be False whenever frameless is on: pywebview implements easy_drag
        # by making the *entire* WebKitHost surface a drag handle, so dragging to
        # select text in the chat would drag the window instead. With it off,
        # drag comes from the native (now transparent) titlebar band only.
        easy_drag=False,
    )
    window = _window
    window.events.closing += _on_closing
    window.events.loaded += _on_loaded
    window.events.loaded += lambda: _install_error_reporter(window)
    window.events.loaded += lambda: install_native_drop(window)
    if sys.platform == "win32":
        from keeper.desktop import win_titlebar
        window.events.loaded += lambda: win_titlebar.watch_theme(window)
    start_kwargs = webview_storage_kwargs(
        os.path.join(os.path.expanduser("~"), ".keeper"))
    localization = _os_localization()
    if localization:
        start_kwargs["localization"] = localization
    if sys.platform == "win32":
        # Declare the only renderer that can run the SPA. (pywebview still
        # falls back to MSHTML internally if WebView2 vanished after the
        # guard above — the guard is what produces the loud failure.)
        start_kwargs["gui"] = "edgechromium"
    webview.start(icon=resolve_window_icon_path(), **start_kwargs)


# Flags main() knows how to act on. Anything else must not reach the GUI path.
_RECOGNIZED_FLAGS = ()


def _unrecognized_args(argv) -> list:
    """Return the arguments main() does not understand.

    `-psn_*` is what macOS LaunchServices hands a bundled app on launch; it is
    not a request to do anything and must never keep keeper from starting.
    """
    return [
        arg for arg in argv
        if arg not in _RECOGNIZED_FLAGS and not arg.startswith("-psn_")
    ]


def main():
    # Refuse to start the GUI on arguments we do not understand. A stray argv
    # used to fall straight through to the daemon + window + tray path — which
    # is how request_elevation()'s re-exec of the frozen exe would have spawned
    # a second tray icon.
    unknown = _unrecognized_args(sys.argv[1:])
    if unknown:
        try:
            print(
                "keeper: unrecognized argument(s): " + " ".join(unknown),
                file=sys.stderr,
            )
            print(
                "Usage: keeper [" + " | ".join(_RECOGNIZED_FLAGS) + "]",
                file=sys.stderr,
            )
        except Exception:
            pass
        sys.exit(2)

    # Single-instance guard — before any daemon, window, or tray work, because
    # a second shell means a second tray icon.
    if not _acquire_single_instance():
        if _existing_instance_is_responsive():
            if _activate_existing_window():
                sys.exit(0)
        else:
            # Spec 134 W6: the running instance is frozen (hung window, or a
            # daemon that does not answer). Re-showing it is no help; offer
            # to end it and start again.
            pid, meta = _recorded_daemon()
            if pid is None or not _offer_end_and_restart(pid, meta):
                _activate_existing_window()
                sys.exit(0)
        # Fail OPEN: the mutex is held but nothing answers to it — a wedged
        # instance with no window. Being locked out of keeper entirely is a
        # worse bug than the duplicate icon this guard exists to prevent.

    PORT = 8123

    if is_already_running(PORT):
        port = PORT
    else:
        port = _boot_or_report(PORT)
        if port is None:
            return

    def shutdown():
        _exit_app(port)

    from keeper.desktop.tray import start_tray

    tray_thread = threading.Thread(
        target=start_tray,
        args=(port, lambda: open_window(port), shutdown),
        kwargs={"confirm_quit_fn": confirm_quit},
        daemon=True,
    )
    tray_thread.start()

    open_window(port)

    # Windows/Linux: system tray keeps app alive after window close.
    # User quits via tray menu → shutdown() → _exit_app().
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        # Any exit from here has to take the icon with it. Windows keeps
        # showing a dead process's tray icon until the user sweeps the
        # pointer over it, so an un-deleted icon is a visible ghost.
        from keeper.desktop.tray import hide_tray

        hide_tray()


if __name__ == "__main__":
    main()
