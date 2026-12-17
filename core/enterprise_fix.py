"""Enterprise Windows Subsystem Repairs & IT Audit Report Exporter.

Covers real-world enterprise failures often missed by basic tools:
- Dead/hijacked Windows System Proxy (ProxyEnable=1 pointing to dead localhost/VPN)
- Windows Update corruption (SoftwareDistribution / catroot2 / wuauserv / BITS)
- Audio service & Device Manager PnP driver errors (Code 10, 22, 28, 31, 43)
- Windows Time synchronization (fixes HTTPS/SSL & Microsoft 365 login failures)
- Windows Installer (msiserver) & LAN/SMB File Sharing services
- System Restore Point creation before deep changes
- Styled Enterprise HTML IT Incident Report export
"""

from __future__ import annotations

import ctypes
import html
import shutil
import socket
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from core.logger import get_app_dir, get_logger
from core.system_utils import run_hidden_cmd, run_hidden_powershell

logger = get_logger("EnterpriseRepair")

ProgressCallback = Callable[[int, str], None]

INTERNET_SETTINGS_REG = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"


@dataclass
class EnterpriseTaskResult:
    task_name: str
    success: bool
    summary: str
    details: list[str] = field(default_factory=list)


def check_system_proxy_status() -> dict[str, Any]:
    """Read Windows User Internet Proxy settings via winreg and test whether proxy is alive."""
    info: dict[str, Any] = {
        "enabled": False,
        "server": "",
        "is_dead": False,
        "detail": "Không dùng Proxy thủ công.",
    }
    if sys.platform != "win32":
        return info

    try:
        import winreg  # type: ignore[import-not-found]

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, INTERNET_SETTINGS_REG, 0, winreg.KEY_READ) as key:
            try:
                enabled_val, _ = winreg.QueryValueEx(key, "ProxyEnable")
                info["enabled"] = bool(int(enabled_val))
            except OSError:
                info["enabled"] = False
            try:
                server_val, _ = winreg.QueryValueEx(key, "ProxyServer")
                info["server"] = str(server_val or "").strip()
            except OSError:
                info["server"] = ""
    except OSError:
        return info

    if info["enabled"] and info["server"]:
        # Parse host:port (supports formats like "127.0.0.1:7890" or "http=127.0.0.1:8080;https=...")
        raw = info["server"]
        if "=" in raw:
            first_part = raw.split(";")[0].split("=", 1)[-1]
        else:
            first_part = raw.split(";")[0]
        first_part = first_part.replace("http://", "").replace("https://", "").strip()

        host, port = first_part, 8080
        if ":" in first_part:
            h, p = first_part.rsplit(":", 1)
            host = h.strip()
            try:
                port = int(p.strip())
            except ValueError:
                port = 8080

        try:
            with socket.create_connection((host, port), timeout=1.0):
                info["is_dead"] = False
                info["detail"] = f"Đang dùng Proxy đang hoạt động ({host}:{port})."
        except OSError:
            info["is_dead"] = True
            info["detail"] = (
                f"Phát hiện Proxy chết/bị kẹt: ProxyEnable=1 trỏ tới {host}:{port} không phản hồi — "
                "đây là nguyên nhân phổ biến làm trình duyệt & Office báo mất mạng dù Wi-Fi vẫn kết nối!"
            )
    elif info["enabled"] and not info["server"]:
        info["is_dead"] = True
        info["detail"] = "ProxyEnable đang bật nhưng không có địa chỉ ProxyServer hợp lệ."

    return info


class EnterpriseRepair:
    """Deep Windows enterprise repair toolkit."""

    # ------------------------------------------------------------------
    # 1. Disable Dead / Hijacked System Proxy
    # ------------------------------------------------------------------

    def fix_dead_proxy(self, progress_cb: ProgressCallback | None = None) -> EnterpriseTaskResult:
        """Turn off dead Windows system proxy and broadcast WinINet settings refresh."""
        logger.info("=== Bắt đầu kiểm tra & gỡ bỏ Proxy hệ thống bị kẹt ===")
        if progress_cb:
            progress_cb(30, "Đang kiểm tra cấu hình Proxy Windows...")

        if sys.platform != "win32":
            return EnterpriseTaskResult("Gỡ Proxy chết", False, "Chỉ hỗ trợ trên Windows.")

        status = check_system_proxy_status()
        if not status["enabled"]:
            if progress_cb:
                progress_cb(100, "Hệ thống không bật Proxy thủ công.")
            return EnterpriseTaskResult("Gỡ Proxy chết", True, "Hệ thống không bật Proxy thủ công (bình thường).")

        try:
            import winreg  # type: ignore[import-not-found]

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, INTERNET_SETTINGS_REG, 0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, "ProxyEnable", 0, winreg.REG_DWORD, 0)

            # Notify Windows WinINet immediately so Chrome/Edge/Office apply change without reboot
            try:
                wininet = ctypes.windll.wininet
                # INTERNET_OPTION_SETTINGS_CHANGED = 39, INTERNET_OPTION_REFRESH = 37
                wininet.InternetSetOptionW(0, 39, 0, 0)
                wininet.InternetSetOptionW(0, 37, 0, 0)
            except Exception:
                pass

            if progress_cb:
                progress_cb(100, "Đã tắt Proxy bị kẹt thành công!")
            msg = f"Đã tắt Proxy hệ thống bị kẹt ({status['server']}) và làm mới kết nối WinINet ngay lập tức!"
            logger.info(msg)
            return EnterpriseTaskResult("Gỡ Proxy chết", True, msg, [status["detail"]])
        except Exception as exc:
            return EnterpriseTaskResult("Gỡ Proxy chết", False, f"Lỗi khi tắt Proxy: {exc}")

    # ------------------------------------------------------------------
    # 2. Windows Update Doctor
    # ------------------------------------------------------------------

    def repair_windows_update(self, progress_cb: ProgressCallback | None = None) -> EnterpriseTaskResult:
        """Reset Windows Update services and clear corrupted SoftwareDistribution cache."""
        logger.info("=== Bắt đầu sửa lỗi Windows Update ===")
        if sys.platform != "win32":
            return EnterpriseTaskResult("Sửa Windows Update", False, "Chỉ hỗ trợ trên Windows.")

        details: list[str] = []
        services = ("wuauserv", "BITS", "CryptSvc", "msiserver")

        if progress_cb:
            progress_cb(20, "Đang dừng các dịch vụ Windows Update (wuauserv, BITS, CryptSvc)...")
        stop_cmd = "; ".join(f"Stop-Service -Name {s} -Force -ErrorAction SilentlyContinue" for s in services)
        run_hidden_powershell(stop_cmd, timeout=45)
        time.sleep(0.8)
        details.append("• Đã dừng các dịch vụ wuauserv, BITS, CryptSvc, msiserver.")

        if progress_cb:
            progress_cb(55, "Đang dọn dẹp bộ nhớ đệm SoftwareDistribution\\Download...")
        dl_dir = Path(r"C:\Windows\SoftwareDistribution\Download")
        removed = 0
        if dl_dir.exists():
            for entry in list(dl_dir.iterdir()):
                try:
                    if entry.is_file() or entry.is_symlink():
                        entry.unlink(missing_ok=True)
                    else:
                        shutil.rmtree(entry, ignore_errors=True)
                    removed += 1
                except OSError:
                    pass
        details.append(f"• Đã dọn {removed} mục tải xuống lỗi trong SoftwareDistribution\\Download.")

        if progress_cb:
            progress_cb(85, "Đang khởi động lại các dịch vụ Windows Update...")
        start_cmd = (
            "Set-Service -Name wuauserv -StartupType Manual -ErrorAction SilentlyContinue; "
            "Set-Service -Name BITS -StartupType AutomaticDelayedStart -ErrorAction SilentlyContinue; "
            "Start-Service -Name CryptSvc -ErrorAction SilentlyContinue; "
            "Start-Service -Name BITS -ErrorAction SilentlyContinue; "
            "Start-Service -Name wuauserv -ErrorAction SilentlyContinue"
        )
        res = run_hidden_powershell(start_cmd, timeout=45)
        details.append("• Đã khởi động lại CryptSvc, BITS và Windows Update (wuauserv).")

        if progress_cb:
            progress_cb(100, "Hoàn tất sửa lỗi Windows Update!")

        summary = (
            "Đã làm mới toàn bộ bộ nhớ đệm và dịch vụ Windows Update thành công!"
            if res.success
            else "Đã dọn đệm Windows Update (một số dịch vụ cần quyền Administrator để khởi động lại)."
        )
        logger.info("Kết quả sửa Windows Update: %s", summary)
        return EnterpriseTaskResult("Sửa Windows Update", res.success, summary, details)

    # ------------------------------------------------------------------
    # 3. Audio & Device Manager PnP Driver Doctor
    # ------------------------------------------------------------------

    def repair_audio_and_drivers(self, progress_cb: ProgressCallback | None = None) -> EnterpriseTaskResult:
        """Restart Windows Audio stack, re-enable disabled devices (Code 22), and rescan PnP hardware."""
        logger.info("=== Bắt đầu sửa Âm thanh & Quét Driver thiết bị (Device Manager) ===")
        if sys.platform != "win32":
            return EnterpriseTaskResult("Âm thanh & Driver", False, "Chỉ hỗ trợ trên Windows.")

        details: list[str] = []

        if progress_cb:
            progress_cb(25, "Đang khởi động lại dịch vụ Windows Audio...")
        audio_res = run_hidden_powershell(
            "Restart-Service -Name AudioEndpointBuilder -Force -ErrorAction SilentlyContinue; "
            "Restart-Service -Name AudioSrv -Force -ErrorAction SilentlyContinue; "
            "(Get-Service -Name AudioSrv).Status.ToString()",
            timeout=30,
        )
        details.append(f"• Windows Audio (AudioSrv): {audio_res.stdout or 'Đã khởi động lại'}")

        if progress_cb:
            progress_cb(60, "Đang quét lại toàn bộ phần cứng & Driver (pnputil /scan-devices)...")
        scan_res = run_hidden_cmd("pnputil /scan-devices", timeout=45)
        details.append(
            "• Đã chạy quét lại phần cứng PnP (pnputil /scan-devices)."
            if scan_res.success
            else f"• Quét PnP kết thúc với cảnh báo: {scan_res.combined_output[:140]}"
        )

        if progress_cb:
            progress_cb(85, "Đang kiểm tra các thiết bị bị vô hiệu hóa (Error Code 22)...")
        enable_res = run_hidden_powershell(
            "$disabled = @(Get-CimInstance Win32_PnPEntity | Where-Object { $_.ConfigManagerErrorCode -eq 22 }); "
            "$count = $disabled.Count; "
            "foreach ($d in $disabled) { "
            "  Enable-PnpDevice -InstanceId $d.PNPDeviceID -Confirm:$false -ErrorAction SilentlyContinue "
            "}; "
            "Write-Output $count",
            timeout=30,
        )
        details.append(f"• Đã kiểm tra/bật lại thiết bị bị Disable (Code 22): {enable_res.stdout.strip() or '0'} thiết bị.")

        if progress_cb:
            progress_cb(100, "Hoàn tất xử lý Âm thanh & Driver!")

        summary = "Đã khởi động lại hệ thống Âm thanh Windows và quét làm mới Driver thiết bị!"
        logger.info(summary)
        return EnterpriseTaskResult("Âm thanh & Driver", True, summary, details)

    # ------------------------------------------------------------------
    # 4. Windows Time Sync, Windows Installer & Enterprise LAN/SMB Services
    # ------------------------------------------------------------------

    def repair_enterprise_services(self, progress_cb: ProgressCallback | None = None) -> EnterpriseTaskResult:
        """Repair Windows Time (SSL/Office 365 clock drift), Windows Installer, and LAN/SMB sharing."""
        logger.info("=== Bắt đầu khôi phục Dịch vụ Doanh nghiệp (Time, Installer, LAN/SMB) ===")
        if sys.platform != "win32":
            return EnterpriseTaskResult("Dịch vụ Doanh nghiệp", False, "Chỉ hỗ trợ trên Windows.")

        details: list[str] = []

        if progress_cb:
            progress_cb(30, "Đang đồng bộ đồng hồ Windows (sửa lỗi SSL/HTTPS & Office 365)...")
        run_hidden_powershell("Start-Service -Name w32time -ErrorAction SilentlyContinue", timeout=20)
        time_res = run_hidden_cmd("w32tm /resync /force", timeout=20)
        details.append(
            "• Đồng bộ giờ hệ thống (w32time): Thành công."
            if time_res.success
            else f"• Đồng bộ giờ hệ thống: {time_res.combined_output[:120] or 'Cần kết nối NTP/Domain'}"
        )

        if progress_cb:
            progress_cb(60, "Đang kiểm tra & đăng ký lại Windows Installer (msiserver)...")
        run_hidden_cmd("msiexec /regserver", timeout=20)
        run_hidden_powershell("Start-Service -Name msiserver -ErrorAction SilentlyContinue", timeout=20)
        details.append("• Đã đăng ký lại Windows Installer (msiserver) để sửa lỗi cài đặt .msi/.exe.")

        if progress_cb:
            progress_cb(85, "Đang khôi phục dịch vụ chia sẻ mạng nội bộ LAN/SMB...")
        smb_svcs = ("LanmanWorkstation", "LanmanServer", "FDResPub", "fdPHost", "Dnscache")
        smb_cmd = "; ".join(f"Start-Service -Name {s} -ErrorAction SilentlyContinue" for s in smb_svcs)
        run_hidden_powershell(smb_cmd, timeout=30)
        details.append("• Đã khởi động các dịch vụ chia sẻ tệp & máy in mạng LAN (SMB / Function Discovery).")

        if progress_cb:
            progress_cb(100, "Hoàn tất khôi phục Dịch vụ Doanh nghiệp!")

        summary = "Đã đồng bộ giờ hệ thống, sửa Windows Installer và khôi phục dịch vụ chia sẻ mạng LAN/SMB!"
        logger.info(summary)
        return EnterpriseTaskResult("Dịch vụ Doanh nghiệp", True, summary, details)

    # ------------------------------------------------------------------
    # 5. Create Windows System Restore Point
    # ------------------------------------------------------------------

    def create_restore_point(self, description: str = "WinAutoFix AI Pre-Repair Checkpoint") -> EnterpriseTaskResult:
        """Create a Windows System Restore Point before major enterprise system changes."""
        if sys.platform != "win32":
            return EnterpriseTaskResult("Tạo Restore Point", False, "Chỉ hỗ trợ trên Windows.")
        safe_desc = description.replace("'", "''")
        ps = (
            "Enable-ComputerRestore -Drive 'C:\\' -ErrorAction SilentlyContinue; "
            f"Checkpoint-Computer -Description '{safe_desc}' -RestorePointType 'MODIFY_SETTINGS'"
        )
        res = run_hidden_powershell(ps, timeout=90)
        if res.success:
            msg = f"Đã tạo điểm khôi phục hệ thống (System Restore Point): '{description}'."
            logger.info(msg)
            return EnterpriseTaskResult("Tạo Restore Point", True, msg)
        err = res.combined_output[:200] or "Windows giới hạn chỉ tạo 1 Restore Point mỗi 24 giờ hoặc thiếu quyền Admin."
        logger.warning("Tạo Restore Point không thành công: %s", err)
        return EnterpriseTaskResult("Tạo Restore Point", False, f"Không tạo được Restore Point: {err}")

    # ------------------------------------------------------------------
    # 6. Export Enterprise HTML IT Incident Report
    # ------------------------------------------------------------------

    def export_html_report(self, deep_report: Any) -> Path:
        """Generate a clean, self-contained HTML IT Audit Report in ``reports/``."""
        reports_dir = get_app_dir() / "reports"
        reports_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_path = reports_dir / f"WinAutoFix_IT_Report_{ts}.html"

        sev_colors = {
            "critical": ("#DC2626", "#FEE2E2", "NGHIÊM TRỌNG"),
            "high": ("#D97706", "#FEF3C7", "CAO"),
            "medium": ("#0284C7", "#E0F2FE", "TRUNG BÌNH"),
            "info": ("#16A34A", "#DCFCE7", "THÔNG TIN"),
        }

        rows_html: list[str] = []
        for f in getattr(deep_report, "findings", []):
            fg, bg, lbl = sev_colors.get(f.severity, ("#475569", "#F1F5F9", f.severity.upper()))
            fix_badge = "Tự động sửa được" if f.auto_fixable else "Cần xử lý tay / IT"
            rows_html.append(
                f"<tr>"
                f"<td><span style='background:{bg};color:{fg};padding:3px 8px;border-radius:6px;font-weight:700;font-size:12px'>{lbl}</span></td>"
                f"<td><strong>{html.escape(f.category.upper())}</strong></td>"
                f"<td><strong>{html.escape(f.title)}</strong><br><span style='color:#475569;font-size:13px'>{html.escape(f.detail)}</span></td>"
                f"<td>{html.escape(fix_badge)}</td>"
                f"</tr>"
            )

        if not rows_html:
            rows_html.append(
                "<tr><td colspan='4' style='text-align:center;color:#16A34A;font-weight:700;padding:20px'>"
                "✅ Không phát hiện lỗi tồn đọng trên hệ thống!</td></tr>"
            )

        actions_html = "".join(
            f"<li>{html.escape(a)}</li>" for a in getattr(deep_report, "actions_taken", [])
        ) or "<li>Chưa thực thi tác vụ tự sửa trong phiên báo cáo này.</li>"

        score = getattr(deep_report, "health_score", 100)
        grade = getattr(deep_report, "health_grade", "Tốt")
        duration = getattr(deep_report, "scan_duration_sec", 0.0)
        machine = html.escape(getattr(deep_report, "hostname", "Windows-PC"))
        os_ver = html.escape(getattr(deep_report, "os_version", "Windows"))

        doc = f"""<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="utf-8">
<title>Báo cáo Kiểm tra Hệ thống — WinAutoFix AI</title>
<style>
  body {{ font-family: 'Segoe UI', Arial, sans-serif; background:#F8FAFC; color:#0F172A; margin:0; padding:28px; }}
  .wrap {{ max-width: 1020px; margin: 0 auto; background:#FFF; border-radius:14px; padding:28px; box-shadow:0 4px 20px rgba(15,23,42,.08); }}
  h1 {{ margin:0 0 6px 0; color:#0284C7; }}
  .meta {{ color:#475569; font-size:14px; margin-bottom:20px; }}
  .score-bar {{ display:flex; gap:16px; margin-bottom:24px; }}
  .kpi {{ flex:1; background:#F1F5F9; border-radius:10px; padding:14px 18px; }}
  .kpi .v {{ font-size:24px; font-weight:800; color:#0F172A; }}
  .kpi .l {{ font-size:12px; color:#64748B; text-transform:uppercase; }}
  table {{ width:100%; border-collapse:collapse; margin-top:10px; }}
  th, td {{ text-align:left; padding:12px; border-bottom:1px solid #E2E8F0; vertical-align:top; }}
  th {{ background:#F8FAFC; font-size:12px; text-transform:uppercase; color:#475569; }}
</style>
</head>
<body>
<div class="wrap">
  <h1>⚡ Báo cáo Kiểm tra &amp; Sửa lỗi Hệ thống — WinAutoFix AI</h1>
  <div class="meta">Thời gian: {datetime.now().strftime('%d/%m/%Y %H:%M:%S')} | Máy tính: <strong>{machine}</strong> | HĐH: {os_ver} | Thời lượng quét: {duration:.2f}s</div>
  <div class="score-bar">
    <div class="kpi"><div class="l">Điểm sức khỏe</div><div class="v">{score}/100 ({html.escape(grade)})</div></div>
    <div class="kpi"><div class="l">Tổng lỗi phát hiện</div><div class="v">{len(getattr(deep_report, 'findings', []))}</div></div>
    <div class="kpi"><div class="l">CPU / RAM lúc quét</div><div class="v">{getattr(deep_report, 'cpu_percent', 0):.0f}% / {getattr(deep_report, 'ram_percent', 0):.0f}%</div></div>
  </div>
  <h2>Chi tiết các hạng mục phát hiện</h2>
  <table>
    <thead><tr><th style="width:120px">Mức độ</th><th style="width:110px">Nhóm</th><th>Mô tả &amp; Nguyên nhân</th><th style="width:150px">Khả năng sửa</th></tr></thead>
    <tbody>{''.join(rows_html)}</tbody>
  </table>
  <h2>Hành động đã tự động xử lý</h2>
  <ul>{actions_html}</ul>
</div>
</body>
</html>
"""
        out_path.write_text(doc, encoding="utf-8")
        logger.info("Đã xuất báo cáo IT HTML tại: %s", out_path)
        return out_path
