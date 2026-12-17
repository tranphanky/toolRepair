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
        """Run comprehensive 1-Click scan & auto-remediation for Spooler, Network, Event Log, Temp, and Processes."""
        logger.info("========== Bắt đầu Quét & Sửa lỗi nhanh (1-Click Auto-Fix) ==========")
        actions: list[str] = []
        warnings: list[str] = []

        # 1. Print Spooler & Printers
        if progress_cb:
            progress_cb(10, "1/5 — Đang kiểm tra Print Spooler và máy in...")
        doctor = PrinterDoctor()
        printer_diag = doctor.diagnose()
        if printer_diag.issues_found:
            if progress_cb:
                progress_cb(22, "Phát hiện lỗi máy in — đang tự động xử lý Printer Doctor...")
            printer_diag = doctor.auto_fix_printers()
            actions.extend(printer_diag.actions_taken)
            if printer_diag.hardware_errors:
                warnings.append(printer_diag.summary)
        else:
            actions.append("Print Spooler & Máy in: Hoạt động bình thường.")

        # 2. Network & DNS
        if progress_cb:
            progress_cb(40, "2/5 — Đang kiểm tra kết nối Mạng & DNS...")
        online, net_msg = self.check_network_online()
        if not online:
            if progress_cb:
                progress_cb(50, "Phát hiện sự cố mạng — đang tự động Reset DNS & Winsock...")
            net_res = self.reset_network_and_dns()
            actions.append(net_res.summary)
            if not net_res.success:
                warnings.append("Cảnh báo mạng: Vẫn chưa khôi phục được Internet, hãy kiểm tra cáp/Wi-Fi.")
        else:
            # Always perform fast safe DNS cache refresh
            run_hidden_cmd("ipconfig /flushdns", timeout=15)
            actions.append(f"Mạng & DNS: {net_msg} (đã làm mới bộ nhớ đệm DNS).")

        # 3. Event Viewer (last 15 minutes Error & Critical)
        if progress_cb:
            progress_cb(65, "3/5 — Đang phân tích Event Viewer (15 phút gần nhất)...")
        event_errors = self.get_recent_event_errors(minutes=15, max_events=15)
        event_summary = self.summarize_event_errors(event_errors)
        if event_errors:
            warnings.append(event_summary)
        else:
            actions.append(event_summary)

        # 4. Temp cleanup
        if progress_cb:
            progress_cb(78, "4/5 — Đang dọn dẹp các tệp tin tạm thừa...")
        temp_res = self.clean_temp_files()
        actions.append(temp_res.summary)

        # 5. CPU / RAM & Hung processes
        if progress_cb:
            progress_cb(90, "5/5 — Đang kiểm tra tiến trình treo và tài nguyên CPU/RAM...")
        res_alert = self.check_high_resource_processes()
        if res_alert.is_abnormal:
            if res_alert.cpu_percent >= 90 or res_alert.ram_percent >= 90:
                top_names = ", ".join(
                    f"{p['name']} (CPU {p['cpu_percent']}%, RAM {p['ram_percent']}%)"
                    for p in res_alert.heavy_processes[:3]
                )
                warnings.append(
                    f"Tài nguyên cao bất thường: CPU {res_alert.cpu_percent}%, RAM {res_alert.ram_percent}%. "
                    f"Tiến trình nặng nhất: {top_names or 'Không xác định'}."
                )
            if res_alert.hung_processes:
                hung_names = ", ".join(p["name"] for p in res_alert.hung_processes)
                warnings.append(f"Phát hiện ứng dụng bị treo (Not Responding): {hung_names}.")
                if any(p["name"].lower() == "explorer" for p in res_alert.hung_processes):
                    exp_res = self.restart_explorer()
                    actions.append(exp_res.summary)
        else:
            actions.append(
                f"Tài nguyên hệ thống ổn định (CPU {res_alert.cpu_percent}%, "
                f"RAM {res_alert.ram_percent}% — {res_alert.ram_used_gb}/{res_alert.ram_total_gb} GB)."
            )

        if progress_cb:
            progress_cb(100, "Hoàn tất Quét & Sửa lỗi nhanh!")

        overall_ok = len(warnings) == 0
        summary = (
            "Hệ thống đã được kiểm tra và tối ưu sạch sẽ — không còn lỗi tồn đọng!"
            if overall_ok
            else f"Đã tự động xử lý các hạng mục an toàn. Có {len(warnings)} cảnh báo cần bạn lưu ý."
        )
        logger.info("========== Kết thúc Quick Auto-Fix: %s ==========", summary)

        return QuickFixReport(
            success=overall_ok,
            summary=summary,
            printer_report=printer_diag,
            event_errors=event_errors,
            resource_alert=res_alert,
            actions_taken=actions,
            warnings=warnings,
        )
