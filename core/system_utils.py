"""Windows system utilities: UAC elevation, silent PowerShell/CMD runner, DPI, and screen capture."""

from __future__ import annotations

import ctypes
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from core.logger import get_logger

logger = get_logger("SystemUtils")

# Windows subprocess flag that completely prevents console window flicker
CREATE_NO_WINDOW = 0x08000000


@dataclass
class CommandResult:
    """Structured result of a hidden CMD or PowerShell command."""

    command: str
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False

    @property
    def success(self) -> bool:
        return self.returncode == 0 and not self.timed_out

    @property
    def combined_output(self) -> str:
        parts = [p.strip() for p in (self.stdout, self.stderr) if p and p.strip()]
        return "\n".join(parts)


# ---------------------------------------------------------------------------
# UAC / Administrator Privilege Helpers
# ---------------------------------------------------------------------------

def is_admin() -> bool:
    """Return True if the current process has Administrator privileges on Windows."""
    if sys.platform != "win32":
        return False
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def elevate_as_admin(extra_args: list[str] | None = None) -> bool:
    """Re-launch the application with UAC elevation prompt (``runas``).

    Returns True if ShellExecuteW succeeded (caller should exit current process).
    """
    if sys.platform != "win32":
        return False
    try:
        args = list(sys.argv[1:]) if not getattr(sys, "frozen", False) else list(sys.argv[1:])
        if extra_args:
            args.extend(extra_args)

        if getattr(sys, "frozen", False):
            executable = str(Path(sys.executable).resolve())
            params = subprocess.list2cmdline(args)
        else:
            pythonw = Path(sys.executable).resolve().with_name("pythonw.exe")
            executable = str(pythonw if pythonw.exists() else Path(sys.executable).resolve())
            script = str(Path(sys.argv[0]).resolve())
            params = subprocess.list2cmdline([script, *args])

        # SW_SHOWNORMAL = 1
        ret = ctypes.windll.shell32.ShellExecuteW(None, "runas", executable, params, None, 1)
        if ret > 32:
            logger.info("Đã yêu cầu nâng quyền Administrator (UAC).")
            return True
        logger.warning("Người dùng từ chối hoặc lỗi nâng quyền UAC (mã=%s).", ret)
        return False
    except Exception as exc:
        logger.error("Lỗi khi gọi nâng quyền UAC: %s", exc)
        return False


def enable_dpi_awareness() -> None:
    """Enable crisp Per-Monitor V2 DPI scaling on Windows 10/11."""
    if sys.platform != "win32":
        return
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass


class SingleInstanceLock:
    """Prevent launching duplicate WinAutoFix AI system tray instances."""

    def __init__(self, mutex_name: str = "Global\\WinAutoFixAI_SingleInstance_Mutex") -> None:
        self._mutex_name = mutex_name
        self._handle: Any = None

    def acquire(self) -> bool:
        """Return True if this process owns the mutex, False if another instance is running."""
        if sys.platform != "win32":
            return True
        try:
            kernel32 = ctypes.windll.kernel32
            self._handle = kernel32.CreateMutexW(None, False, self._mutex_name)
            # ERROR_ALREADY_EXISTS = 183
            if kernel32.GetLastError() == 183:
                self.release()
                return False
            return True
        except Exception:
            return True

    def release(self) -> None:
        if sys.platform == "win32" and self._handle:
            try:
                ctypes.windll.kernel32.CloseHandle(self._handle)
            except Exception:
                pass
            self._handle = None


# ---------------------------------------------------------------------------
# Silent Subprocess Execution (Zero Black Console Window Flash)
# ---------------------------------------------------------------------------

def _hidden_popen_kwargs() -> dict[str, Any]:
    """Build subprocess kwargs that completely hide CMD/PowerShell windows on Windows."""
    kwargs: dict[str, Any] = {}
    if sys.platform == "win32":
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = 0  # SW_HIDE
        kwargs["startupinfo"] = startupinfo
        kwargs["creationflags"] = CREATE_NO_WINDOW
    return kwargs


def run_hidden_powershell(script: str, timeout: int = 120) -> CommandResult:
    """Execute a PowerShell script silently with UTF-8 output and no visible window."""
    if sys.platform != "win32":
        return CommandResult(
            command=script,
            returncode=1,
            stdout="",
            stderr="PowerShell chỉ khả dụng trên hệ điều hành Windows.",
        )

    wrapped = (
        "$OutputEncoding = [System.Text.Encoding]::UTF8; "
        "[Console]::OutputEncoding = [System.Text.Encoding]::UTF8; "
        f"{script}"
    )
    args = [
        "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-WindowStyle",
        "Hidden",
        "-Command",
        wrapped,
    ]
    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            **_hidden_popen_kwargs(),
        )
        return CommandResult(
            command=script,
            returncode=proc.returncode,
            stdout=proc.stdout.strip(),
            stderr=proc.stderr.strip(),
        )
    except subprocess.TimeoutExpired:
        return CommandResult(
            command=script,
            returncode=-1,
            stdout="",
            stderr=f"Lệnh vượt quá thời gian chờ ({timeout} giây).",
            timed_out=True,
        )
    except Exception as exc:
        return CommandResult(
            command=script,
            returncode=-1,
            stdout="",
            stderr=str(exc),
        )


def run_hidden_cmd(command: str, timeout: int = 120) -> CommandResult:
    """Execute a CMD command silently with UTF-8 codepage and no visible window."""
    if sys.platform != "win32":
        return CommandResult(
            command=command,
            returncode=1,
            stdout="",
            stderr="CMD chỉ khả dụng trên hệ điều hành Windows.",
        )

    args = ["cmd.exe", "/c", f"chcp 65001 >nul & {command}"]
    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            **_hidden_popen_kwargs(),
        )
        return CommandResult(
            command=command,
            returncode=proc.returncode,
            stdout=proc.stdout.strip(),
            stderr=proc.stderr.strip(),
        )
    except subprocess.TimeoutExpired:
        return CommandResult(
            command=command,
            returncode=-1,
            stdout="",
            stderr=f"Lệnh vượt quá thời gian chờ ({timeout} giây).",
            timed_out=True,
        )
    except Exception as exc:
        return CommandResult(
            command=command,
            returncode=-1,
            stdout="",
            stderr=str(exc),
        )


def run_hidden_auto(command: str, timeout: int = 120) -> CommandResult:
    """Automatically choose PowerShell or CMD depending on command syntax."""
    cmd_strip = command.strip()
    lower = cmd_strip.lower()

    # Pure CMD built-ins or classic networking/system utilities
    cmd_prefixes = (
        "ipconfig",
        "netsh",
        "sfc",
        "dism",
        "sc ",
        "net ",
        "taskkill",
        "chkdsk",
        "gpupdate",
        "rundll32",
        "del ",
        "rd ",
        "cmd ",
    )
    if lower.startswith(cmd_prefixes) and "|" not in cmd_strip and "$(" not in cmd_strip:
        return run_hidden_cmd(cmd_strip, timeout=timeout)
    return run_hidden_powershell(cmd_strip, timeout=timeout)


# ---------------------------------------------------------------------------
# Active Window Inspection & Screenshot Capture
# ---------------------------------------------------------------------------

@dataclass
class ActiveWindowInfo:
    """Metadata about the foreground Windows window."""

    title: str
    process_name: str
    pid: int
    bbox: tuple[int, int, int, int] | None  # (left, top, right, bottom)
    dialog_text: str = ""


def get_active_window_info() -> ActiveWindowInfo:
    """Inspect the currently focused window (title, process name, bbox, visible dialog text)."""
    if sys.platform != "win32":
        return ActiveWindowInfo(title="Unknown", process_name="unknown", pid=0, bbox=None)

    try:
        import psutil
        import win32gui  # type: ignore[import-not-found]
        import win32process  # type: ignore[import-not-found]

        hwnd = win32gui.GetForegroundWindow()
        if not hwnd:
            return ActiveWindowInfo(title="", process_name="", pid=0, bbox=None)

        title = win32gui.GetWindowText(hwnd) or ""
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        proc_name = ""
        try:
            proc_name = psutil.Process(pid).name()
        except Exception:
            proc_name = f"PID:{pid}"

        rect = win32gui.GetWindowRect(hwnd)
        bbox: tuple[int, int, int, int] | None = None
        if rect and rect[2] > rect[0] + 20 and rect[3] > rect[1] + 20:
            bbox = (max(0, rect[0]), max(0, rect[1]), rect[2], rect[3])

        # Extract child static / message texts inside dialog boxes (great for error popups!)
        texts: list[str] = []

        def _collect_child(child_hwnd: int, _extra: Any) -> bool:
            try:
                t = win32gui.GetWindowText(child_hwnd).strip()
                if t and len(t) > 2 and t not in texts:
                    texts.append(t)
            except Exception:
                pass
            return True

        try:
            win32gui.EnumChildWindows(hwnd, _collect_child, None)
        except Exception:
            pass

        return ActiveWindowInfo(
            title=title,
            process_name=proc_name,
            pid=pid,
            bbox=bbox,
            dialog_text=" | ".join(texts[:15]),
        )
    except Exception as exc:
        logger.debug("Không thể đọc thông tin cửa sổ đang mở: %s", exc)
        return ActiveWindowInfo(title="", process_name="", pid=0, bbox=None)


def enumerate_visible_windows_text() -> list[dict[str, Any]]:
    """Scan all visible top-level windows and their dialog labels (used to catch error popups)."""
    if sys.platform != "win32":
        return []
    results: list[dict[str, Any]] = []
    try:
        import win32gui  # type: ignore[import-not-found]

        def _enum_top(hwnd: int, _extra: Any) -> bool:
            if not win32gui.IsWindowVisible(hwnd):
                return True
            title = (win32gui.GetWindowText(hwnd) or "").strip()
            if not title:
                return True
            children: list[str] = []

            def _enum_child(c_hwnd: int, _c_extra: Any) -> bool:
                try:
                    t = (win32gui.GetWindowText(c_hwnd) or "").strip()
                    if t and len(t) > 2 and t not in children:
                        children.append(t)
                except Exception:
                    pass
                return True

            try:
                win32gui.EnumChildWindows(hwnd, _enum_child, None)
            except Exception:
                pass

            results.append({
                "hwnd": hwnd,
                "title": title,
                "text": " ".join(children[:12]),
            })
            return True

        win32gui.EnumWindows(_enum_top, None)
    except Exception as exc:
        logger.debug("Lỗi duyệt cửa sổ hệ thống: %s", exc)
    return results


def capture_active_window_or_screen(prefer_active_window: bool = True):
    """Capture the active error window (with slight margin) or fall back to full screen.

    Returns ``(PIL.Image, ActiveWindowInfo)``.
    """
    from PIL import ImageGrab

    win_info = get_active_window_info()

    # Ignore capturing WinAutoFix AI's own window if it happens to be foreground
    is_own_window = "winautofix" in win_info.title.lower()

    if prefer_active_window and win_info.bbox and not is_own_window:
        left, top, right, bottom = win_info.bbox
        width = right - left
        height = bottom - top
        # Only crop if it's a meaningful window (not a tiny 10px tray/tooltip artifact)
        if width >= 120 and height >= 80:
            try:
                img = ImageGrab.grab(bbox=(left, top, right, bottom), all_screens=True)
                logger.info("Đã chụp ảnh cửa sổ đang mở: '%s' (%dx%d).", win_info.title, width, height)
                return img, win_info
            except Exception as exc:
                logger.warning("Không chụp được vùng cửa sổ (%s), chuyển sang toàn màn hình.", exc)

    img = ImageGrab.grab(all_screens=True)
    logger.info("Đã chụp ảnh toàn màn hình (%dx%d).", img.width, img.height)
    return img, win_info
