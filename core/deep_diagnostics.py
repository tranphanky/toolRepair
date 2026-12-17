"""Ultra-Fast Parallel Enterprise Deep Diagnostics & Surgical Auto-Remediation Engine.

Replaces slow sequential PowerShell polling with:
- Parallel ThreadPoolExecutor probes (~2-4 seconds full enterprise scan)
- Single batched PowerShell CIM/EventLog/PnP JSON query (1 cold start instead of 8+)
- Native Win32/psutil/winreg/socket probes running concurrently
- Deep detection of issues missed by basic tools:
  * Dead/hijacked Windows Proxy, APIPA 169.254.x.x IP, missing Gateway, DNS failure
  * Device Manager PnP driver errors (Code 10, 22, 28, 31, 43)
  * 24-hour Event Viewer classification (BSOD, Disk/NTFS, App Crash .exe/.dll, Hang, SideBySide DLL, SCM)
  * Critical Windows Services (Spooler, Audio, DHCP, DNS, Update, LAN/SMB, Firewall, Defender, Time)
  * Microsoft Office zombie processes, DisabledItems crashes, stale ~$ locks
  * Printer state bitmasks, PrintService errors, stuck spool files & hardware error popups
  * Low disk space (<10% / C:<10GB), SMART PredictFailure, Pending Reboot, Hosts anomaly, Temp bloat
"""

from __future__ import annotations

import concurrent.futures
import json
import os
import platform
import re
import socket
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from core.enterprise_fix import EnterpriseRepair, check_system_proxy_status
from core.logger import get_logger
from core.office_apps_fix import OfficeDoctor
from core.printer_fix import HardwareErrorMatch, PrinterDoctor
from core.system_utils import run_hidden_powershell

logger = get_logger("DeepDiagnostics")

ProgressCallback = Callable[[int, str], None]


# Device Manager ConfigManagerErrorCode human-readable Vietnamese explanations
PNP_ERROR_CODES: dict[int, str] = {
    1: "Thiết bị chưa được cấu hình đúng (Code 1)",
    3: "Driver thiết bị có thể bị hỏng hoặc thiếu bộ nhớ (Code 3)",
    10: "Thiết bị không thể khởi động (Code 10 — lỗi Driver hoặc phần cứng)",
    12: "Xung đột tài nguyên thiết bị (Code 12)",
    18: "Cần cài đặt lại Driver cho thiết bị này (Code 18)",
    19: "Lỗi cấu hình Registry của Driver (Code 19)",
    22: "Thiết bị đang bị vô hiệu hóa / Disabled (Code 22)",
    28: "Chưa cài đặt Driver cho thiết bị (Code 28)",
    31: "Windows không tải được Driver cần thiết (Code 31)",
    32: "Dịch vụ Driver của thiết bị đã bị tắt trong Registry (Code 32)",
    39: "Driver bị hỏng hoặc thiếu tệp hệ thống (Code 39)",
    43: "Thiết bị báo lỗi và đã bị Windows dừng (Code 43 — thường gặp ở USB/VGA/Máy in)",
    45: "Thiết bị phần cứng hiện chưa kết nối vào máy (Code 45)",
    52: "Windows không xác minh được chữ ký số của Driver (Code 52)",
}

# Crucial Windows services expected to be running on healthy enterprise PCs
CRITICAL_SERVICES_VI: dict[str, tuple[str, str]] = {
    "Spooler": ("Dịch vụ Máy in (Print Spooler)", "fix_spooler"),
    "Dnscache": ("Bộ nhớ đệm phân giải DNS (DNS Client)", "fix_network_dns"),
    "Dhcp": ("Cấp phát địa chỉ IP tự động (DHCP Client)", "fix_network_dns"),
    "AudioSrv": ("Dịch vụ Âm thanh Windows (Windows Audio)", "fix_audio_drivers"),
    "AudioEndpointBuilder": ("Quản lý thiết bị Âm thanh (Audio Endpoint)", "fix_audio_drivers"),
    "LanmanWorkstation": ("Kết nối chia sẻ tệp mạng LAN (SMB Client)", "fix_enterprise_services"),
    "mpssvc": ("Tường lửa Windows Defender Firewall", "fix_enterprise_services"),
    "w32time": ("Đồng bộ thời gian Windows (Windows Time)", "fix_enterprise_services"),
    "wuauserv": ("Dịch vụ cập nhật Windows Update", "fix_windows_update"),
}

# Single-shot batched PowerShell script: collects Services, PnP Driver Errors, Printers,
# Network IP/Gateway, 24h Event Viewer (System + Application + PrintService), SMART,
# Pending Reboot, and Defender/Firewall in ONE fast execution!
_BATCHED_PS_PROBE = r"""
$ErrorActionPreference = 'SilentlyContinue'
$result = [ordered]@{}

# 1. Critical Services
$svcNames = @('Spooler','Dnscache','Dhcp','AudioSrv','AudioEndpointBuilder','wuauserv','BITS','CryptSvc','LanmanWorkstation','LanmanServer','mpssvc','w32time','WinDefend','ClickToRunSvc')
$svcs = @()
foreach ($n in $svcNames) {
    $s = Get-Service -Name $n -ErrorAction SilentlyContinue
    if ($s) {
        $svcs += [PSCustomObject]@{ Name = $s.Name; Status = $s.Status.ToString(); StartType = $s.StartType.ToString() }
    }
}
$result['Services'] = $svcs

# 2. Device Manager PnP Errors (Yellow exclamation marks)
$pnp = @(Get-CimInstance -ClassName Win32_PnPEntity -Filter "ConfigManagerErrorCode != 0" |
    Select-Object -First 15 Name, PNPClass, ConfigManagerErrorCode, Status)
$result['PnpErrors'] = $pnp

# 3. Printers & Stuck Jobs
$printers = @(Get-CimInstance -ClassName Win32_Printer |
    Select-Object Name, PortName, WorkOffline, PrinterStatus, PrinterState, DetectedErrorState)
$jobs = @(Get-CimInstance -ClassName Win32_PrintJob |
    Select-Object -First 20 Name, Document, JobStatus, Status)
$result['Printers'] = $printers
$result['PrintJobs'] = $jobs

# 4. Network Adapters (Enabled IP / APIPA / Gateway)
$nics = @(Get-CimInstance -ClassName Win32_NetworkAdapterConfiguration -Filter "IPEnabled = TRUE" |
    Select-Object Description, IPAddress, DefaultIPGateway, DNSServerSearchOrder, DHCPEnabled)
$result['NetworkAdapters'] = $nics

# 5. Event Viewer (Last 24h Level 1 & 2 via fast XPath on System & Application)
$xpath = '*[System[(Level=1 or Level=2) and TimeCreated[timediff(@SystemTime) <= 86400000]]]'
$sysEv = @(Get-WinEvent -LogName 'System' -FilterXPath $xpath -MaxEvents 20 -ErrorAction SilentlyContinue |
    Select-Object @{N='Time';E={$_.TimeCreated.ToString('dd/MM/yyyy HH:mm:ss')}}, LogName, LevelDisplayName, ProviderName, Id,
    @{N='Message';E={ if ($_.Message) { ($_.Message -replace '\r?\n',' ').Substring(0, [Math]::Min(260, $_.Message.Length)) } else { '' } }})
$appEv = @(Get-WinEvent -LogName 'Application' -FilterXPath $xpath -MaxEvents 20 -ErrorAction SilentlyContinue |
    Select-Object @{N='Time';E={$_.TimeCreated.ToString('dd/MM/yyyy HH:mm:ss')}}, LogName, LevelDisplayName, ProviderName, Id,
    @{N='Message';E={ if ($_.Message) { ($_.Message -replace '\r?\n',' ').Substring(0, [Math]::Min(260, $_.Message.Length)) } else { '' } }})
$prtEv = @(Get-WinEvent -LogName 'Microsoft-Windows-PrintService/Admin' -FilterXPath $xpath -MaxEvents 8 -ErrorAction SilentlyContinue |
    Select-Object @{N='Time';E={$_.TimeCreated.ToString('dd/MM/yyyy HH:mm:ss')}}, LogName, LevelDisplayName, ProviderName, Id,
    @{N='Message';E={ if ($_.Message) { ($_.Message -replace '\r?\n',' ').Substring(0, [Math]::Min(260, $_.Message.Length)) } else { '' } }})
$result['Events'] = @($sysEv) + @($appEv) + @($prtEv)

# 6. Disk SMART PredictFailure
$smart = @(Get-CimInstance -Namespace root\wmi -ClassName MSStorageDriver_FailurePredictStatus -ErrorAction SilentlyContinue |
    Where-Object { $_.PredictFailure -eq $true } | Select-Object InstanceName, PredictFailure, Reason)
$result['SmartWarnings'] = $smart

# 7. Pending Reboot Check
$rebootPending = (Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\Component Based Servicing\RebootPending') -or
                 (Test-Path 'HKLM:\SOFTWARE\Microsoft\Windows\CurrentVersion\WindowsUpdate\Auto Update\RebootRequired')
$result['RebootPending'] = [bool]$rebootPending

# 8. Windows Defender Real-Time Protection Status
$mp = Get-MpComputerStatus -ErrorAction SilentlyContinue
if ($mp) {
    $result['DefenderRT'] = [bool]$mp.RealTimeProtectionEnabled
} else {
    $result['DefenderRT'] = $null
}

$result | ConvertTo-Json -Depth 4 -Compress
"""


@dataclass
class DiagnosticFinding:
    id: str
    category: str       # network, printer, office, driver, system, storage, app_crash, security
    severity: str       # critical, high, medium, info
    title: str
    detail: str
    auto_fixable: bool = False
    fix_action_id: str = ""
    manual_guidance: str = ""


@dataclass
class DeepScanReport:
    hostname: str
    os_version: str
    scan_duration_sec: float
    health_score: int
    health_grade: str
    cpu_percent: float
    ram_percent: float
    ram_used_gb: float
    ram_total_gb: float
    network_online: bool
    spooler_status: str
    findings: list[DiagnosticFinding] = field(default_factory=list)
    events_raw: list[dict[str, Any]] = field(default_factory=list)
    hardware_printer_alerts: list[HardwareErrorMatch] = field(default_factory=list)
    actions_taken: list[str] = field(default_factory=list)
    summary: str = ""

    def to_ai_context_text(self) -> str:
        """Format deep scan findings into concise, high-signal context for Gemini/Gemma AI."""
        lines = [
            f"=== KẾT QUẢ QUÉT SÂU HỆ THỐNG ({self.scan_duration_sec:.1f}s) ===",
            f"- Máy: {self.hostname} | HĐH: {self.os_version} | Điểm sức khỏe: {self.health_score}/100 ({self.health_grade})",
            f"- Tài nguyên: CPU {self.cpu_percent:.0f}% | RAM {self.ram_percent:.0f}% ({self.ram_used_gb:.1f}/{self.ram_total_gb:.1f} GB)",
            f"- Mạng Internet: {'Trực tuyến' if self.network_online else 'MẤT KẾT NỐI'} | Print Spooler: {self.spooler_status}",
        ]
        if self.findings:
            lines.append(f"- CÁC LỖI PHÁT HIỆN CHUYÊN SÂU ({len(self.findings)} mục):")
            for f in self.findings[:18]:
                lines.append(f"  * [{f.severity.upper()}/{f.category}] {f.title}: {f.detail[:220]}")
        else:
            lines.append("- Không phát hiện lỗi rõ ràng trong các lớp kiểm tra tự động.")

        if self.events_raw:
            lines.append("- SỰ KIỆN LỖI EVENT VIEWER GẦN ĐÂY (24h):")
            for ev in self.events_raw[:8]:
                lines.append(
                    f"  * [{ev.get('Time', '')}] [{ev.get('LogName', '')}] "
                    f"{ev.get('ProviderName', '')} (ID {ev.get('Id', '')}): {str(ev.get('Message', ''))[:180]}"
                )
        return "\n".join(lines)


def classify_event_findings(events: list[dict[str, Any]]) -> list[DiagnosticFinding]:
    """Analyze raw 24-hour Event Viewer entries and extract structured root-cause findings."""
    findings: list[DiagnosticFinding] = []
    bsod_events: list[dict[str, Any]] = []
    disk_events: list[dict[str, Any]] = []
    app_crashes: dict[str, dict[str, Any]] = {}
    app_hangs: dict[str, int] = {}
    dll_errors: list[dict[str, Any]] = []
    print_errors: list[dict[str, Any]] = []
    scm_errors: list[dict[str, Any]] = []

    for ev in events:
        provider = str(ev.get("ProviderName") or "")
        prov_low = provider.lower()
        ev_id = int(ev.get("Id") or 0)
        msg = str(ev.get("Message") or "")

        if ("kernel-power" in prov_low and ev_id == 41) or ("bugcheck" in prov_low and ev_id == 1001):
            bsod_events.append(ev)
        elif any(k in prov_low for k in ("disk", "ntfs", "stornvme", "iastor", "partmgr")) and ev_id in (7, 11, 51, 55, 153):
            disk_events.append(ev)
        elif "application error" in prov_low and ev_id == 1000:
            app_match = re.search(r"Faulting application name:\s*([^\s,]+)", msg, re.I)
            mod_match = re.search(r"Faulting module name:\s*([^\s,]+)", msg, re.I)
            app_name = app_match.group(1) if app_match else "Ứng dụng không rõ"
            mod_name = mod_match.group(1) if mod_match else "không rõ"
            entry = app_crashes.setdefault(app_name, {"count": 0, "module": mod_name, "time": ev.get("Time", "")})
            entry["count"] += 1
        elif ".net runtime" in prov_low and ev_id == 1026:
            app_match = re.search(r"Application:\s*([^\r\n\s]+)", msg, re.I)
            app_name = app_match.group(1) if app_match else ".NET App"
            entry = app_crashes.setdefault(app_name, {"count": 0, "module": ".NET Runtime", "time": ev.get("Time", "")})
            entry["count"] += 1
        elif "application hang" in prov_low and ev_id == 1002:
            app_match = re.search(r"program\s+([^\s]+)", msg, re.I)
            app_name = app_match.group(1) if app_match else "Ứng dụng"
            app_hangs[app_name] = app_hangs.get(app_name, 0) + 1
        elif "sidebyside" in prov_low and ev_id in (33, 59, 78):
            dll_errors.append(ev)
        elif "printservice" in prov_low:
            print_errors.append(ev)
        elif "service control manager" in prov_low and ev_id in (7000, 7023, 7031, 7034):
            scm_errors.append(ev)

    if bsod_events:
        latest = bsod_events[0]
        findings.append(
            DiagnosticFinding(
                id="ev_bsod",
                category="system",
                severity="critical",
                title=f"Phát hiện {len(bsod_events)} sự cố Màn hình xanh (BSOD) / Sập nguồn đột ngột (24h)",
                detail=f"Lần gần nhất [{latest.get('Time')}]: {latest.get('ProviderName')} (ID {latest.get('Id')}) — {str(latest.get('Message', ''))[:160]}",
                auto_fixable=False,
                manual_guidance="Nên chạy SFC /scannow + DISM, kiểm tra driver mới cài và nhiệt độ CPU/RAM.",
            )
        )

    if disk_events:
        latest = disk_events[0]
        findings.append(
            DiagnosticFinding(
                id="ev_disk_ntfs",
                category="storage",
                severity="critical",
                title=f"Cảnh báo lỗi đọc/ghi Ổ đĩa hoặc hệ thống tệp NTFS ({len(disk_events)} sự kiện)",
                detail=f"[{latest.get('Time')}] {latest.get('ProviderName')} (ID {latest.get('Id')}): {str(latest.get('Message', ''))[:170]}",
                auto_fixable=False,
                manual_guidance="Sao lưu ngay dữ liệu quan trọng và chạy kiểm tra ổ cứng (chkdsk /f hoặc CrystalDiskInfo).",
            )
        )

    for app_name, info in list(app_crashes.items())[:5]:
        is_office = app_name.lower() in ("excel.exe", "winword.exe", "powerpnt.exe", "outlook.exe")
        findings.append(
            DiagnosticFinding(
                id=f"ev_crash_{app_name.lower()}",
                category="office" if is_office else "app_crash",
                severity="high",
                title=f"Ứng dụng '{app_name}' bị văng/crash {info['count']} lần (24h qua)",
                detail=f"Module gây lỗi: {info['module']} (lần gần nhất: {info['time']}).",
                auto_fixable=is_office,
                fix_action_id="fix_office_suite" if is_office else "",
                manual_guidance=(
                    "Chạy công cụ 'Sửa bộ Office toàn diện' để dọn cache & tắt Add-in lỗi."
                    if is_office
                    else f"Kiểm tra cập nhật/cài lại {app_name} hoặc dùng AI Chẩn đoán kèm tên lỗi."
                ),
            )
        )

    if app_hangs:
        hung_desc = ", ".join(f"{name} ({cnt} lần)" for name, cnt in list(app_hangs.items())[:4])
        findings.append(
            DiagnosticFinding(
                id="ev_app_hang",
                category="app_crash",
                severity="medium",
                title="Phát hiện ứng dụng thường xuyên bị treo (Application Hang)",
                detail=f"Các ứng dụng bị đơ trong 24h qua: {hung_desc}.",
                auto_fixable=False,
            )
        )

    if dll_errors:
        findings.append(
            DiagnosticFinding(
                id="ev_sidebyside_dll",
                category="app_crash",
                severity="high",
                title=f"Lỗi thiếu/xung đột thư viện hệ thống Visual C++ / SideBySide ({len(dll_errors)} lỗi)",
                detail=str(dll_errors[0].get("Message", ""))[:180],
                auto_fixable=False,
                manual_guidance="Cần cài lại bộ Microsoft Visual C++ Redistributable (x64 & x86) mới nhất.",
            )
        )

    if print_errors:
        findings.append(
            DiagnosticFinding(
                id="ev_printservice",
                category="printer",
                severity="high",
                title=f"Nhật ký PrintService ghi nhận {len(print_errors)} lỗi in ấn gần đây",
                detail=str(print_errors[0].get("Message", ""))[:180],
                auto_fixable=True,
                fix_action_id="fix_spooler",
            )
        )

    if len(scm_errors) >= 2:
        findings.append(
            DiagnosticFinding(
                id="ev_scm_services",
                category="system",
                severity="medium",
                title=f"Có {len(scm_errors)} dịch vụ Windows khởi động thất bại / dừng bất ngờ (24h)",
                detail=str(scm_errors[0].get("Message", ""))[:180],
                auto_fixable=False,
            )
        )

    return findings


def calculate_health_score(findings: list[DiagnosticFinding]) -> tuple[int, str]:
    """Compute enterprise 0-100 health score and Vietnamese grade from findings."""
    score = 100
    penalties = {"critical": 22, "high": 12, "medium": 6, "info": 0}
    for f in findings:
        score -= penalties.get(f.severity, 4)
    score = max(0, min(100, score))

    if score >= 85:
        return score, "Tốt"
    if score >= 65:
        return score, "Cần chú ý"
    if score >= 40:
        return score, "Cảnh báo"
    return score, "Nghiêm trọng"


class DeepDiagnostics:
    """Blazing-fast parallel enterprise system auditor & surgical auto-remediator."""

    def __init__(self) -> None:
        self._printer_doctor = PrinterDoctor()
        self._office_doctor = OfficeDoctor()
        self._enterprise_repair = EnterpriseRepair()

    # ------------------------------------------------------------------
    # Fast Native Probes (Run Concurrently in ThreadPoolExecutor)
    # ------------------------------------------------------------------

    @staticmethod
    def _probe_resources_and_disks() -> dict[str, Any]:
        import psutil

        cpu = psutil.cpu_percent(interval=0.25)
        vm = psutil.virtual_memory()
        disks: list[dict[str, Any]] = []
        for part in psutil.disk_partitions(all=False):
            if "cdrom" in part.opts.lower() or not part.fstype:
                continue
            try:
                usage = psutil.disk_usage(part.mountpoint)
                disks.append({
                    "mount": part.mountpoint,
                    "percent": usage.percent,
                    "free_gb": round(usage.free / (1024 ** 3), 2),
                    "total_gb": round(usage.total / (1024 ** 3), 2),
                })
            except OSError:
                continue

        # Fast top memory processes (no extra sleep needed)
        heavy: list[dict[str, Any]] = []
        for p in psutil.process_iter(["pid", "name", "memory_percent"]):
            try:
                mem = p.info.get("memory_percent") or 0.0
                if mem >= 18.0:
                    heavy.append({
                        "pid": p.pid,
                        "name": p.info.get("name") or "",
                        "ram_percent": round(mem, 1),
                    })
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        heavy.sort(key=lambda x: x["ram_percent"], reverse=True)

        return {
            "cpu": round(cpu, 1),
            "ram": round(vm.percent, 1),
            "ram_used_gb": round(vm.used / (1024 ** 3), 2),
            "ram_total_gb": round(vm.total / (1024 ** 3), 2),
            "disks": disks,
            "heavy": heavy[:5],
        }

    @staticmethod
    def _probe_network_fast() -> dict[str, Any]:
        dns_ok = False
        internet_ok = False
        ip_resolved = ""
        try:
            socket.setdefaulttimeout(1.5)
            ip_resolved = socket.gethostbyname("www.google.com")
            dns_ok = True
            with socket.create_connection((ip_resolved, 443), timeout=1.5):
                internet_ok = True
        except OSError:
            try:
                with socket.create_connection(("1.1.1.1", 53), timeout=1.5):
                    internet_ok = True
            except OSError:
                pass
        proxy = check_system_proxy_status()
        return {"dns_ok": dns_ok, "internet_ok": internet_ok, "ip": ip_resolved, "proxy": proxy}

    @staticmethod
    def _probe_hung_windows_native() -> list[dict[str, Any]]:
        """Detect hung GUI windows in <10ms using native Win32 IsHungAppWindow (no PowerShell!)."""
        if sys.platform != "win32":
            return []
        hung: list[dict[str, Any]] = []
        try:
            import ctypes
            import psutil
            import win32gui  # type: ignore[import-not-found]
            import win32process  # type: ignore[import-not-found]

            user32 = ctypes.windll.user32

            def _enum(hwnd: int, _extra: Any) -> bool:
                if win32gui.IsWindowVisible(hwnd):
                    title = (win32gui.GetWindowText(hwnd) or "").strip()
                    if title and user32.IsHungAppWindow(hwnd):
                        _, pid = win32process.GetWindowThreadProcessId(hwnd)
                        try:
                            pname = psutil.Process(pid).name()
                        except Exception:
                            pname = f"PID:{pid}"
                        hung.append({"pid": pid, "name": pname, "title": title})
                return True

            win32gui.EnumWindows(_enum, None)
        except Exception:
            pass
        return hung

    @staticmethod
    def _probe_temp_and_hosts() -> dict[str, Any]:
        """Quick bounded check of %TEMP% bloat and Windows hosts file anomalies."""
        temp_bytes = 0
        temp_files = 0
        temp_dir = Path(os.environ.get("TEMP") or tempfile.gettempdir())
        if temp_dir.exists():
            try:
                for idx, entry in enumerate(temp_dir.iterdir()):
                    if idx > 1500:  # Cap scan so it always finishes in <100ms
                        break
                    try:
                        if entry.is_file():
                            temp_bytes += entry.stat().st_size
                            temp_files += 1
                    except OSError:
                        pass
            except OSError:
                pass

        hosts_entries = 0
        hosts_path = Path(r"C:\Windows\System32\drivers\etc\hosts")
        if sys.platform == "win32" and hosts_path.exists():
            try:
                for line in hosts_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                    s = line.strip()
                    if s and not s.startswith("#"):
                        hosts_entries += 1
            except OSError:
                pass

        return {
            "temp_mb": round(temp_bytes / (1024 * 1024), 1),
            "temp_files": temp_files,
            "hosts_entries": hosts_entries,
        }

    @staticmethod
    def _probe_batched_windows_ps() -> dict[str, Any]:
        """Single fast PowerShell JSON probe covering Services, PnP, Printers, Network, 24h Events, SMART."""
        if sys.platform != "win32":
            return {}
        res = run_hidden_powershell(_BATCHED_PS_PROBE, timeout=25)
        if not res.success or not res.stdout:
            logger.warning("Batched Windows probe không trả dữ liệu đầy đủ: %s", res.stderr[:200])
            return {}
        try:
            data = json.loads(res.stdout)
            return data if isinstance(data, dict) else {}
        except json.JSONDecodeError:
            logger.warning("Không parse được JSON từ batched Windows probe.")
            return {}

    # ------------------------------------------------------------------
    # Main Fast Parallel Scan (~2-4 seconds)
    # ------------------------------------------------------------------

    def run_fast_scan(self, progress_cb: ProgressCallback | None = None) -> DeepScanReport:
        """Run all 10 deep diagnostic probes concurrently and assemble a scored enterprise report."""
        t0 = time.monotonic()
        logger.info("=== Bắt đầu Quét sâu Toàn diện (Parallel Enterprise Audit) ===")
        if progress_cb:
            progress_cb(10, "Đang chạy song song 10 bộ kiểm tra hệ thống, mạng, driver, Office & Event Viewer...")

        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            f_ps = pool.submit(self._probe_batched_windows_ps)
            f_res = pool.submit(self._probe_resources_and_disks)
            f_net = pool.submit(self._probe_network_fast)
            f_hung = pool.submit(self._probe_hung_windows_native)
            f_temp = pool.submit(self._probe_temp_and_hosts)
            f_office_and_hw = pool.submit(
                lambda: {
                    "zombies": self._office_doctor.find_zombie_office_processes(),
                    "disabled_items": self._office_doctor.find_office_disabled_items(),
                    "stale_locks": self._office_doctor.find_stale_lock_files(),
                    "hw_printers": self._printer_doctor.scan_hardware_errors(printers=[]),
                    "spool_files": self._printer_doctor.count_spool_files(),
                    "spooler_status": self._printer_doctor.get_spooler_status(),
                }
            )

            res_data = f_res.result()
            net_data = f_net.result()
            hung_windows = f_hung.result()
            temp_data = f_temp.result()
            if progress_cb:
                progress_cb(55, "Đang tổng hợp dữ liệu Dịch vụ, Driver Device Manager & Event Viewer 24h...")
            office_hw = f_office_and_hw.result()
            ps_data = f_ps.result()

        if progress_cb:
            progress_cb(85, "Đang phân tích nguyên nhân gốc rễ và tính điểm sức khỏe hệ thống...")

        findings: list[DiagnosticFinding] = []
        spooler_status = office_hw["spooler_status"]

        # 1. Dead/Hijacked Proxy & Network Connectivity
        proxy = net_data["proxy"]
        if proxy.get("is_dead"):
            findings.append(
                DiagnosticFinding(
                    id="net_dead_proxy",
                    category="network",
                    severity="critical",
                    title=f"Phát hiện Proxy Windows bị kẹt/chết ({proxy.get('server')})",
                    detail=proxy["detail"],
                    auto_fixable=True,
                    fix_action_id="fix_proxy",
                )
            )
        if not net_data["internet_ok"]:
            findings.append(
                DiagnosticFinding(
                    id="net_offline",
                    category="network",
                    severity="critical",
                    title="Máy tính đang mất kết nối Internet",
                    detail="Không kết nối được tới máy chủ DNS/Internet (443/53).",
                    auto_fixable=True,
                    fix_action_id="fix_network_dns",
                )
            )
        elif not net_data["dns_ok"]:
            findings.append(
                DiagnosticFinding(
                    id="net_dns_fail",
                    category="network",
                    severity="high",
                    title="Lỗi phân giải tên miền DNS (vào được IP nhưng không mở được web)",
                    detail="Kết nối tới 1.1.1.1 thành công nhưng phân giải DNS bị thất bại.",
                    auto_fixable=True,
                    fix_action_id="fix_network_dns",
                )
            )

        # Check NIC APIPA 169.254.x.x or Missing Gateway from PS probe
        for nic in (ps_data.get("NetworkAdapters") or []):
            if not isinstance(nic, dict):
                continue
            ips = nic.get("IPAddress") or []
            if isinstance(ips, str):
                ips = [ips]
            gws = nic.get("DefaultIPGateway") or []
            desc = str(nic.get("Description") or "Card mạng")
            if any(str(ip).startswith("169.254.") for ip in ips):
                findings.append(
                    DiagnosticFinding(
                        id="net_apipa",
                        category="network",
                        severity="critical",
                        title=f"Lỗi cấp phát IP (DHCP APIPA 169.254.x.x) trên {desc}",
                        detail="Card mạng không nhận được địa chỉ IP hợp lệ từ Router/DHCP Server doanh nghiệp.",
                        auto_fixable=True,
                        fix_action_id="fix_network_dns",
                    )
                )
            elif ips and not gws and not net_data["internet_ok"]:
                findings.append(
                    DiagnosticFinding(
                        id="net_no_gw",
                        category="network",
                        severity="high",
                        title=f"Card mạng '{desc}' bị thiếu Default Gateway",
                        detail=f"Địa chỉ IP hiện tại: {', '.join(str(x) for x in ips[:2])} nhưng không có Gateway.",
                        auto_fixable=True,
                        fix_action_id="fix_network_dns",
                    )
                )

        # 2. Critical Services
        for svc in (ps_data.get("Services") or []):
            if not isinstance(svc, dict):
                continue
            name = str(svc.get("Name") or "")
            status = str(svc.get("Status") or "")
            start_type = str(svc.get("StartType") or "")
            if name == "Spooler":
                spooler_status = status
            if name in CRITICAL_SERVICES_VI and status.lower() != "running":
                # wuauserv and w32time are often Manual when idle; only flag Automatic/core stopped services or Disabled
                if name in ("wuauserv", "w32time") and start_type.lower() != "disabled":
                    continue
                vi_label, fix_id = CRITICAL_SERVICES_VI[name]
                findings.append(
                    DiagnosticFinding(
                        id=f"svc_{name.lower()}",
                        category="printer" if name == "Spooler" else "system",
                        severity="high" if name in ("Spooler", "Dnscache", "Dhcp", "AudioSrv", "mpssvc") else "medium",
                        title=f"Dịch vụ thiết yếu đang dừng: {vi_label}",
                        detail=f"Dịch vụ '{name}' đang ở trạng thái '{status}' (StartType: {start_type}).",
                        auto_fixable=True,
                        fix_action_id=fix_id,
                    )
                )

        # 3. Device Manager PnP Hardware/Driver Errors
        for dev in (ps_data.get("PnpErrors") or []):
            if not isinstance(dev, dict):
                continue
            code = int(dev.get("ConfigManagerErrorCode") or 0)
            if code == 0:
                continue
            dname = str(dev.get("Name") or "Thiết bị không xác định")
            reason = PNP_ERROR_CODES.get(code, f"Mã lỗi Device Manager: Code {code}")
            findings.append(
                DiagnosticFinding(
                    id=f"pnp_{code}_{dname[:20]}",
                    category="driver",
                    severity="high" if code in (10, 18, 28, 31, 43) else "medium",
                    title=f"Lỗi Driver / Thiết bị: {dname}",
                    detail=reason,
                    auto_fixable=(code in (22, 10, 43)),
                    fix_action_id="fix_audio_drivers" if code in (22, 10, 43) else "",
                    manual_guidance="Mở Device Manager kiểm tra hoặc cập nhật lại Driver chính hãng nếu lỗi còn tồn tại.",
                )
            )

        # 4. Printers & Hardware Printer Alerts
        hw_alerts: list[HardwareErrorMatch] = office_hw["hw_printers"]
        for hw in hw_alerts:
            findings.append(
                DiagnosticFinding(
                    id=f"prt_hw_{hw.code}",
                    category="printer",
                    severity="critical",
                    title=f"Lỗi PHẦN CỨNG máy in: {hw.title}",
                    detail=hw.root_cause,
                    auto_fixable=True,
                    fix_action_id="fix_spooler",
                    manual_guidance="\n".join(hw.manual_steps),
                )
            )

        if office_hw["spool_files"] > 0:
            findings.append(
                DiagnosticFinding(
                    id="prt_spool_files",
                    category="printer",
                    severity="high",
                    title=f"Có {office_hw['spool_files']} tệp lệnh in bị kẹt trong Print Spooler",
                    detail=r"Thư mục C:\Windows\System32\spool\PRINTERS đang có lệnh in tồn đọng gây tắc hàng đợi.",
                    auto_fixable=True,
                    fix_action_id="fix_spooler",
                )
            )

        for prt in (ps_data.get("Printers") or []):
            if not isinstance(prt, dict):
                continue
            pname = str(prt.get("Name") or "")
            port = str(prt.get("PortName") or "")
            if any(v in port.upper() for v in ("PORTPROMPT", "NUL", "SHRFAX", "PDF", "XPS", "ONENOTE")):
                continue
            pstate = int(prt.get("PrinterState") or 0)
            offline = bool(prt.get("WorkOffline")) or bool(pstate & 0x00000080)
            paused = bool(pstate & 0x00000001)
            has_err = bool(pstate & 0x00000002) or int(prt.get("DetectedErrorState") or 0) > 2
            if offline or paused or has_err:
                tags = []
                if offline:
                    tags.append("Offline")
                if paused:
                    tags.append("Tạm dừng (Paused)")
                if has_err:
                    tags.append("Trạng thái Error")
                findings.append(
                    DiagnosticFinding(
                        id=f"prt_state_{pname[:20]}",
                        category="printer",
                        severity="high",
                        title=f"Máy in '{pname}' đang gặp sự cố ({', '.join(tags)})",
                        detail=f"Cổng kết nối: {port} | PrinterState={pstate}.",
                        auto_fixable=True,
                        fix_action_id="fix_spooler",
                    )
                )

        # 5. Microsoft Office Health (Zombies, DisabledItems, Stale ~$ Locks)
        if office_hw["zombies"]:
            names = ", ".join(f"{z['name']} (PID {z['pid']})" for z in office_hw["zombies"])
            findings.append(
                DiagnosticFinding(
                    id="office_zombies",
                    category="office",
                    severity="high",
                    title=f"Phát hiện {len(office_hw['zombies'])} tiến trình Excel/Word/Outlook chạy ngầm bị treo",
                    detail=f"Tiến trình ẩn đang chiếm khóa tệp: {names}. Đây là nguyên nhân hay gây lỗi không mở hoặc không lưu được file Excel/Word.",
                    auto_fixable=True,
                    fix_action_id="fix_office_suite",
                )
            )
        if office_hw["disabled_items"]:
            findings.append(
                DiagnosticFinding(
                    id="office_disabled_items",
                    category="office",
                    severity="medium",
                    title="Microsoft Office đang khóa một số Add-in/tài liệu do lỗi trước đó",
                    detail="; ".join(office_hw["disabled_items"]),
                    auto_fixable=True,
                    fix_action_id="fix_office_suite",
                )
            )
        if office_hw["stale_locks"]:
            findings.append(
                DiagnosticFinding(
                    id="office_stale_locks",
                    category="office",
                    severity="medium",
                    title=f"Phát hiện {len(office_hw['stale_locks'])} tệp khóa tạm Office (~$*.xlsx/docx)",
                    detail="Các tệp khóa bị kẹt có thể làm hiện thông báo 'File is locked for editing'.",
                    auto_fixable=True,
                    fix_action_id="fix_office_suite",
                )
            )

        # 6. Storage & SMART Health
        for sm in (ps_data.get("SmartWarnings") or []):
            if isinstance(sm, dict) and sm.get("PredictFailure"):
                findings.append(
                    DiagnosticFinding(
                        id="disk_smart_fail",
                        category="storage",
                        severity="critical",
                        title="CẢNH BÁO SMART: Ổ cứng có dấu hiệu sắp hỏng vật lý!",
                        detail=f"Ổ đĩa {sm.get('InstanceName', '')} báo PredictFailure=True. Hãy sao lưu dữ liệu ngay lập tức!",
                        auto_fixable=False,
                    )
                )

        for d in res_data["disks"]:
            is_sys_drive = d["mount"].upper().startswith("C:")
            if (is_sys_drive and d["free_gb"] < 10.0) or d["percent"] >= 92.0:
                findings.append(
                    DiagnosticFinding(
                        id=f"disk_low_{d['mount']}",
                        category="storage",
                        severity="critical" if (is_sys_drive and d["free_gb"] < 5.0) else "high",
                        title=f"Ổ đĩa {d['mount']} sắp đầy (chỉ còn trống {d['free_gb']} GB / {d['total_gb']} GB)",
                        detail="Thiếu dung lượng ổ C: gây treo Excel/Word, lỗi in ấn Spooler và không cài được cập nhật.",
                        auto_fixable=True,
                        fix_action_id="fix_temp",
                    )
                )

        # 7. CPU / RAM & Hung Windows
        if res_data["cpu"] >= 90.0 or res_data["ram"] >= 90.0:
            top_str = ", ".join(f"{p['name']} ({p['ram_percent']}% RAM)" for p in res_data["heavy"][:3])
            findings.append(
                DiagnosticFinding(
                    id="res_overload",
                    category="system",
                    severity="high",
                    title=f"Tài nguyên hệ thống quá tải (CPU {res_data['cpu']}% | RAM {res_data['ram']}%)",
                    detail=f"Tiến trình tiêu thụ nhiều nhất: {top_str or 'Hệ thống'}.",
                    auto_fixable=False,
                )
            )
        if hung_windows:
            h_names = ", ".join(f"{w['name']} ({w['title'][:35]})" for w in hung_windows[:4])
            is_exp = any(w["name"].lower() == "explorer.exe" for w in hung_windows)
            findings.append(
                DiagnosticFinding(
                    id="ui_hung_windows",
                    category="system",
                    severity="high",
                    title=f"Phát hiện {len(hung_windows)} cửa sổ ứng dụng đang bị treo (Not Responding)",
                    detail=f"Danh sách: {h_names}",
                    auto_fixable=is_exp,
                    fix_action_id="fix_explorer" if is_exp else "",
                )
            )

        # 8. Temp Bloat, Hosts Anomaly, Pending Reboot & Defender Security
        if temp_data["temp_mb"] >= 500.0 or temp_data["temp_files"] >= 800:
            findings.append(
                DiagnosticFinding(
                    id="sys_temp_bloat",
                    category="storage",
                    severity="medium",
                    title=f"Thư mục tệp tạm phình to ({temp_data['temp_mb']} MB, {temp_data['temp_files']}+ tệp)",
                    detail="Nên dọn sạch %TEMP% & Windows\\Temp để tăng tốc mở ứng dụng và giải phóng ổ C:.",
                    auto_fixable=True,
                    fix_action_id="fix_temp",
                )
            )
        if temp_data["hosts_entries"] >= 25:
            findings.append(
                DiagnosticFinding(
                    id="net_hosts_modified",
                    category="security",
                    severity="medium",
                    title=f"Tệp Windows hosts có nhiều mục chỉnh sửa ({temp_data['hosts_entries']} dòng)",
                    detail=r"Kiểm tra C:\Windows\System32\drivers\etc\hosts nếu bạn không truy cập được website/phần mềm doanh nghiệp.",
                    auto_fixable=False,
                )
            )
        if ps_data.get("RebootPending"):
            findings.append(
                DiagnosticFinding(
                    id="sys_reboot_pending",
                    category="system",
                    severity="medium",
                    title="Windows đang chờ khởi động lại để hoàn tất cập nhật (Pending Reboot)",
                    detail="Trạng thái Pending Reboot thường khiến cài đặt Office/Driver/Windows Update bị lỗi giữa chừng.",
                    auto_fixable=False,
                    manual_guidance="Lưu công việc và khởi động lại (Restart) máy tính trong thời gian thuận tiện.",
                )
            )
        if ps_data.get("DefenderRT") is False:
            findings.append(
                DiagnosticFinding(
                    id="sec_defender_off",
                    category="security",
                    severity="high",
                    title="Windows Defender Real-Time Protection đang bị TẮT",
                    detail="Bảo vệ thời gian thực đang tắt (có thể do phần mềm diệt virus khác quản lý hoặc bị tắt thủ công).",
                    auto_fixable=False,
                )
            )

        # 9. Classified 24-Hour Event Viewer Root Causes
        raw_events = ps_data.get("Events") or []
        if isinstance(raw_events, dict):
            raw_events = [raw_events]
        findings.extend(classify_event_findings(raw_events))

        # Sort findings by severity (critical -> high -> medium -> info)
        sev_order = {"critical": 0, "high": 1, "medium": 2, "info": 3}
        findings.sort(key=lambda x: sev_order.get(x.severity, 9))

        score, grade = calculate_health_score(findings)
        duration = round(time.monotonic() - t0, 2)

        if progress_cb:
            progress_cb(100, f"Hoàn tất quét sâu trong {duration:.1f} giây!")

        summary = (
            f"Quét sâu hoàn tất trong {duration:.1f}s — Điểm sức khỏe: {score}/100 ({grade}). "
            + (
                "Hệ thống hoạt động rất tốt, không phát hiện lỗi đáng kể!"
                if not findings
                else f"Phát hiện {len(findings)} vấn đề ({sum(1 for f in findings if f.auto_fixable)} mục có thể tự động sửa ngay)."
            )
        )
        logger.info(summary)

        return DeepScanReport(
            hostname=platform.node() or "Windows-PC",
            os_version=f"{platform.system()} {platform.release()} ({platform.version()[:24]})",
            scan_duration_sec=duration,
            health_score=score,
            health_grade=grade,
            cpu_percent=res_data["cpu"],
            ram_percent=res_data["ram"],
            ram_used_gb=res_data["ram_used_gb"],
            ram_total_gb=res_data["ram_total_gb"],
            network_online=net_data["internet_ok"] and net_data["dns_ok"] and not proxy.get("is_dead"),
            spooler_status=spooler_status,
            findings=findings,
            events_raw=raw_events,
            hardware_printer_alerts=hw_alerts,
            summary=summary,
        )

    # ------------------------------------------------------------------
    # Surgical Auto-Remediation for All Fixable Findings
    # ------------------------------------------------------------------

    def auto_fix_findings(
        self,
        report: DeepScanReport,
        progress_cb: ProgressCallback | None = None,
    ) -> list[str]:
        """Execute targeted fixes for every unique auto_fixable finding in the DeepScanReport."""
        from core.system_fix import SystemRepair

        sys_repair = SystemRepair()
        fix_ids = list(dict.fromkeys(f.fix_action_id for f in report.findings if f.auto_fixable and f.fix_action_id))
        actions: list[str] = []

        if not fix_ids:
            if progress_cb:
                progress_cb(100, "Không có mục lỗi nào cần chạy tự sửa tự động.")
            return ["Không có hạng mục lỗi tự động sửa nào cần thực thi."]

        total = len(fix_ids)
        for idx, fid in enumerate(fix_ids):
            pct = int(((idx + 0.3) / total) * 90)
            if fid == "fix_proxy":
                if progress_cb:
                    progress_cb(pct, "Đang gỡ bỏ Proxy Windows bị kẹt...")
                r = self._enterprise_repair.fix_dead_proxy()
                actions.append(r.summary)
            elif fid == "fix_spooler":
                if progress_cb:
                    progress_cb(pct, "Đang chạy Printer Doctor (Spooler, hàng đợi, cổng máy in)...")
                pr = self._printer_doctor.auto_fix_printers()
                actions.append(pr.summary)
            elif fid == "fix_network_dns":
                if progress_cb:
                    progress_cb(pct, "Đang Reset Mạng & làm mới DNS/Winsock/TCP-IP...")
                nr = sys_repair.reset_network_and_dns()
                actions.append(nr.summary)
            elif fid == "fix_office_suite":
                if progress_cb:
                    progress_cb(pct, "Đang xử lý lỗi bộ Microsoft Office (zombie process, cache, DisabledItems)...")
                ofr = self._office_doctor.fix_office_suite_health()
                actions.append(ofr.summary)
            elif fid == "fix_audio_drivers":
                if progress_cb:
                    progress_cb(pct, "Đang khôi phục Âm thanh & quét làm mới Driver PnP...")
                ar = self._enterprise_repair.repair_audio_and_drivers()
                actions.append(ar.summary)
            elif fid == "fix_windows_update":
                if progress_cb:
                    progress_cb(pct, "Đang làm mới Windows Update...")
                wr = self._enterprise_repair.repair_windows_update()
                actions.append(wr.summary)
            elif fid == "fix_enterprise_services":
                if progress_cb:
                    progress_cb(pct, "Đang khôi phục Dịch vụ Doanh nghiệp (Time, Installer, LAN/SMB)...")
                er = self._enterprise_repair.repair_enterprise_services()
                actions.append(er.summary)
            elif fid == "fix_temp":
                if progress_cb:
                    progress_cb(pct, "Đang dọn dẹp tệp tin tạm giải phóng ổ đĩa...")
                tr = sys_repair.clean_temp_files()
                actions.append(tr.summary)
            elif fid == "fix_explorer":
                if progress_cb:
                    progress_cb(pct, "Đang khởi động lại Windows Explorer bị đơ...")
                xr = sys_repair.restart_explorer()
                actions.append(xr.summary)

        report.actions_taken.extend(actions)
        if progress_cb:
            progress_cb(100, "Hoàn tất tự động sửa toàn bộ các hạng mục phát hiện!")
        return actions
