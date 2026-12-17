"""Enterprise Microsoft Office & Document Repair Doctor (Excel, Word, PowerPoint, Outlook).

Handles:
- Deep structural inspection & safe auto-repair of .xlsx/.xlsm/.docx/.docm/.pptx files
  (Zone.Identifier unblock, illegal XML control-char sanitization, broken calcChain.xml removal,
  clean OOXML repacking, automatic backup, and emergency text rescue).
- Zombie/hung Office background process cleanup (EXCEL.EXE, WINWORD.EXE, POWERPNT.EXE, OUTLOOK.EXE).
- Stale lock file (~$*.xlsx, ~$*.docx, ~$*.pptx) detection & cleanup.
- Corrupted Office File Cache / Outlook RoamCache cleanup.
- Office Resiliency\\DisabledItems (crashed COM add-ins) inspection & recovery.
- Microsoft Office Click-to-Run service check & official Quick Repair trigger.
"""

from __future__ import annotations

import os
import re
import shutil
import sys
import time
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from core.logger import get_logger
from core.system_utils import run_hidden_powershell

logger = get_logger("OfficeDoctor")

ProgressCallback = Callable[[int, str], None]

OFFICE_PROCESS_NAMES = ("excel.exe", "winword.exe", "powerpnt.exe", "outlook.exe")
OOXML_EXTENSIONS = {".xlsx", ".xlsm", ".docx", ".docm", ".pptx", ".pptm"}
LEGACY_OFFICE_EXTENSIONS = {".xls", ".doc", ".ppt"}

# Illegal XML 1.0 control characters that frequently cause Excel/Word "file is corrupt" errors
_ILLEGAL_XML_CHARS_RE = re.compile(r"[\x00-\x08\x0B\x0C\x0E-\x1F\uFFFE\uFFFF]")


@dataclass
class OfficeFileReport:
    file_path: str
    file_type: str
    is_healthy: bool
    issues: list[str] = field(default_factory=list)
    actions_taken: list[str] = field(default_factory=list)
    backup_path: str = ""
    repaired_path: str = ""
    rescued_text_path: str = ""
    summary: str = ""


@dataclass
class OfficeSuiteReport:
    success: bool
    summary: str
    issues_found: list[str] = field(default_factory=list)
    actions_taken: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def _has_zone_identifier(path: Path) -> bool:
    """Detect Windows Mark-of-the-Web (Zone.Identifier ADS) that breaks Protected View in Excel/Word."""
    if sys.platform != "win32":
        return False
    ads_path = f"{path}:Zone.Identifier"
    return os.path.exists(ads_path)


def _remove_zone_identifier(path: Path) -> bool:
    """Remove Zone.Identifier NTFS Alternate Data Stream cleanly."""
    if sys.platform != "win32":
        return False
    ads_path = f"{path}:Zone.Identifier"
    try:
        if os.path.exists(ads_path):
            os.remove(ads_path)
            return True
    except OSError:
        safe = str(path).replace("'", "''")
        res = run_hidden_powershell(f"Unblock-File -LiteralPath '{safe}' -ErrorAction SilentlyContinue")
        return res.success
    return False


def _detect_magic_format(path: Path) -> str:
    try:
        with path.open("rb") as fh:
            head = fh.read(8)
    except OSError:
        return "unreadable"
    if head.startswith(b"PK\x03\x04"):
        return "ooxml_zip"
    if head.startswith(b"\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1"):
        return "ole2_legacy"
    if head.lstrip().startswith((b"<html", b"<!DOCTYPE", b"<?xml")):
        return "xml_or_html_renamed"
    return "unknown"


class OfficeDoctor:
    """Comprehensive Microsoft Office & Excel/Word/PowerPoint/Outlook troubleshooting engine."""

    # ------------------------------------------------------------------
    # 1. Inspect & Repair Individual Excel / Word / PowerPoint Files
    # ------------------------------------------------------------------

    def inspect_office_file(self, file_path: str | Path) -> OfficeFileReport:
        """Deeply inspect an Excel/Word/PowerPoint file without modifying it."""
        path = Path(file_path)
        ext = path.suffix.lower()
        report = OfficeFileReport(file_path=str(path), file_type=ext or "unknown", is_healthy=True)

        if not path.exists() or not path.is_file():
            report.is_healthy = False
            report.issues.append("Tệp tin không tồn tại hoặc đường dẫn không hợp lệ.")
            report.summary = report.issues[0]
            return report

        size = path.stat().st_size
        if size == 0:
            report.is_healthy = False
            report.issues.append("Tệp tin rỗng (0 byte) — dữ liệu đã bị mất hoặc lưu dở dang khi mất điện.")
            report.summary = report.issues[0]
            return report

        if _has_zone_identifier(path):
            report.is_healthy = False
            report.issues.append(
                "Tệp đang bị Windows gắn cờ chặn nguồn Internet (Zone.Identifier / Mark-of-the-Web) — "
                "nguyên nhân phổ biến khiến Excel/Word báo lỗi hoặc treo ở chế độ Protected View."
            )

        magic = _detect_magic_format(path)
        if ext in OOXML_EXTENSIONS:
            if magic == "ole2_legacy":
                report.is_healthy = False
                report.issues.append(
                    f"Sai định dạng đuôi tệp: Tệp có đuôi '{ext}' nhưng cấu trúc thực tế là định dạng cũ (.xls/.doc) "
                    "hoặc tệp được mã hóa mật khẩu."
                )
            elif magic == "xml_or_html_renamed":
                report.is_healthy = False
                report.issues.append(
                    f"Tệp '{ext}' thực chất là tệp HTML/XML xuất từ phần mềm kế toán/ERP rồi đổi đuôi — "
                    "Excel mới thường cảnh báo hỏng định dạng khi mở trực tiếp."
                )
            elif magic != "ooxml_zip":
                report.is_healthy = False
                report.issues.append("Phần đầu tệp (ZIP header) bị hỏng nặng, không đúng chuẩn OOXML.")
            else:
                self._inspect_ooxml_zip(path, ext, report)
        elif ext in LEGACY_OFFICE_EXTENSIONS:
            if magic == "ooxml_zip":
                report.is_healthy = False
                report.issues.append(
                    f"Tệp mang đuôi cũ '{ext}' nhưng cấu trúc bên trong là định dạng mới (.xlsx/.docx)."
                )
            elif magic not in ("ole2_legacy", "xml_or_html_renamed"):
                report.is_healthy = False
                report.issues.append("Header định dạng Office cũ (OLE2) bị hỏng.")

        report.summary = (
            f"Tệp '{path.name}' có cấu trúc bình thường, không phát hiện hỏng hóc."
            if report.is_healthy
            else f"Phát hiện {len(report.issues)} lỗi cấu trúc/chặn bảo mật trên tệp '{path.name}'."
        )
        return report

    def _inspect_ooxml_zip(self, path: Path, ext: str, report: OfficeFileReport) -> None:
        try:
            with zipfile.ZipFile(path, "r") as zf:
                bad_member = zf.testzip()
                if bad_member:
                    report.is_healthy = False
                    report.issues.append(f"Lỗi kiểm tra CRC nén ZIP tại thành phần: {bad_member}")

                names = set(zf.namelist())
                if "[Content_Types].xml" not in names:
                    report.is_healthy = False
                    report.issues.append("Thiếu thành phần lõi '[Content_Types].xml' của tệp Office.")

                if ext in (".xlsx", ".xlsm") and "xl/workbook.xml" not in names:
                    report.is_healthy = False
                    report.issues.append("Thiếu 'xl/workbook.xml' (cấu trúc sổ tính Excel bị thiếu).")
                elif ext in (".docx", ".docm") and "word/document.xml" not in names:
                    report.is_healthy = False
                    report.issues.append("Thiếu 'word/document.xml' (nội dung văn bản Word bị thiếu).")
                elif ext in (".pptx", ".pptm") and "ppt/presentation.xml" not in names:
                    report.is_healthy = False
                    report.issues.append("Thiếu 'ppt/presentation.xml' (cấu trúc bài trình chiếu bị thiếu).")

                # Inspect XML integrity & known Excel bloat/corruption causes
                for info in zf.infolist():
                    lname = info.filename.lower()
                    if lname == "xl/calcchain.xml":
                        # Inspect calcChain specifically
                        try:
                            raw = zf.read(info.filename).decode("utf-8", errors="strict")
                            ET.fromstring(raw)
                        except Exception:
                            report.is_healthy = False
                            report.issues.append(
                                "Thành phần 'xl/calcChain.xml' bị hỏng (nguyên nhân hàng đầu làm Excel báo lỗi khi mở)."
                            )
                    if lname == "xl/styles.xml" and info.file_size > 5 * 1024 * 1024:
                        report.is_healthy = False
                        report.issues.append(
                            f"Tệp định dạng 'xl/styles.xml' phình to bất thường ({info.file_size / (1024*1024):.1f} MB) "
                            "— làm Excel mở cực chậm hoặc treo trắng."
                        )

                    if lname.endswith((".xml", ".rels")) and info.file_size < 20 * 1024 * 1024:
                        try:
                            raw_bytes = zf.read(info.filename)
                            text = raw_bytes.decode("utf-8", errors="replace")
                            if _ILLEGAL_XML_CHARS_RE.search(text):
                                report.is_healthy = False
                                report.issues.append(
                                    f"Chứa ký tự điều khiển XML không hợp lệ trong '{info.filename}'."
                                )
                            ET.fromstring(text.encode("utf-8"))
                        except ET.ParseError as exc:
                            report.is_healthy = False
                            report.issues.append(f"Lỗi cú pháp XML trong '{info.filename}': {exc}")
                        except Exception:
                            pass
        except zipfile.BadZipFile:
            report.is_healthy = False
            report.issues.append("Tệp OOXML không mở được dưới dạng gói nén ZIP (BadZipFile — tệp bị cắt cụt hoặc hỏng).")
        except Exception as exc:
            report.is_healthy = False
            report.issues.append(f"Không thể đọc tệp: {exc}")

    def repair_office_file(
        self,
        file_path: str | Path,
        progress_cb: ProgressCallback | None = None,
    ) -> OfficeFileReport:
        """Safely back up and auto-repair a corrupted or blocked Excel/Word/PowerPoint file."""
        path = Path(file_path)
        logger.info("=== Bắt đầu kiểm tra & sửa tệp Office: %s ===", path)

        if progress_cb:
            progress_cb(15, f"Đang kiểm tra cấu trúc tệp '{path.name}'...")
        report = self.inspect_office_file(path)

        if not path.exists() or path.stat().st_size == 0:
            return report

        # Step 1: Always create an untouched timestamped backup first
        if progress_cb:
            progress_cb(30, "Đang tạo bản sao lưu an toàn trước khi sửa...")
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        backup_path = path.with_name(f"{path.stem}.backup_{ts}{path.suffix}")
        try:
            shutil.copy2(path, backup_path)
            report.backup_path = str(backup_path)
            report.actions_taken.append(f"Đã tạo bản sao lưu gốc tại: {backup_path.name}")
        except OSError as exc:
            report.actions_taken.append(f"Cảnh báo: Không tạo được bản sao lưu ({exc}).")

        # Step 2: Unblock Zone.Identifier on original file
        if _has_zone_identifier(path):
            if progress_cb:
                progress_cb(45, "Đang gỡ bỏ chặn bảo mật Zone.Identifier (Protected View)...")
            if _remove_zone_identifier(path):
                report.actions_taken.append("Đã gỡ bỏ cờ chặn Internet (Zone.Identifier) trên tệp gốc.")

        ext = path.suffix.lower()
        magic = _detect_magic_format(path)

        # Step 3: Repair OOXML ZIP container if applicable
        if ext in OOXML_EXTENSIONS and magic == "ooxml_zip":
            if progress_cb:
                progress_cb(65, "Đang làm sạch XML lỗi, xóa calcChain hỏng và đóng gói lại tệp...")
            repaired_path = path.with_name(f"{path.stem}_repaired{path.suffix}")
            rescued_texts: list[str] = []
            xml_fixed_count = 0
            removed_calc_chain = False
            unparseable_parts: list[str] = []

            try:
                with zipfile.ZipFile(path, "r") as zin, zipfile.ZipFile(
                    repaired_path, "w", compression=zipfile.ZIP_DEFLATED
                ) as zout:
                    for item in zin.infolist():
                        lname = item.filename.lower()
                        # Remove calcChain.xml so Excel cleanly rebuilds formula graph on open
                        if lname == "xl/calcchain.xml":
                            removed_calc_chain = True
                            continue

                        try:
                            data = zin.read(item.filename)
                        except Exception:
                            unparseable_parts.append(item.filename)
                            continue

                        if lname.endswith((".xml", ".rels")):
                            text = data.decode("utf-8", errors="replace")
                            cleaned = _ILLEGAL_XML_CHARS_RE.sub("", text)
                            # Strip calcChain relationship if we removed calcChain.xml
                            if removed_calc_chain and lname == "[content_types].xml":
                                cleaned = re.sub(
                                    r"<Override[^>]*calcChain\.xml[^>]*/>", "", cleaned, flags=re.I
                                )
                            if cleaned != text:
                                xml_fixed_count += 1

                            try:
                                ET.fromstring(cleaned.encode("utf-8"))
                            except ET.ParseError:
                                unparseable_parts.append(item.filename)
                                # Extract any readable human text for emergency rescue
                                plain = " ".join(re.findall(r">([^<>]{2,})<", cleaned))
                                if plain.strip():
                                    rescued_texts.append(f"=== {item.filename} ===\n{plain[:20000]}")
                            data = cleaned.encode("utf-8")

                        zout.writestr(item.filename, data)

                report.repaired_path = str(repaired_path)
                if removed_calc_chain:
                    report.actions_taken.append(
                        "Đã loại bỏ 'xl/calcChain.xml' để Excel tự tái tạo chuỗi công thức sạch khi mở."
                    )
                if xml_fixed_count > 0:
                    report.actions_taken.append(
                        f"Đã lọc sạch ký tự điều khiển XML lỗi trong {xml_fixed_count} thành phần."
                    )
                report.actions_taken.append(f"Đã xuất tệp đã sửa sạch tại: {repaired_path.name}")

                if rescued_texts:
                    rescue_path = path.with_name(f"{path.stem}_rescued_text.txt")
                    rescue_path.write_text("\n\n".join(rescued_texts), encoding="utf-8")
                    report.rescued_text_path = str(rescue_path)
                    report.actions_taken.append(
                        f"Một số XML hỏng nặng ({', '.join(unparseable_parts[:3])}) — đã trích xuất chữ cứu hộ vào: {rescue_path.name}"
                    )
            except Exception as exc:
                report.actions_taken.append(f"Không thể đóng gói lại tệp OOXML: {exc}")

        if progress_cb:
            progress_cb(100, "Hoàn tất kiểm tra & sửa tệp Office.")

        if report.repaired_path:
            report.is_healthy = True
            report.summary = (
                f"Đã xử lý xong tệp '{path.name}'. Hãy mở thử tệp đã sửa: {Path(report.repaired_path).name} "
                f"(bản gốc đã được sao lưu an toàn)."
            )
        elif report.actions_taken:
            report.summary = f"Đã thực hiện {len(report.actions_taken)} bước xử lý trên '{path.name}'."

        logger.info("Kết quả sửa tệp Office: %s", report.summary)
        return report

    # ------------------------------------------------------------------
    # 2. Zombie Office Process & Stale Lock (~$) Detection / Cleanup
    # ------------------------------------------------------------------

    def find_zombie_office_processes(self) -> list[dict[str, Any]]:
        """Detect Office processes running with no visible window (classic file-lock / hang bug)."""
        zombies: list[dict[str, Any]] = []
        try:
            import psutil

            visible_pids: set[int] = set()
            if sys.platform == "win32":
                try:
                    import win32gui  # type: ignore[import-not-found]
                    import win32process  # type: ignore[import-not-found]

                    def _enum(hwnd: int, _extra: Any) -> bool:
                        if win32gui.IsWindowVisible(hwnd) and win32gui.GetWindowText(hwnd):
                            _, pid = win32process.GetWindowThreadProcessId(hwnd)
                            visible_pids.add(pid)
                        return True

                    win32gui.EnumWindows(_enum, None)
                except Exception:
                    pass

            for proc in psutil.process_iter(["pid", "name", "memory_info", "create_time"]):
                try:
                    name = (proc.info.get("name") or "").lower()
                    if name in OFFICE_PROCESS_NAMES:
                        # Ignore processes younger than 15 seconds (may still be launching)
                        age = time.time() - (proc.info.get("create_time") or time.time())
                        if sys.platform == "win32" and proc.pid not in visible_pids and age > 15:
                            mem_mb = (proc.info["memory_info"].rss / (1024 * 1024)) if proc.info.get("memory_info") else 0
                            zombies.append({
                                "pid": proc.pid,
                                "name": proc.info["name"],
                                "mem_mb": round(mem_mb, 1),
                                "age_min": round(age / 60.0, 1),
                            })
                except (psutil.NoSuchProcess, psutil.AccessDenied):
                    continue
        except Exception:
            pass
        return zombies

    def find_office_disabled_items(self) -> list[str]:
        """Inspect HKCU Office Resiliency\\DisabledItems registry keys (crashed add-ins/documents)."""
        if sys.platform != "win32":
            return []
        found: list[str] = []
        try:
            import winreg  # type: ignore[import-not-found]

            for ver in ("16.0", "15.0"):
                for app in ("Excel", "Word", "PowerPoint", "Outlook"):
                    reg_path = rf"Software\Microsoft\Office\{ver}\{app}\Resiliency\DisabledItems"
                    try:
                        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, reg_path, 0, winreg.KEY_READ) as key:
                            _, num_vals, _ = winreg.QueryInfoKey(key)
                            if num_vals > 0:
                                found.append(f"Office {ver} {app}: có {num_vals} mục bị vô hiệu hóa do lỗi (DisabledItems)")
                    except OSError:
                        continue
        except Exception:
            pass
        return found

    def find_stale_lock_files(self, search_dirs: list[Path] | None = None) -> list[Path]:
        """Find orphaned ~$*.xlsx / ~$*.docx / ~$*.pptx lock files in common user directories."""
        if search_dirs is None:
            home = Path.home()
            search_dirs = [home / "Desktop", home / "Documents", home / "Downloads"]

        locks: list[Path] = []
        for folder in search_dirs:
            if not folder.exists():
                continue
            try:
                for entry in folder.iterdir():
                    if entry.is_file() and entry.name.startswith("~$") and entry.suffix.lower() in (
                        OOXML_EXTENSIONS | LEGACY_OFFICE_EXTENSIONS
                    ):
                        locks.append(entry)
            except OSError:
                continue
        return locks

    def fix_office_suite_health(
        self,
        close_zombie_only: bool = True,
        progress_cb: ProgressCallback | None = None,
    ) -> OfficeSuiteReport:
        """Full Enterprise Office Health Repair (zombie processes, stale locks, cache, ClickToRunSvc)."""
        logger.info("=== Bắt đầu sửa lỗi bộ Microsoft Office toàn diện ===")
        issues: list[str] = []
        actions: list[str] = []
        warnings: list[str] = []

        # 1. Zombie Office processes
        if progress_cb:
            progress_cb(15, "1/5 — Đang kiểm tra tiến trình Excel/Word/Outlook chạy ngầm bị treo...")
        zombies = self.find_zombie_office_processes()
        if zombies:
            import psutil

            for z in zombies:
                issues.append(f"Tiến trình ẩn bị treo: {z['name']} (PID {z['pid']}, {z['mem_mb']} MB)")
                try:
                    psutil.Process(z["pid"]).terminate()
                    actions.append(f"Đã đóng tiến trình ngầm bị kẹt: {z['name']} (PID {z['pid']}).")
                except Exception as exc:
                    warnings.append(f"Không đóng được {z['name']} (PID {z['pid']}): {exc}")
        else:
            actions.append("Không phát hiện tiến trình Excel/Word/Outlook ẩn bị treo.")

        # 2. Check running visible Office before touching lock files
        office_running = False
        try:
            import psutil

            for p in psutil.process_iter(["name"]):
                if (p.info.get("name") or "").lower() in OFFICE_PROCESS_NAMES:
                    office_running = True
                    break
        except Exception:
            pass

        # 3. Clean stale ~$ lock files (only when Office is closed so we never break open documents)
        if progress_cb:
            progress_cb(35, "2/5 — Đang kiểm tra tệp khóa (~$) bị kẹt trong Desktop/Documents/Downloads...")
        locks = self.find_stale_lock_files()
        if locks:
            if office_running and close_zombie_only:
                warnings.append(
                    f"Phát hiện {len(locks)} tệp khóa (~$) nhưng Office đang mở — hãy lưu & đóng Word/Excel rồi chạy lại để xóa sạch."
                )
            else:
                removed = 0
                for lf in locks:
                    try:
                        lf.unlink(missing_ok=True)
                        removed += 1
                    except OSError:
                        pass
                actions.append(f"Đã xóa {removed}/{len(locks)} tệp khóa (~$) bị kẹt gây lỗi 'File is locked for editing'.")
        else:
            actions.append("Không có tệp khóa (~$) tồn đọng.")

        # 4. Clear corrupted Office File Cache & Outlook RoamCache
        if progress_cb:
            progress_cb(58, "3/5 — Đang dọn bộ nhớ đệm Office File Cache & Outlook RoamCache...")
        if sys.platform == "win32":
            local_app = Path(os.environ.get("LOCALAPPDATA", ""))
            cache_dirs = [
                local_app / "Microsoft" / "Office" / "16.0" / "OfficeFileCache",
                local_app / "Microsoft" / "Outlook" / "RoamCache",
            ]
            cleaned_files = 0
            for cdir in cache_dirs:
                if not cdir.exists():
                    continue
                for entry in list(cdir.iterdir()):
                    try:
                        if entry.is_file():
                            entry.unlink(missing_ok=True)
                            cleaned_files += 1
                    except OSError:
                        pass
            actions.append(f"Đã dọn {cleaned_files} tệp bộ nhớ đệm Office/Outlook Cache.")

        # 5. Inspect & reset Office Resiliency\DisabledItems
        if progress_cb:
            progress_cb(78, "4/5 — Đang kiểm tra Add-in / Tài liệu bị vô hiệu hóa trong Office Registry...")
        disabled = self.find_office_disabled_items()
        if disabled:
            issues.extend(disabled)
            try:
                import winreg  # type: ignore[import-not-found]

                cleared_keys = 0
                for ver in ("16.0", "15.0"):
                    for app in ("Excel", "Word", "PowerPoint", "Outlook"):
                        reg_path = rf"Software\Microsoft\Office\{ver}\{app}\Resiliency\DisabledItems"
                        try:
                            with winreg.OpenKey(
                                winreg.HKEY_CURRENT_USER, reg_path, 0, winreg.KEY_ALL_ACCESS
                            ) as key:
                                while True:
                                    try:
                                        val_name, _, _ = winreg.EnumValue(key, 0)
                                        winreg.DeleteValue(key, val_name)
                                        cleared_keys += 1
                                    except OSError:
                                        break
                        except OSError:
                            continue
                actions.append(f"Đã đặt lại {cleared_keys} mục bị khóa trong Office DisabledItems (giúp Word/Excel/Add-in chạy lại bình thường).")
            except Exception as exc:
                warnings.append(f"Không thể xóa DisabledItems: {exc}")
        else:
            actions.append("Không có mục Add-in/tài liệu bị kẹt trong DisabledItems.")

        # 6. Check Microsoft Office Click-to-Run service
        if progress_cb:
            progress_cb(92, "5/5 — Đang kiểm tra dịch vụ Microsoft Office Click-to-Run...")
        if sys.platform == "win32":
            res = run_hidden_powershell(
                "$s = Get-Service -Name ClickToRunSvc -ErrorAction SilentlyContinue; "
                "if ($s) { if ($s.Status -ne 'Running') { Start-Service ClickToRunSvc -ErrorAction SilentlyContinue }; "
                "(Get-Service ClickToRunSvc).Status.ToString() } else { 'NotInstalled' }",
                timeout=20,
            )
            st = (res.stdout or "").strip()
            if st == "Running":
                actions.append("Dịch vụ Office Click-to-Run (ClickToRunSvc): Đang chạy ổn định.")
            elif st and st != "NotInstalled":
                warnings.append(f"Dịch vụ Office Click-to-Run đang ở trạng thái: {st}.")

        if progress_cb:
            progress_cb(100, "Hoàn tất sửa lỗi bộ Microsoft Office!")

        summary = (
            "Đã kiểm tra và tối ưu sạch sẽ bộ Microsoft Office (Word, Excel, PowerPoint, Outlook)!"
            if not warnings
            else f"Đã xử lý xong các mục an toàn cho Office ({len(warnings)} lưu ý kèm theo)."
        )
        logger.info("Kết quả Office Doctor: %s", summary)
        return OfficeSuiteReport(
            success=len(warnings) == 0,
            summary=summary,
            issues_found=issues,
            actions_taken=actions,
            warnings=warnings,
        )

    def launch_office_quick_repair(self) -> tuple[bool, str]:
        """Launch official Microsoft Office Click-to-Run Quick Repair wizard."""
        if sys.platform != "win32":
            return False, "Trình sửa Office Quick Repair chỉ khả dụng trên Windows."

        candidates = [
            Path(r"C:\Program Files\Common Files\Microsoft Shared\ClickToRun\OfficeClickToRun.exe"),
            Path(r"C:\Program Files (x86)\Common Files\Microsoft Shared\ClickToRun\OfficeClickToRun.exe"),
        ]
        exe = next((p for p in candidates if p.exists()), None)
        if not exe:
            return False, "Không tìm thấy OfficeClickToRun.exe (có thể máy dùng bản Office MSI hoặc chưa cài Office)."

        import subprocess

        try:
            subprocess.Popen([str(exe), "scenario=Repair", "platform=x64", "culture=en-us", "RepairType=QuickRepair"])
            logger.info("Đã mở trình Microsoft Office Quick Repair (%s).", exe)
            return True, "Đã khởi chạy trình sửa chữa chính hãng Microsoft Office Quick Repair!"
        except Exception as exc:
            return False, f"Không thể mở Office Quick Repair: {exc}"
