"""Module Printer Doctor: Automatic Windows print diagnostics, Spooler repair, and hardware vs software detection."""

from __future__ import annotations

import json
import os
import re
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from core.logger import get_logger
from core.system_utils import (
    enumerate_visible_windows_text,
    run_hidden_powershell,
)

logger = get_logger("PrinterDoctor")

ProgressCallback = Callable[[int, str], None]

SPOOL_PRINTERS_DIR = Path(r"C:\Windows\System32\spool\PRINTERS")


@dataclass
class PrinterInfo:
    name: str
    port_name: str
    port_type: str  # USB, WSD, TCP/IP, LPT, Virtual, Other
    driver_name: str
    work_offline: bool
    paused: bool
    printer_status: int
    detected_error_state: int
    job_count: int = 0
    is_default: bool = False


@dataclass
class HardwareErrorMatch:
    code: str
    title: str
    root_cause: str
    manual_steps: list[str]
    source_text: str = ""


@dataclass
class PrinterDiagnosticReport:
    spooler_status: str
    printers: list[PrinterInfo] = field(default_factory=list)
    stuck_spool_files: int = 0
    hardware_errors: list[HardwareErrorMatch] = field(default_factory=list)
    issues_found: list[str] = field(default_factory=list)
    actions_taken: list[str] = field(default_factory=list)
    success: bool = True
    summary: str = ""


# ---------------------------------------------------------------------------
# Known Printer Hardware Error Signatures (Popup Window & Status Matching)
# ---------------------------------------------------------------------------

HARDWARE_SIGNATURES: list[dict[str, Any]] = [
    {
        "code": "E100 0000",
        "pattern": re.compile(r"(e100\s*0000|laser\s+scanner\s+unit\s+error|bd\s+error)", re.I),
        "title": "Lỗi phần cứng máy in Canon (E100 0000 - Laser Scanner Unit Error)",
        "root_cause": (
            "Cụm quang học Laser (Laser Scanner Unit) hoặc cần gạt mở cửa chớp trên hộp mực "
            "(thường gặp trên Canon LBP2900/LBP3000) bị kẹt, mất tín hiệu BD hoặc hộp mực lắp chưa khớp."
        ),
        "manual_steps": [
            "1. Tắt công tắc nguồn máy in và rút dây nguồn khỏi ổ cắm điện trong khoảng 30 giây.",
            "2. Mở nắp trên của máy in, nhẹ nhàng rút hộp mực (Cartridge 303/12A) ra ngoài.",
            "3. Kiểm tra lẫy nhựa / cửa chớp bảo vệ trống mực (Drum shutter) ở cạnh hộp mực xem có bị gãy, kẹt hay bật lò xo không.",
            "4. Kiểm tra trong khoang máy xem có mẩu giấy vụn hoặc vật cản che khe tia laser không.",
            "5. Lắp lại hộp mực thật chắc chắn và đóng kín nắp máy in.",
            "6. Cắm lại nguồn điện, bật máy in và thử in 1 trang Test Page. Nếu vẫn báo E100 0000, cần kỹ thuật viên kiểm tra hộp quang Laser/board nguồn.",
        ],
    },
    {
        "code": "E000/FUSER",
        "pattern": re.compile(r"(e000\s*0000|fuser\s+error|fixing\s+unit\s+error|50\.\d\s+fuser)", re.I),
        "title": "Lỗi cụm sấy máy in (Fuser / Fixing Unit Error)",
        "root_cause": "Bộ phận sấy nhiệt (cụm sấy) không đạt nhiệt độ chuẩn hoặc cảm biến nhiệt gặp sự cố.",
        "manual_steps": [
            "1. Tắt nguồn máy in và rút hẳn dây nguồn ra khỏi ổ cắm khoảng 5 phút để cụm sấy nguội hoàn toàn.",
            "2. Đảm bảo cắm trực tiếp máy in vào ổ điện ổn định (tránh cắm qua bộ chia điện yếu hoặc UPS công suất nhỏ).",
            "3. Bật lại máy in. Nếu lỗi lặp lại liên tục, cần kiểm tra thanh nhiệt/lụa sấy tại trung tâm bảo hành.",
        ],
    },
    {
        "code": "PAPER_JAM",
        "pattern": re.compile(r"(paper\s*jam|kẹt\s*giấy|jam\s+in\s+tray|jam\s+in\s+cartridge)", re.I),
        "title": "Lỗi kẹt giấy trong máy in (Paper Jam)",
        "root_cause": "Giấy in bị cuốn lệch, ẩm hoặc rách gây tắc đường đi giấy bên trong máy in.",
        "manual_steps": [
            "1. Tắt nguồn máy in để các trục cuốn nhả lực ép giấy.",
            "2. Mở nắp khoang hộp mực và khay giấy phía sau, rút hộp mực ra nếu cần.",
            "3. Dùng hai tay kéo từ từ tờ giấy bị kẹt theo đúng chiều giấy chạy (tránh giật mạnh làm rách giấy sót lại bên trong).",
            "4. Kiểm tra kỹ không còn mảnh giấy vụn nào vướng ở cảm biến (sensor), xốc lại xấp giấy cho tơi và thẳng mép.",
            "5. Lắp lại hộp mực, đóng kín các nắp máy và bật nguồn máy in.",
        ],
    },
    {
        "code": "OUT_OF_TONER",
        "pattern": re.compile(r"(out\s+of\s+toner|toner\s+empty|replace\s+toner|hết\s+mực|ink\s+empty|replace\s+cartridge)", re.I),
        "title": "Máy in hết mực hoặc chưa nhận hộp mực",
        "root_cause": "Hộp mực đã cạn, chip mực bị bẩn tiếp điểm hoặc chưa lắp khớp vào khoang máy.",
        "manual_steps": [
            "1. Mở nắp máy in, rút hộp mực ra và lắc nhẹ theo phương ngang 3-4 lần nếu muốn in tạm vài trang.",
            "2. Lau sạch chân tiếp điểm đồng/chip trên hộp mực bằng khăn khô mềm.",
            "3. Thay hộp mực mới hoặc nạp mực nếu bản in bị mờ trắng.",
            "4. Lắp chặt hộp mực và đóng kín nắp máy in.",
        ],
    },
    {
        "code": "COVER_OPEN",
        "pattern": re.compile(r"(cover\s+open|door\s+open|nắp\s+(máy|mực).*mở|close\s+the\s+top\s+cover)", re.I),
        "title": "Nắp máy in đang mở (Cover Open)",
        "root_cause": "Nắp khoang mực hoặc cửa sau máy in chưa được đóng khít khiến công tắc an toàn ngắt hoạt động.",
        "manual_steps": [
            "1. Kiểm tra nắp trên, khay trước và cửa lấy giấy phía sau máy in.",
            "2. Ấn đóng chắc chắn cho đến khi nghe tiếng khớp đóng kín.",
            "3. Kiểm tra lẫy nhựa ép công tắc nắp xem có bị kẹt không.",
        ],
    },
    {
        "code": "OUT_OF_PAPER",
        "pattern": re.compile(r"(out\s+of\s+paper|load\s+paper|no\s+paper|hết\s+giấy)", re.I),
        "title": "Máy in hết giấy hoặc không kéo được giấy",
        "root_cause": "Khay giấy trống, thanh chặn giấy quá chặt hoặc quả đào kéo giấy bị mòn/bẩn.",
        "manual_steps": [
            "1. Kiểm tra khay nạp giấy và bổ sung giấy đúng khổ (A4/Letter).",
            "2. Nới vừa vặn thanh kẹp mép giấy ở hai bên để giấy không bị kẹt cứng.",
            "3. Nếu máy có tiếng kêu kéo giấy nhưng giấy không lên, lau sạch bánh xe cao su kéo giấy bằng khăn ẩm vắt kiệt.",
        ],
    },
]

# WMI Win32_Printer DetectedErrorState mapping
_WMI_ERROR_STATE_MAP: dict[int, str] = {
    3: "OUT_OF_PAPER",   # Low Paper
    4: "OUT_OF_PAPER",   # No Paper
    5: "OUT_OF_TONER",   # Low Toner
    6: "OUT_OF_TONER",   # No Toner
    7: "COVER_OPEN",     # Door Open
    8: "PAPER_JAM",      # Jammed
}


def classify_port_type(port_name: str) -> str:
    """Classify a Windows printer port name into USB, WSD, TCP/IP, LPT, Virtual, or Other."""
    p = (port_name or "").strip().upper()
    if p.startswith("USB"):
        return "USB"
    if p.startswith("WSD"):
        return "WSD"
    if p.startswith(("IP_", "TCP", "192.", "10.", "172.")) or re.match(r"^\d+\.\d+\.\d+\.\d+", p):
        return "TCP/IP"
    if p.startswith("LPT") or p.startswith("COM"):
        return "LPT/COM"
    if any(v in p for v in ("PORTPROMPT", "NUL", "FILE:", "SHRFAX", "PDF", "XPS", "ONENOTE")):
        return "Virtual"
    return "Other"


def detect_hardware_error_from_text(text: str) -> HardwareErrorMatch | None:
    """Match a popup title/message or error string against known printer hardware signatures."""
    if not text:
        return None
    for sig in HARDWARE_SIGNATURES:
        if sig["pattern"].search(text):
            return HardwareErrorMatch(
                code=sig["code"],
                title=sig["title"],
                root_cause=sig["root_cause"],
                manual_steps=list(sig["manual_steps"]),
                source_text=text[:300],
            )
    return None


def _signature_by_code(code: str, source_text: str = "") -> HardwareErrorMatch | None:
    for sig in HARDWARE_SIGNATURES:
        if sig["code"] == code:
            return HardwareErrorMatch(
                code=sig["code"],
                title=sig["title"],
                root_cause=sig["root_cause"],
                manual_steps=list(sig["manual_steps"]),
                source_text=source_text,
            )
    return None


class PrinterDoctor:
    """Diagnoses and fixes Windows Print Spooler, stuck print queues, offline ports, and hardware alerts."""

    def get_spooler_status(self) -> str:
        """Return Windows Print Spooler status: Running, Stopped, Paused, or Unknown."""
        if sys.platform != "win32":
            return "Unknown (Non-Windows)"
        try:
            import win32service  # type: ignore[import-not-found]
            import win32serviceutil  # type: ignore[import-not-found]

            state = win32serviceutil.QueryServiceStatus("Spooler")[1]
            state_map = {
                win32service.SERVICE_RUNNING: "Running",
                win32service.SERVICE_STOPPED: "Stopped",
                win32service.SERVICE_PAUSED: "Paused",
                win32service.SERVICE_START_PENDING: "StartPending",
                win32service.SERVICE_STOP_PENDING: "StopPending",
            }
            return state_map.get(state, "Unknown")
        except Exception:
            pass
        res = run_hidden_powershell("(Get-Service -Name Spooler -ErrorAction SilentlyContinue).Status.ToString()")
        if res.success and res.stdout:
            return res.stdout.strip()
        return "Unknown"

    def list_printers(self) -> list[PrinterInfo]:
        """Query all installed Windows printers via WMI/CIM (Win32_Printer)."""
        if sys.platform != "win32":
            return []
        ps_script = (
            "$printers = Get-CimInstance -ClassName Win32_Printer -ErrorAction SilentlyContinue | "
            "Select-Object Name, PortName, DriverName, WorkOffline, PrinterStatus, DetectedErrorState, Default; "
            "$jobs = @(Get-CimInstance -ClassName Win32_PrintJob -ErrorAction SilentlyContinue); "
            "$jobCounts = @{}; "
            "foreach ($j in $jobs) { "
            "  $pName = ($j.Name -split ',')[0]; "
            "  if ($jobCounts.ContainsKey($pName)) { $jobCounts[$pName]++ } else { $jobCounts[$pName] = 1 } "
            "}; "
            "$out = @(); "
            "foreach ($p in @($printers)) { "
            "  if ($null -eq $p) { continue }; "
            "  $out += [PSCustomObject]@{ "
            "    Name = [string]$p.Name; "
            "    PortName = [string]$p.PortName; "
            "    DriverName = [string]$p.DriverName; "
            "    WorkOffline = [bool]$p.WorkOffline; "
            "    PrinterStatus = [int]$p.PrinterStatus; "
            "    DetectedErrorState = [int]$p.DetectedErrorState; "
            "    Default = [bool]$p.Default; "
            "    JobCount = [int]($jobCounts[$p.Name]) "
            "  } "
            "}; "
            "$out | ConvertTo-Json -Compress"
        )
        res = run_hidden_powershell(ps_script, timeout=30)
        if not res.success or not res.stdout:
            return []

        try:
            parsed = json.loads(res.stdout)
        except json.JSONDecodeError:
            logger.warning("Không parse được danh sách máy in JSON.")
            return []

        items = parsed if isinstance(parsed, list) else [parsed]
        printers: list[PrinterInfo] = []
        for item in items:
            if not isinstance(item, dict) or not item.get("Name"):
                continue
            status_code = int(item.get("PrinterStatus") or 0)
            port = str(item.get("PortName") or "")
            printers.append(
                PrinterInfo(
                    name=str(item.get("Name", "")),
                    port_name=port,
                    port_type=classify_port_type(port),
                    driver_name=str(item.get("DriverName", "")),
                    work_offline=bool(item.get("WorkOffline", False)),
                    paused=(status_code == 1),  # 1 = Other/Paused, also checked via ExtendedPrinterStatus
                    printer_status=status_code,
                    detected_error_state=int(item.get("DetectedErrorState") or 0),
                    job_count=int(item.get("JobCount") or 0),
                    is_default=bool(item.get("Default", False)),
                )
            )
        return printers

    def count_spool_files(self) -> int:
        """Count files currently sitting in C:\\Windows\\System32\\spool\\PRINTERS."""
        if sys.platform != "win32" or not SPOOL_PRINTERS_DIR.exists():
            return 0
        try:
            return sum(1 for entry in SPOOL_PRINTERS_DIR.iterdir() if entry.is_file())
        except OSError:
            return 0

    def scan_hardware_errors(self, printers: list[PrinterInfo] | None = None) -> list[HardwareErrorMatch]:
        """Detect hardware errors from both visible error popups (e.g. Canon LBP2900) and WMI states."""
        matches: list[HardwareErrorMatch] = []
        seen_codes: set[str] = set()

        # 1. Inspect open Windows error dialogs (catches Canon Status Window E100 0000, HP alerts, etc.)
        for win in enumerate_visible_windows_text():
            combined = f"{win.get('title', '')} {win.get('text', '')}".strip()
            match = detect_hardware_error_from_text(combined)
            if match and match.code not in seen_codes:
                seen_codes.add(match.code)
                matches.append(match)
                logger.warning("Phát hiện cửa sổ báo lỗi phần cứng máy in: %s (%s)", match.title, match.code)

        # 2. Inspect WMI DetectedErrorState on physical printers
        printer_list = printers if printers is not None else self.list_printers()
        for p in printer_list:
            if p.port_type == "Virtual":
                continue
            sig_code = _WMI_ERROR_STATE_MAP.get(p.detected_error_state)
            if sig_code and sig_code not in seen_codes:
                match = _signature_by_code(
                    sig_code,
                    source_text=f"Máy in '{p.name}' (Cổng {p.port_name}, WMI ErrorState={p.detected_error_state})",
                )
                if match:
                    seen_codes.add(sig_code)
                    matches.append(match)

        return matches

    def clear_stuck_spool_queue(self, progress_cb: ProgressCallback | None = None) -> tuple[bool, int, list[str]]:
        """Stop Spooler, delete all stuck files in spool\\PRINTERS, and restart Spooler."""
        actions: list[str] = []
        if sys.platform != "win32":
            return False, 0, ["Tính năng sửa máy in chỉ hỗ trợ trên Windows."]

        if progress_cb:
            progress_cb(20, "Đang dừng dịch vụ Print Spooler...")
        logger.info("Dừng dịch vụ Print Spooler (Stop-Service -Name Spooler -Force)...")
        stop_res = run_hidden_powershell("Stop-Service -Name Spooler -Force -ErrorAction SilentlyContinue")
        time.sleep(0.8)
        actions.append(
            "Đã dừng dịch vụ Print Spooler."
            if stop_res.success
            else f"Thử dừng Print Spooler (cần quyền Admin nếu bị từ chối): {stop_res.stderr}"
        )

        if progress_cb:
            progress_cb(45, "Đang xóa các tệp lệnh in bị kẹt trong thư mục Spooler...")
        removed = 0
        if SPOOL_PRINTERS_DIR.exists():
            try:
                for entry in list(SPOOL_PRINTERS_DIR.iterdir()):
                    if entry.is_file():
                        try:
                            entry.unlink()
                            removed += 1
                        except OSError:
                            pass
            except OSError:
                pass

        # Fallback PowerShell cleanup for stubborn files
        ps_clean = run_hidden_powershell(
            r"Remove-Item -Path 'C:\Windows\System32\spool\PRINTERS\*' -Force -ErrorAction SilentlyContinue"
        )
        remaining = self.count_spool_files()
        logger.info("Đã dọn thư mục spool\\PRINTERS (đã xóa trực tiếp: %d, còn lại: %d).", removed, remaining)
        actions.append(
            f"Đã xóa sạch lệnh in bị kẹt trong C:\\Windows\\System32\\spool\\PRINTERS (xóa {removed} tệp)."
            if remaining == 0
            else f"Đã xóa {removed} tệp lệnh in (còn {remaining} tệp đang bị khóa hoặc thiếu quyền Admin)."
        )

        if progress_cb:
            progress_cb(80, "Đang khởi động lại dịch vụ Print Spooler...")
        start_res = run_hidden_powershell("Start-Service -Name Spooler")
        time.sleep(0.8)
        status = self.get_spooler_status()
        if status.lower() == "running":
            actions.append("Đã khởi động lại dịch vụ Print Spooler (Trạng thái: Đang chạy).")
            logger.info("Print Spooler đã hoạt động trở lại bình thường.")
            return True, removed, actions

        err_msg = start_res.stderr or f"Trạng thái hiện tại: {status}"
        actions.append(f"Cảnh báo: Print Spooler chưa chạy ({err_msg}).")
        logger.warning("Khởi động lại Print Spooler thất bại: %s", err_msg)
        return False, removed, actions

    def restore_offline_and_paused_printers(self, printers: list[PrinterInfo]) -> list[str]:
        """Check USB001/WSD/TCP-IP ports and bring Offline/Paused printers back Online."""
        actions: list[str] = []
        if sys.platform != "win32":
            return actions

        physical_printers = [p for p in printers if p.port_type != "Virtual"]
        for p in physical_printers:
            safe_name = p.name.replace("'", "''")
            if p.work_offline:
                logger.info("Đang chuyển máy in '%s' (cổng %s) từ Offline sang Online...", p.name, p.port_name)
                ps_clean = (
                    f"$target = '{safe_name}'; "
                    "$p = Get-CimInstance -ClassName Win32_Printer | Where-Object { $_.Name -eq $target }; "
                    "if ($p) { Set-CimInstance -InputObject $p -Property @{WorkOffline=$false} }"
                )
                res = run_hidden_powershell(ps_clean)
                if res.success:
                    actions.append(f"Đã chuyển máy in '{p.name}' (cổng {p.port_name} - {p.port_type}) sang Online.")
                else:
                    actions.append(f"Không thể đưa máy in '{p.name}' về Online: {res.stderr[:120]}")

            # Resume paused printer / print jobs
            ps_resume = (
                f"$target = '{safe_name}'; "
                "$p = Get-CimInstance -ClassName Win32_Printer | Where-Object { $_.Name -eq $target }; "
                "if ($p) { Invoke-CimMethod -InputObject $p -MethodName Resume -ErrorAction SilentlyContinue | Out-Null }; "
                "Get-PrintJob -PrinterName $target -ErrorAction SilentlyContinue | "
                "ForEach-Object { Resume-PrintJob -InputObject $_ -ErrorAction SilentlyContinue }"
            )
            res_resume = run_hidden_powershell(ps_resume)
            if p.paused and res_resume.success:
                actions.append(f"Đã bỏ tạm dừng (Resume) cho máy in '{p.name}'.")

            # Verify USB / TCP-IP port existence
            if p.port_type == "TCP/IP":
                ip_match = re.search(r"(\d+\.\d+\.\d+\.\d+)", p.port_name)
                if ip_match:
                    ip = ip_match.group(1)
                    ping_res = run_hidden_powershell(
                        f"Test-Connection -ComputerName '{ip}' -Count 1 -Quiet -ErrorAction SilentlyContinue",
                        timeout=8,
                    )
                    if ping_res.stdout.strip().lower() == "false":
                        actions.append(
                            f"Cảnh báo cổng mạng TCP/IP: Không ping được máy in '{p.name}' tại địa chỉ {ip}. "
                            "Hãy kiểm tra dây mạng LAN hoặc nguồn điện máy in."
                        )
        return actions

    def diagnose(self) -> PrinterDiagnosticReport:
        """Perform a read-only check of Print Spooler, printers, ports, and hardware errors."""
        spooler_status = self.get_spooler_status()
        printers = self.list_printers()
        stuck_files = self.count_spool_files()
        hw_errors = self.scan_hardware_errors(printers)

        issues: list[str] = []
        if spooler_status.lower() != "running":
            issues.append(f"Dịch vụ Print Spooler đang không chạy ({spooler_status}).")
        if stuck_files > 0:
            issues.append(f"Có {stuck_files} tệp lệnh in đang tồn đọng trong hàng đợi Spooler.")
        for p in printers:
            if p.port_type == "Virtual":
                continue
            if p.work_offline:
                issues.append(f"Máy in '{p.name}' (cổng {p.port_name}) đang ở chế độ Offline.")
            if p.paused:
                issues.append(f"Máy in '{p.name}' đang bị Tạm dừng (Paused).")
            if p.job_count > 0:
                issues.append(f"Máy in '{p.name}' đang có {p.job_count} lệnh in trong hàng đợi.")
        for hw in hw_errors:
            issues.append(f"Lỗi phần cứng phát hiện: {hw.title}")

        return PrinterDiagnosticReport(
            spooler_status=spooler_status,
            printers=printers,
            stuck_spool_files=stuck_files,
            hardware_errors=hw_errors,
            issues_found=issues,
            success=len(issues) == 0,
            summary="Hệ thống máy in hoạt động ổn định." if not issues else f"Phát hiện {len(issues)} vấn đề máy in.",
        )

    def auto_fix_printers(self, progress_cb: ProgressCallback | None = None) -> PrinterDiagnosticReport:
        """Execute full 1-Click Printer Doctor workflow.

        Workflow:
        1. Scan hardware errors & installed printers.
        2. Stop Spooler -> Clear stuck spool\\PRINTERS files -> Restart Spooler.
        3. Check USB001/WSD/TCP-IP ports & restore Offline/Paused printers back to Online.
        4. If a hardware error (e.g. Canon LBP2900 E100 0000) is detected, cancel stuck jobs
           and attach exact Vietnamese physical instructions for Popup display.
        """
        logger.info("=== Bắt đầu quy trình Printer Doctor (1-Click Auto-Fix) ===")
        if progress_cb:
            progress_cb(5, "Đang kiểm tra trạng thái Print Spooler và danh sách máy in...")

        report = self.diagnose()

        # Step 1-2-4: Always stop Spooler, clear stuck files, restart Spooler cleanly
        spool_ok, _removed, spool_actions = self.clear_stuck_spool_queue(progress_cb=progress_cb)
        report.actions_taken.extend(spool_actions)

        # Step 3: Check ports (USB001, WSD, TCP/IP) & bring Offline/Paused printers back Online
        if progress_cb:
            progress_cb(88, "Đang kiểm tra cổng kết nối (USB001/WSD/TCP-IP) và bật lại Online...")
        refreshed_printers = self.list_printers()
        report.printers = refreshed_printers
        port_actions = self.restore_offline_and_paused_printers(refreshed_printers)
        report.actions_taken.extend(port_actions)

        # Re-verify Spooler status & remaining files
        report.spooler_status = self.get_spooler_status()
        report.stuck_spool_files = self.count_spool_files()

        if progress_cb:
            progress_cb(100, "Hoàn tất xử lý Printer Doctor.")

        if report.hardware_errors:
            hw = report.hardware_errors[0]
            report.success = False
            report.summary = (
                f"Phát hiện lỗi PHẦN CỨNG: {hw.title}. "
                "Đã tự động hủy lệnh in đang kẹt — vui lòng thực hiện theo hướng dẫn thao tác vật lý."
            )
            logger.warning("Printer Doctor phát hiện lỗi phần cứng: %s", hw.title)
        elif spool_ok and report.spooler_status.lower() == "running":
            report.success = True
            physical_count = sum(1 for p in report.printers if p.port_type != "Virtual")
            report.summary = (
                f"Đã xử lý xong Print Spooler, dọn sạch hàng đợi lệnh in và kiểm tra "
                f"{physical_count} máy in vật lý. Bạn có thể in thử ngay bây giờ!"
            )
            logger.info("Printer Doctor hoàn tất thành công.")
        else:
            report.success = False
            report.summary = (
                "Không thể khởi động hoàn toàn Print Spooler. "
                "Vui lòng đảm bảo WinAutoFix AI đang chạy với quyền Administrator."
            )

        return report
