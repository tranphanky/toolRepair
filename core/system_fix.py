"""Module Windows & File Repair: Event Viewer monitor, SFC/DISM, Network reset, Temp cleanup, and Process watchdog."""

from __future__ import annotations

import json
import os
import shutil
import socket
import sys
import tempfile
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import psutil

from core.logger import get_logger
from core.printer_fix import PrinterDiagnosticReport, PrinterDoctor
from core.system_utils import CommandResult, run_hidden_cmd, run_hidden_powershell

logger = get_logger("SystemRepair")

ProgressCallback = Callable[[int, str], None]


@dataclass
class EventLogEntry:
    time_created: str
    log_name: str
    level: str
    provider: str
    event_id: int
    message: str


@dataclass
class ResourceAlert:
    cpu_percent: float
    ram_percent: float
    ram_used_gb: float
    ram_total_gb: float
    heavy_processes: list[dict[str, Any]] = field(default_factory=list)
    hung_processes: list[dict[str, Any]] = field(default_factory=list)
    is_abnormal: bool = False


@dataclass
class RepairTaskResult:
    task_name: str
    success: bool
    summary: str
    details: list[str] = field(default_factory=list)


@dataclass
class QuickFixReport:
    success: bool
    summary: str
    printer_report: PrinterDiagnosticReport | None = None
    event_errors: list[EventLogEntry] = field(default_factory=list)
    resource_alert: ResourceAlert | None = None
    actions_taken: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


class SystemRepair:
    """Windows diagnostics and automated system/network/file repair engine."""

    # ------------------------------------------------------------------
    # 1. Event Viewer Monitor (Error & Critical in last N minutes)
    # ------------------------------------------------------------------

    def get_recent_event_errors(self, minutes: int = 15, max_events: int = 20) -> list[EventLogEntry]:
        """Read Error (Level 2) and Critical (Level 1) events from System & Application logs."""
        if sys.platform != "win32":
            return []

        ps_script = (
            f"$start = (Get-Date).AddMinutes(-{int(minutes)}); "
            "$events = Get-WinEvent -FilterHashtable @{ "
            "  LogName = @('System', 'Application'); "
            "  Level = @(1, 2); "
            "  StartTime = $start "
            f"}} -MaxEvents {int(max_events)} -ErrorAction SilentlyContinue | "
            "Select-Object @{N='Time';E={$_.TimeCreated.ToString('dd/MM/yyyy HH:mm:ss')}}, "
            "LogName, LevelDisplayName, ProviderName, Id, "
            "@{N='Message';E={ if ($_.Message) { ($_.Message -replace '\\r?\\n', ' ').Substring(0, [Math]::Min(240, $_.Message.Length)) } else { '' } }}; "
            "if ($events) { @($events) | ConvertTo-Json -Compress } else { '[]' }"
        )
        res = run_hidden_powershell(ps_script, timeout=30)
        if not res.success or not res.stdout:
            return []

        try:
            raw = json.loads(res.stdout)
        except json.JSONDecodeError:
            return []

        items = raw if isinstance(raw, list) else [raw]
        entries: list[EventLogEntry] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            entries.append(
                EventLogEntry(
                    time_created=str(item.get("Time", "")),
                    log_name=str(item.get("LogName", "")),
                    level=str(item.get("LevelDisplayName", "Error")),
                    provider=str(item.get("ProviderName", "")),
                    event_id=int(item.get("Id") or 0),
                    message=str(item.get("Message", "")).strip(),
                )
            )
        return entries

    def summarize_event_errors(self, entries: list[EventLogEntry]) -> str:
        """Create a concise Vietnamese root-cause summary from recent Event Viewer logs."""
        if not entries:
            return "Không phát hiện lỗi Error/Critical nào trong Event Viewer 15 phút gần nhất."
        top_providers = Counter(e.provider for e in entries if e.provider).most_common(3)
        prov_str = ", ".join(f"{name} ({cnt} lần)" for name, cnt in top_providers)
        return f"Phát hiện {len(entries)} lỗi trong 15 phút qua. Nguồn lỗi chính: {prov_str}."

    # ------------------------------------------------------------------
    # 2. System File & Image Repair (SFC & DISM)
    # ------------------------------------------------------------------

    def repair_system_files_sfc(self, progress_cb: ProgressCallback | None = None) -> RepairTaskResult:
        """Run ``sfc /scannow`` silently to repair corrupted Windows system files."""
        logger.info("Bắt đầu chạy SFC /scannow kiểm tra file hệ thống...")
        if progress_cb:
            progress_cb(15, "Đang chạy sfc /scannow (có thể mất vài phút)...")

        res = run_hidden_cmd("sfc /scannow", timeout=900)
        out = res.combined_output

        if progress_cb:
            progress_cb(100, "Hoàn tất sfc /scannow.")

        lower = out.lower()
        if "did not find any integrity violations" in lower:
            summary = "SFC hoàn tất: Không phát hiện tệp hệ thống nào bị hỏng."
            ok = True
        elif "found corrupt files and successfully repaired them" in lower:
            summary = "SFC hoàn tất: Đã phát hiện và SỬA THÀNH CÔNG các tệp hệ thống bị hỏng!"
            ok = True
        elif "unable to fix some of them" in lower:
            summary = "SFC phát hiện tệp hỏng chưa tự sửa hết — nên chạy thêm DISM RestoreHealth."
            ok = False
        elif "must be an administrator" in lower:
            summary = "SFC yêu cầu quyền Administrator để chạy."
            ok = False
        else:
            ok = res.success
            summary = "Đã hoàn tất chạy sfc /scannow." if ok else f"SFC kết thúc với cảnh báo (mã {res.returncode})."

        logger.info("Kết quả SFC: %s", summary)
        details = [line for line in out.splitlines() if line.strip()][-12:]
        return RepairTaskResult("SFC /scannow", ok, summary, details)

    def repair_system_image_dism(self, progress_cb: ProgressCallback | None = None) -> RepairTaskResult:
        """Run ``DISM /Online /Cleanup-Image /RestoreHealth`` silently."""
        logger.info("Bắt đầu chạy DISM /Online /Cleanup-Image /RestoreHealth...")
        if progress_cb:
            progress_cb(15, "Đang chạy DISM RestoreHealth (có thể mất 3–10 phút)...")

        res = run_hidden_cmd("DISM /Online /Cleanup-Image /RestoreHealth", timeout=1200)
        out = res.combined_output

        if progress_cb:
            progress_cb(100, "Hoàn tất DISM RestoreHealth.")

        lower = out.lower()
        if "restore operation completed successfully" in lower or res.success:
            summary = "DISM hoàn tất: Ảnh hệ thống Windows đã được khôi phục thành công!"
            ok = True
        elif "elevated permissions" in lower or "740" in lower:
            summary = "DISM yêu cầu quyền Administrator để thực thi."
            ok = False
        else:
            summary = f"DISM kết thúc với cảnh báo (mã {res.returncode})."
            ok = False

        logger.info("Kết quả DISM: %s", summary)
        details = [line for line in out.splitlines() if line.strip()][-12:]
        return RepairTaskResult("DISM RestoreHealth", ok, summary, details)

    # ------------------------------------------------------------------
    # 3. Network & DNS Reset
    # ------------------------------------------------------------------

    @staticmethod
    def check_network_online() -> tuple[bool, str]:
        """Quick lightweight network & DNS check (no external process spawned)."""
        try:
            socket.setdefaulttimeout(2.5)
            ip = socket.gethostbyname("www.google.com")
            with socket.create_connection((ip, 443), timeout=2.5):
                return True, f"Kết nối Internet & DNS ổn định ({ip})."
        except OSError:
            try:
                with socket.create_connection(("1.1.1.1", 53), timeout=2.0):
                    return False, "Có kết nối IP nhưng lỗi phân giải tên miền DNS."
            except OSError:
                return False, "Không có kết nối Internet hoặc Card mạng đang bị lỗi."

    def reset_network_and_dns(self, progress_cb: ProgressCallback | None = None) -> RepairTaskResult:
        """Flush DNS, reset Winsock, reset TCP/IP stack, and re-verify connectivity."""
        logger.info("=== Bắt đầu Reset Mạng & DNS ===")
        steps = [
            (25, "Đang xóa bộ nhớ đệm DNS (ipconfig /flushdns)...", "ipconfig /flushdns"),
            (55, "Đang đặt lại Winsock (netsh winsock reset)...", "netsh winsock reset"),
            (80, "Đang đặt lại ngăn xếp TCP/IP (netsh int ip reset)...", "netsh int ip reset"),
        ]
        details: list[str] = []
        all_ok = True

        for pct, msg, cmd in steps:
            if progress_cb:
                progress_cb(pct, msg)
            res = run_hidden_cmd(cmd, timeout=45)
            status_txt = "Thành công" if res.success else f"Cảnh báo (mã {res.returncode})"
            details.append(f"• {cmd}: {status_txt}")
            if res.combined_output:
                first_line = res.combined_output.splitlines()[0][:140]
                details.append(f"  ↳ {first_line}")
            if not res.success:
                all_ok = False
            logger.info("Chạy '%s' -> %s", cmd, status_txt)

        if progress_cb:
            progress_cb(95, "Đang kiểm tra lại kết nối Internet...")
        online, net_msg = self.check_network_online()
        details.append(f"• Kiểm tra mạng sau khi sửa: {net_msg}")

        if progress_cb:
            progress_cb(100, "Hoàn tất Reset Mạng & DNS.")

        summary = (
            f"Đã làm mới DNS, Winsock và TCP/IP thành công! ({net_msg})"
            if all_ok
            else "Đã thực hiện Reset mạng nhưng một số lệnh cần quyền Administrator (một vài thay đổi có hiệu lực sau khi khởi động lại máy)."
        )
        return RepairTaskResult("Reset Mạng & DNS", all_ok, summary, details)

    # ------------------------------------------------------------------
    # 4. Temp File Cleanup & Explorer Restart
    # ------------------------------------------------------------------

    def clean_temp_files(self, progress_cb: ProgressCallback | None = None) -> RepairTaskResult:
        """Safely clean %TEMP%, C:\\Windows\\Temp, and C:\\Windows\\Prefetch."""
        logger.info("=== Bắt đầu dọn dẹp tệp tin tạm (Temp / Prefetch) ===")
        target_dirs: list[tuple[str, Path]] = []

        user_temp = Path(os.environ.get("TEMP") or tempfile.gettempdir())
        target_dirs.append(("%TEMP%", user_temp))

        if sys.platform == "win32":
            target_dirs.append((r"C:\Windows\Temp", Path(r"C:\Windows\Temp")))
            target_dirs.append((r"C:\Windows\Prefetch", Path(r"C:\Windows\Prefetch")))

        total_deleted = 0
        total_skipped = 0
        bytes_freed = 0
        details: list[str] = []

        for idx, (label, folder) in enumerate(target_dirs):
            pct = int(((idx + 0.5) / max(1, len(target_dirs))) * 90)
            if progress_cb:
                progress_cb(pct, f"Đang dọn thư mục {label}...")

            if not folder.exists():
                details.append(f"• {label}: Không tồn tại (bỏ qua).")
                continue

            dir_deleted = 0
            dir_bytes = 0
            try:
                for entry in list(folder.iterdir()):
                    try:
                        if entry.is_file() or entry.is_symlink():
                            size = entry.stat().st_size if entry.exists() else 0
                            entry.unlink(missing_ok=True)
                            dir_deleted += 1
                            dir_bytes += size
                        elif entry.is_dir():
                            size = sum(
                                f.stat().st_size for f in entry.rglob("*") if f.is_file()
                            )
                            shutil.rmtree(entry, ignore_errors=False)
                            dir_deleted += 1
                            dir_bytes += size
                    except OSError:
                        total_skipped += 1
            except OSError:
                details.append(f"• {label}: Thiếu quyền truy cập.")
                continue

            total_deleted += dir_deleted
            bytes_freed += dir_bytes
            details.append(
                f"• {label}: Đã xóa {dir_deleted} mục ({dir_bytes / (1024 * 1024):.2f} MB)."
            )

        if progress_cb:
            progress_cb(100, "Hoàn tất dọn tệp tin tạm.")

        mb_freed = bytes_freed / (1024 * 1024)
        summary = (
            f"Đã dọn sạch {total_deleted} tệp/thư mục tạm, giải phóng {mb_freed:.2f} MB "
            f"(bỏ qua {total_skipped} tệp đang được hệ thống sử dụng)."
        )
        logger.info("Kết quả dọn Temp: %s", summary)
        return RepairTaskResult("Dọn file tạm", True, summary, details)

    def restart_explorer(self, progress_cb: ProgressCallback | None = None) -> RepairTaskResult:
        """Restart explorer.exe cleanly to recover frozen Taskbar / Start Menu."""
        if sys.platform != "win32":
            return RepairTaskResult("Khởi động lại Explorer", False, "Chỉ hỗ trợ trên Windows.")

        logger.info("Đang khởi động lại Windows Explorer (explorer.exe)...")
        if progress_cb:
            progress_cb(30, "Đang dừng explorer.exe...")
        run_hidden_cmd("taskkill /f /im explorer.exe", timeout=15)
        time.sleep(0.8)

        if progress_cb:
            progress_cb(70, "Đang khởi động lại thanh Taskbar & Explorer...")
        start_res = run_hidden_powershell("Start-Process explorer.exe", timeout=15)
        time.sleep(0.8)

        if progress_cb:
            progress_cb(100, "Đã khởi động lại Windows Explorer.")

        ok = start_res.success
        summary = (
            "Đã khởi động lại Windows Explorer & thanh Taskbar thành công!"
            if ok
            else f"Không thể khởi động lại Explorer: {start_res.stderr}"
        )
        logger.info("Kết quả restart Explorer: %s", summary)
        return RepairTaskResult("Khởi động lại Explorer", ok, summary)

    # ------------------------------------------------------------------
    # 5. Abnormal CPU / RAM & Hung Process Detector
    # ------------------------------------------------------------------

    def check_high_resource_processes(
        self,
        cpu_threshold: float = 90.0,
        ram_threshold: float = 90.0,
    ) -> ResourceAlert:
        """Measure CPU/RAM usage and pinpoint processes exceeding normal thresholds or hung."""
        # Prime per-process CPU counters with a short interval
        cpu_total = psutil.cpu_percent(interval=0.4)
        vm = psutil.virtual_memory()
        ram_total = vm.percent
        ram_used_gb = vm.used / (1024 ** 3)
        ram_total_gb = vm.total / (1024 ** 3)

        heavy: list[dict[str, Any]] = []
        cpu_count = max(1, psutil.cpu_count(logical=True) or 1)

        procs: list[psutil.Process] = []
        for proc in psutil.process_iter(["pid", "name", "memory_percent"]):
            try:
                proc.cpu_percent(interval=None)
                procs.append(proc)
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue

        time.sleep(0.35)

        for proc in procs:
            try:
                name = proc.info.get("name") or ""
                if name.lower() in ("system idle process", "idle", "system"):
                    continue
                p_cpu = proc.cpu_percent(interval=None) / cpu_count
                p_ram = proc.memory_percent()
                if p_cpu >= 25.0 or p_ram >= 15.0:
                    heavy.append({
                        "pid": proc.pid,
                        "name": name,
                        "cpu_percent": round(p_cpu, 1),
                        "ram_percent": round(p_ram, 1),
                    })
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue

        heavy.sort(key=lambda x: (x["cpu_percent"], x["ram_percent"]), reverse=True)

        # Detect non-responding GUI processes on Windows
        hung: list[dict[str, Any]] = []
        if sys.platform == "win32":
            ps_hung = (
                "Get-Process | Where-Object { $_.MainWindowHandle -ne 0 -and -not $_.Responding } | "
                "Select-Object Id, ProcessName, MainWindowTitle | ConvertTo-Json -Compress"
            )
            res = run_hidden_powershell(ps_hung, timeout=15)
            if res.success and res.stdout:
                try:
                    parsed = json.loads(res.stdout)
                    items = parsed if isinstance(parsed, list) else [parsed]
                    for item in items:
                        if isinstance(item, dict) and item.get("ProcessName"):
                            hung.append({
                                "pid": int(item.get("Id") or 0),
                                "name": str(item.get("ProcessName")),
                                "title": str(item.get("MainWindowTitle") or ""),
                            })
                except json.JSONDecodeError:
                    pass

        abnormal = cpu_total >= cpu_threshold or ram_total >= ram_threshold or len(hung) > 0
        return ResourceAlert(
            cpu_percent=round(cpu_total, 1),
            ram_percent=round(ram_total, 1),
            ram_used_gb=round(ram_used_gb, 2),
            ram_total_gb=round(ram_total_gb, 2),
            heavy_processes=heavy[:6],
            hung_processes=hung,
            is_abnormal=abnormal,
        )

    # ------------------------------------------------------------------
    # 6. 1-Click Quick Scan & Auto-Fix Pipeline
    # ------------------------------------------------------------------

    def run_quick_autofix(self, progress_cb: ProgressCallback | None = None) -> QuickFixReport:
        """Run ultra-fast parallel deep scan (~2-4s) and surgically auto-fix all detected issues."""
        from core.deep_diagnostics import DeepDiagnostics

        logger.info("========== Bắt đầu Quét sâu & Sửa lỗi nhanh (1-Click Enterprise Auto-Fix) ==========")
        diag = DeepDiagnostics()

        def _scan_cb(pct: int, msg: str) -> None:
            if progress_cb:
                progress_cb(int(pct * 0.55), msg)

        deep_report = diag.run_fast_scan(progress_cb=_scan_cb)

        def _fix_cb(pct: int, msg: str) -> None:
            if progress_cb:
                progress_cb(55 + int(pct * 0.45), msg)

        actions: list[str] = [
            f"Đã hoàn tất quét sâu 10 phân hệ trong {deep_report.scan_duration_sec:.1f}s "
            f"(Điểm sức khỏe: {deep_report.health_score}/100 — {deep_report.health_grade})."
        ]
        fix_actions = diag.auto_fix_findings(deep_report, progress_cb=_fix_cb)
        actions.extend(fix_actions)

        warnings: list[str] = []
        for f in deep_report.findings:
            if not f.auto_fixable or f.severity == "critical":
                line = f"[{f.severity.upper()}] {f.title} — {f.detail}"
                if f.manual_guidance:
                    line += f" | Gợi ý: {f.manual_guidance}"
                warnings.append(line)

        printer_diag = None
        if deep_report.hardware_printer_alerts:
            printer_diag = PrinterDiagnosticReport(
                spooler_status=deep_report.spooler_status,
                hardware_errors=deep_report.hardware_printer_alerts,
                success=False,
                summary=deep_report.hardware_printer_alerts[0].title,
            )

        if progress_cb:
            progress_cb(100, "Hoàn tất Quét sâu & Sửa lỗi nhanh!")

        overall_ok = len(warnings) == 0
        summary = (
            f"Hệ thống ổn định (Điểm {deep_report.health_score}/100, quét trong {deep_report.scan_duration_sec:.1f}s) "
            "— đã tự động xử lý xong các hạng mục cần thiết!"
            if overall_ok
            else (
                f"Đã quét sâu ({deep_report.scan_duration_sec:.1f}s, Điểm {deep_report.health_score}/100) "
                f"và tự sửa các lỗi an toàn. Còn {len(warnings)} cảnh báo cần bạn xem chi tiết."
            )
        )
        logger.info("========== Kết thúc Quick Auto-Fix: %s ==========", summary)

        return QuickFixReport(
            success=overall_ok,
            summary=summary,
            printer_report=printer_diag,
            actions_taken=actions,
            warnings=warnings,
        )
