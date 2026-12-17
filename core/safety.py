"""Safety Guardrails Engine for WinAutoFix AI.

Classifies every shell/PowerShell command into 3 strict security tiers:
1. ``BLOCKED``: Hard-blocked destructive or obfuscated commands (never executed).
2. ``SAFE_AUTO``: Whitelisted safe remediation commands (can run immediately).
3. ``REQUIRES_CONFIRMATION``: Medium-risk commands requiring a 2-step user confirmation dialog.

Every compound command (chained via ``&&``, ``||``, ``;``, ``|`` or newlines) is split and
evaluated segment-by-segment; the highest risk level among all segments wins.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum
from typing import Callable

from core.logger import get_logger
from core.system_utils import CommandResult, run_hidden_auto

logger = get_logger("Safety")


class SafetyLevel(str, Enum):
    SAFE_AUTO = "safe_auto"
    REQUIRES_CONFIRMATION = "requires_confirmation"
    BLOCKED = "blocked"


@dataclass
class SafetyVerdict:
    command: str
    level: SafetyLevel
    reason: str


# ---------------------------------------------------------------------------
# Tier 1: Hard-Blocked Patterns (Absolute Prohibition)
# ---------------------------------------------------------------------------

_BLOCKED_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bformat(\.com|\.exe)?\b\s+[a-z]:", re.I), "Chặn lệnh định dạng ổ đĩa (format)."),
    (re.compile(r"\bformat-volume\b", re.I), "Chặn lệnh Format-Volume xóa sạch phân vùng."),
    (re.compile(r"\bclear-disk\b", re.I), "Chặn lệnh Clear-Disk xóa phân vùng ổ cứng."),
    (re.compile(r"\bdiskpart\b", re.I), "Chặn công cụ phân vùng ổ đĩa diskpart."),
    (re.compile(r"\bbcdedit\b", re.I), "Chặn chỉnh sửa cấu hình khởi động hệ thống (bcdedit)."),
    (re.compile(r"\bbootrec\b", re.I), "Chặn chỉnh sửa Master Boot Record (bootrec)."),
    (re.compile(r"\bvssadmin\s+delete\b", re.I), "Chặn xóa bản sao lưu Shadow Copy (vssadmin delete)."),
    (re.compile(r"\bwbadmin\s+delete\b", re.I), "Chặn xóa bản sao lưu hệ thống (wbadmin delete)."),
    (re.compile(r"\bcipher\s+/w\b", re.I), "Chặn ghi đè xóa vĩnh viễn dữ liệu (cipher /w)."),
    (re.compile(r"\breg(\.exe)?\s+delete\s+[\"']?(hklm|hkey_local_machine)\\(system|sam|security|software\\microsoft\\windows nt)", re.I),
     "Chặn xóa nhánh Registry lõi của Windows."),
    (re.compile(r"\b(remove-item|rm|del|erase|rd|rmdir)\b.*\b[a-z]:\\($|\*|\s|windows($|\s|\*)|users($|\s|\*)|program files)", re.I),
     "Chặn xóa đệ quy ổ đĩa hoặc thư mục hệ thống quan trọng."),
    (re.compile(r"\b(remove-item|del|rd|rmdir)\b.*(/s|-recurse|-r).*\bc:\\(\s|$|\*|\")", re.I),
     "Chặn lệnh xóa đệ quy từ thư mục gốc C:\\."),
    (re.compile(r"\btakeown\b.*\bc:\\windows\b", re.I), "Chặn chiếm quyền sở hữu thư mục Windows."),
    (re.compile(r"\bicacls\b.*\bc:\\\b.*(/deny|/remove)", re.I), "Chặn thu hồi quyền truy cập hệ thống."),
    (re.compile(r"\b(iex|invoke-expression)\b", re.I), "Chặn thực thi mã động không kiểm soát (Invoke-Expression)."),
    (re.compile(r"-(enc|encodedcommand)\b", re.I), "Chặn lệnh PowerShell mã hóa Base64."),
    (re.compile(r"\b(downloadstring|downloadfile|invoke-webrequest|curl|wget|certutil\s+-urlcache)\b", re.I),
     "Chặn tải và chạy mã từ internet ngoài kiểm soát."),
    (re.compile(r"\bnet\s+user\b.*(/add|/delete)", re.I), "Chặn tạo hoặc xóa tài khoản người dùng Windows."),
    (re.compile(r"\badd-localgroupmember\b|\bnew-localuser\b", re.I), "Chặn thay đổi nhóm quản trị/người dùng."),
    (re.compile(r"\bset-mppreference\b.*disable", re.I), "Chặn tắt Windows Defender."),
    (re.compile(r"\bshutdown\b.*/p\b", re.I), "Chặn tắt nguồn máy tính đột ngột."),
]


# ---------------------------------------------------------------------------
# Tier 2: Safe Auto-Executable Patterns (Whitelisted Remediation Actions)
# ---------------------------------------------------------------------------

_SAFE_SERVICES = (
    r"spooler|dnscache|dhcp|wlansvc|lanmanworkstation|lanmanserver|audiosrv|audioendpointbuilder|"
    r"wuauserv|bits|cryptsvc|themes|uxsms|timebroker|w32time|nlasvc|netman|fdphost|fdrespub|"
    r"msiserver|clicktorunsvc|mpssvc"
)

_SAFE_AUTO_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # Safe Windows service restarts / queries
    (re.compile(rf"^(restart-service|start-service|stop-service|get-service)\s+(-name\s+)?['\"]?({_SAFE_SERVICES})['\"]?(\s+-force)?$", re.I),
     "Quản lý dịch vụ hệ thống an toàn."),
    (re.compile(rf"^net\s+(start|stop)\s+['\"]?({_SAFE_SERVICES})['\"]?$", re.I),
     "Khởi động lại dịch vụ Windows an toàn."),
    (re.compile(rf"^sc(\.exe)?\s+(query|start|stop)\s+['\"]?({_SAFE_SERVICES})['\"]?$", re.I),
     "Kiểm tra/điều khiển dịch vụ an toàn."),

    # Network & DNS reset / diagnostics
    (re.compile(r"^ipconfig(\.exe)?\s+/(flushdns|registerdns|release|renew|displaydns|all)$", re.I),
     "Làm mới cấu hình mạng và bộ nhớ đệm DNS."),
    (re.compile(r"^netsh(\.exe)?\s+winsock\s+reset$", re.I), "Reset Winsock mạng."),
    (re.compile(r"^netsh(\.exe)?\s+int\s+ip\s+reset(\s+\S+)?$", re.I), "Reset ngăn xếp TCP/IP."),
    (re.compile(r"^netsh(\.exe)?\s+interface\s+(ip|ipv4|ipv6)\s+delete\s+arpcache$", re.I), "Xóa bộ nhớ đệm ARP."),
    (re.compile(r"^clear-dnsclientcache$", re.I), "Xóa DNS Client Cache."),
    (re.compile(r"^restart-netadapter\s+-name\s+['\"][^'\"`$;|&]+['\"](\s+-confirm:\$false)?$", re.I),
     "Khởi động lại card mạng."),

    # Enterprise Time, Installer, Driver rescan & Unblock-File (Office Protected View fix)
    (re.compile(r"^w32tm(\.exe)?\s+/resync(\s+/force)?$", re.I), "Đồng bộ đồng hồ thời gian Windows."),
    (re.compile(r"^pnputil(\.exe)?\s+/scan-devices$", re.I), "Quét làm mới phần cứng Plug-and-Play."),
    (re.compile(r"^msiexec(\.exe)?\s+/regserver$", re.I), "Đăng ký lại dịch vụ Windows Installer."),
    (re.compile(r"^unblock-file\s+-(literal)?path\s+['\"][^'\"`$;|&]+['\"](\s+-erroraction\s+\w+)?$", re.I),
     "Gỡ bỏ cờ chặn Internet (Zone.Identifier) cho tệp Office/tài liệu."),

    # Printer & Spooler cleanup
    (re.compile(r"^remove-item\s+(-path\s+)?['\"]?c:\\windows\\system32\\spool\\printers\\\*['\"]?(\s+-(force|erroraction\s+\w+))*$", re.I),
     "Xóa file lệnh in kẹt trong thư mục Spooler."),
    (re.compile(r"^del\s+(/[fq]\s+)*['\"]?c:\\windows\\system32\\spool\\printers\\\*['\"]?$", re.I),
     "Xóa file lệnh in kẹt trong Spooler."),
    (re.compile(r"^(get-printer|get-printjob|get-printerport)(\s+.*)?$", re.I),
     "Kiểm tra trạng thái máy in và hàng đợi in."),
    (re.compile(r"^(resume-printjob|remove-printjob)\b[^;&|`$]*$", re.I),
     "Xử lý hàng đợi lệnh in."),
    (re.compile(r"^set-printer\s+-name\s+['\"][^'\"`$;|&]+['\"]\s+-(published|shared|keepprintedjobs)\b[^;&|`$]*$", re.I),
     "Cập nhật trạng thái máy in."),

    # Temp folders cleanup (strictly limited to Temp paths)
    (re.compile(r"^remove-item\s+(-path\s+)?['\"]?(c:\\windows\\temp\\\*|\$env:temp\\\*|%temp%\\\*)['\"]?(\s+-(force|recurse|erroraction\s+\w+))*$", re.I),
     "Dọn dẹp tệp tin tạm an toàn."),

    # Built-in Windows system integrity repair
    (re.compile(r"^sfc(\.exe)?\s+/scannow$", re.I), "Kiểm tra và sửa lỗi tệp hệ thống (SFC)."),
    (re.compile(r"^dism(\.exe)?\s+/online\s+/cleanup-image\s+/(checkhealth|scanhealth|restorehealth)$", re.I),
     "Khôi phục ảnh hệ thống Windows (DISM)."),
    (re.compile(r"^gpupdate(\.exe)?(\s+/force)?$", re.I), "Cập nhật chính sách hệ thống."),

    # Explorer restart (for frozen taskbar)
    (re.compile(r"^taskkill(\.exe)?\s+/f\s+/im\s+explorer\.exe$", re.I), "Dừng Windows Explorer bị treo."),
    (re.compile(r"^stop-process\s+-name\s+['\"]?explorer['\"]?(\s+-force)?$", re.I), "Dừng Windows Explorer bị treo."),
    (re.compile(r"^(start|start-process)\s+['\"]?explorer(\.exe)?['\"]?$", re.I), "Khởi động lại Windows Explorer."),

    # Read-only diagnostics
    (re.compile(r"^(get-winevent|get-eventlog|get-process|get-ciminstance|get-netadapter|test-netconnection|ping)\b[^;&|`$]*$", re.I),
     "Lệnh kiểm tra thông tin hệ thống (chỉ đọc)."),
]


# ---------------------------------------------------------------------------
# Tier 3 Indicators: Explicit Reasons for 2-Step Confirmation
# ---------------------------------------------------------------------------

_CONFIRM_REASONS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\b(reg(\.exe)?|set-itemproperty|new-itemproperty|remove-itemproperty|regedit)\b", re.I),
     "Lệnh có thay đổi Registry của Windows."),
    (re.compile(r"\b(remove-item|del|erase|rd|rmdir)\b", re.I),
     "Lệnh xóa tệp tin nằm ngoài thư mục tạm/Spooler được phép tự động."),
    (re.compile(r"\b(stop-process|taskkill)\b", re.I),
     "Lệnh buộc đóng một tiến trình ứng dụng đang chạy."),
    (re.compile(r"\b(netsh\s+advfirewall|set-netfirewall|new-netfirewallrule)\b", re.I),
     "Lệnh thay đổi cấu hình Tường lửa Windows."),
    (re.compile(r"\b(chkdsk|shutdown|restart-computer)\b", re.I),
     "Lệnh có thể khởi động lại máy tính hoặc kiểm tra ổ đĩa khi reboot."),
    (re.compile(r"\b(pnputil|disable-pnpdevice|enable-pnpdevice|uninstall-package)\b", re.I),
     "Lệnh can thiệp vào trình điều khiển (Driver) hoặc gói phần mềm."),
]


def _split_compound_command(command: str) -> list[str]:
    """Split a command string on unquoted chaining operators (&&, ||, ;, newline)."""
    segments: list[str] = []
    buf: list[str] = []
    in_single = False
    in_double = False
    i = 0
    n = len(command)

    while i < n:
        ch = command[i]
        if ch == "'" and not in_double:
            in_single = not in_single
            buf.append(ch)
            i += 1
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
            buf.append(ch)
            i += 1
            continue

        if not in_single and not in_double:
            if ch in (";", "\n", "\r"):
                seg = "".join(buf).strip()
                if seg:
                    segments.append(seg)
                buf = []
                i += 1
                continue
            if i + 1 < n and command[i : i + 2] in ("&&", "||"):
                seg = "".join(buf).strip()
                if seg:
                    segments.append(seg)
                buf = []
                i += 2
                continue

        buf.append(ch)
        i += 1

    tail = "".join(buf).strip()
    if tail:
        segments.append(tail)
    return segments


class SafetyGuard:
    """Evaluates and safely executes commands with audit logging and 2-step confirmation."""

    @classmethod
    def evaluate(cls, command: str) -> SafetyVerdict:
        """Classify a full command string into SAFE_AUTO, REQUIRES_CONFIRMATION, or BLOCKED."""
        cleaned = (command or "").strip()
        if not cleaned:
            return SafetyVerdict(cleaned, SafetyLevel.BLOCKED, "Lệnh rỗng không hợp lệ.")

        # 1. Check entire command string against hard-blocked patterns first
        for pattern, reason in _BLOCKED_PATTERNS:
            if pattern.search(cleaned):
                return SafetyVerdict(cleaned, SafetyLevel.BLOCKED, reason)

        # 2. Split compound commands and evaluate every single segment
        segments = _split_compound_command(cleaned)
        if not segments:
            return SafetyVerdict(cleaned, SafetyLevel.BLOCKED, "Không phân tích được lệnh.")

        all_safe = True
        confirm_reasons: list[str] = []

        for seg in segments:
            # Re-check each segment against blocked patterns
            for pattern, reason in _BLOCKED_PATTERNS:
                if pattern.search(seg):
                    return SafetyVerdict(cleaned, SafetyLevel.BLOCKED, reason)

            # Subshell substitution or piping into destructive commands requires confirmation
            if "$(" in seg or "`" in seg:
                all_safe = False
                confirm_reasons.append("Lệnh chứa biểu thức thực thi lồng nhau.")
                continue

            matched_safe = any(pat.match(seg) for pat, _ in _SAFE_AUTO_PATTERNS)
            if not matched_safe:
                all_safe = False
                reason_found = None
                for pat, reason in _CONFIRM_REASONS:
                    if pat.search(seg):
                        reason_found = reason
                        break
                confirm_reasons.append(
                    reason_found
                    or "Lệnh nằm ngoài danh sách tự động an toàn, cần người dùng xác nhận."
                )

        if all_safe:
            return SafetyVerdict(
                cleaned,
                SafetyLevel.SAFE_AUTO,
                "Lệnh thuộc nhóm an toàn (cho phép tự động thực thi).",
            )

        unique_reasons = "; ".join(dict.fromkeys(confirm_reasons))
        return SafetyVerdict(cleaned, SafetyLevel.REQUIRES_CONFIRMATION, unique_reasons)

    @classmethod
    def execute_command(
        cls,
        command: str,
        confirm_callback: Callable[[str, str], bool] | None = None,
        timeout: int = 120,
    ) -> tuple[SafetyVerdict, CommandResult | None, bool]:
        """Evaluate and optionally execute a command according to Safety Guardrails.

        Returns ``(verdict, command_result_or_none, was_executed)``.
        """
        verdict = cls.evaluate(command)

        if verdict.level == SafetyLevel.BLOCKED:
            logger.warning("[SAFETY BLOCKED] Từ chối lệnh nguy hiểm: '%s' | Lý do: %s", command, verdict.reason)
            return verdict, None, False

        if verdict.level == SafetyLevel.REQUIRES_CONFIRMATION:
            logger.info("[SAFETY CONFIRM] Yêu cầu xác nhận 2 bước cho lệnh: '%s' | Lý do: %s", command, verdict.reason)
            if confirm_callback is None:
                logger.warning("[SAFETY SKIPPED] Không có hộp thoại xác nhận, bỏ qua lệnh: '%s'", command)
                return verdict, None, False
            approved = bool(confirm_callback(command, verdict.reason))
            if not approved:
                logger.info("[SAFETY DENIED] Người dùng từ chối chạy lệnh: '%s'", command)
                return verdict, None, False
            logger.info("[SAFETY APPROVED] Người dùng đã xác nhận 2 bước cho lệnh: '%s'", command)

        logger.info("[EXEC] Thực thi lệnh (%s): %s", verdict.level.value, command)
        result = run_hidden_auto(command, timeout=timeout)
        if result.success:
            logger.info("[EXEC OK] Lệnh hoàn tất thành công: %s", command)
        else:
            logger.warning(
                "[EXEC WARN] Lệnh kết thúc với mã %s: %s | Chi tiết: %s",
                result.returncode,
                command,
                result.combined_output[:300],
            )
        return verdict, result, True
