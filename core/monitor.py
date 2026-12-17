"""Ultra-lightweight background system health monitor for WinAutoFix AI."""

from __future__ import annotations

import sys
import threading
import time
from typing import Callable

import psutil

from core.config_manager import ConfigManager
from core.logger import get_logger
from core.printer_fix import HardwareErrorMatch, PrinterDoctor
from core.system_fix import SystemRepair

logger = get_logger("Monitor")


class BackgroundMonitor:
    """Periodically watches Print Spooler, hardware printer popups, CPU/RAM spikes, and critical events.

    Designed for minimal footprint (<1% CPU wakeups, zero persistent heavy objects)
    with per-alert cooldowns so the user is never spammed.
    """

    ALERT_COOLDOWN_SECONDS = 600  # 10 minutes per alert key

    def __init__(
        self,
        config: ConfigManager,
        on_notify: Callable[[str, str], None] | None = None,
        on_status_change: Callable[[str], None] | None = None,
        on_hardware_alert: Callable[[HardwareErrorMatch], None] | None = None,
    ) -> None:
        self.config = config
        self.on_notify = on_notify
        self.on_status_change = on_status_change
        self.on_hardware_alert = on_hardware_alert

        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_alert_ts: dict[str, float] = {}
        self._cycle_count = 0

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            name="WinAutoFix-Monitor",
            daemon=True,
        )
        self._thread.start()
        logger.info("Đã khởi chạy tiến trình giám sát ngầm nhẹ.")

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2.0)
        logger.info("Đã dừng tiến trình giám sát ngầm.")

    def _can_alert(self, key: str) -> bool:
        now = time.monotonic()
        last = self._last_alert_ts.get(key, 0.0)
        if now - last >= self.ALERT_COOLDOWN_SECONDS:
            self._last_alert_ts[key] = now
            return True
        return False

    def _notify(self, title: str, message: str) -> None:
        if self.on_notify and self.config.get("notify_on_auto_fix", True):
            try:
                self.on_notify(title, message)
            except Exception:
                pass

    def _set_status(self, state: str) -> None:
        if self.on_status_change:
            try:
                self.on_status_change(state)
            except Exception:
                pass

    def _run_loop(self) -> None:
        # Small initial delay so app startup stays instant & quiet
        if self._stop_event.wait(10.0):
            return

        doctor = PrinterDoctor()
        sys_repair = SystemRepair()

        while not self._stop_event.is_set():
            interval = max(20, int(self.config.get("monitor_interval_seconds", 60)))

            if self.config.get("background_monitoring", True):
                self._cycle_count += 1
                try:
                    self._check_once(doctor, sys_repair)
                except Exception as exc:
                    logger.debug("Lỗi trong chu kỳ giám sát ngầm: %s", exc)

            # Sleep in 1-second slices so shutdown is instant
            for _ in range(interval):
                if self._stop_event.wait(1.0):
                    return

    def _check_once(self, doctor: PrinterDoctor, sys_repair: SystemRepair) -> None:
        has_issue = False

        # 1. Lightweight CPU & RAM check
        cpu_limit = float(self.config.get("cpu_alert_threshold", 90))
        ram_limit = float(self.config.get("ram_alert_threshold", 90))
        cpu_pct = psutil.cpu_percent(interval=0.5)
        ram_pct = psutil.virtual_memory().percent

        if cpu_pct >= cpu_limit or ram_pct >= ram_limit:
            has_issue = True
            if self._can_alert("high_resource"):
                logger.warning("Giám sát ngầm phát hiện tải cao: CPU=%.1f%%, RAM=%.1f%%", cpu_pct, ram_pct)
                self._notify(
                    "WinAutoFix AI — Cảnh báo tải cao",
                    f"CPU {cpu_pct:.0f}% | RAM {ram_pct:.0f}%. Hãy mở Dashboard hoặc bấm Quét & Sửa nhanh.",
                )

        if sys.platform == "win32":
            # 2. Check Print Spooler unexpected stop
            spooler = doctor.get_spooler_status()
            if spooler.lower() == "stopped":
                has_issue = True
                if self._can_alert("spooler_stopped"):
                    logger.warning("Giám sát ngầm phát hiện Print Spooler bị dừng -> tự khởi động lại.")
                    ok, _, _ = doctor.clear_stuck_spool_queue()
                    if ok:
                        self._notify(
                            "WinAutoFix AI — Đã tự sửa Print Spooler",
                            "Dịch vụ máy in Print Spooler vừa bị dừng và đã được tự động khôi phục.",
                        )

            # 3. Watch for hardware printer popup alerts (e.g. Canon LBP2900 E100 0000)
            hw_errors = doctor.scan_hardware_errors(printers=[])
            if hw_errors:
                has_issue = True
                hw = hw_errors[0]
                if self._can_alert(f"hw_{hw.code}"):
                    logger.warning("Giám sát ngầm phát hiện lỗi phần cứng máy in: %s", hw.title)
                    doctor.clear_stuck_spool_queue()
                    if self.on_hardware_alert:
                        self.on_hardware_alert(hw)
                    else:
                        self._notify("Lỗi phần cứng máy in!", f"{hw.title} — đã hủy lệnh in kẹt.")

            # 4. Every 3rd cycle (~3 min), peek at Critical Event Viewer logs
            if self._cycle_count % 3 == 0:
                events = sys_repair.get_recent_event_errors(minutes=5, max_events=5)
                criticals = [e for e in events if "critical" in e.level.lower()]
                if criticals and self._can_alert("critical_event"):
                    has_issue = True
                    ev = criticals[0]
                    logger.warning("Phát hiện sự kiện Critical trong Event Viewer: %s (ID %s)", ev.provider, ev.event_id)
                    self._notify(
                        "WinAutoFix AI — Phát hiện lỗi nghiêm trọng",
                        f"Event Viewer ghi nhận lỗi Critical từ {ev.provider} (ID {ev.event_id}).",
                    )

        self._set_status("error" if has_issue else "ok")
