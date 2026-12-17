"""Module AI Agent: Gemini 2.5 Flash Vision + Context Diagnostics & Safe Automated Remediation."""

from __future__ import annotations

import io
import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable

from core.config_manager import ConfigManager
from core.logger import get_logger
from core.printer_fix import PrinterDoctor, detect_hardware_error_from_text
from core.safety import SafetyGuard, SafetyLevel
from core.system_utils import ActiveWindowInfo, capture_active_window_or_screen

logger = get_logger("AIEngine")

ProgressCallback = Callable[[int, str], None]
ConfirmCallback = Callable[[str, str], bool]

VALID_CATEGORIES = ("software", "hardware", "network", "printer")

SYSTEM_PROMPT = """Bạn là WinAutoFix AI — chuyên gia cấp cao về hệ thống Windows, mạng và sửa lỗi máy in (Senior Windows Systems Engineer).
Nhiệm vụ của bạn: Phân tích ảnh chụp màn hình cửa sổ lỗi kèm ngữ cảnh hệ thống (tên tiến trình đang mở, 5 lỗi Event Viewer mới nhất), sau đó chẩn đoán chính xác và đưa ra phương án xử lý an toàn.

QUY TẮC BẮT BUỘC:
1. Trả về DUY NHẤT một đối tượng JSON hợp lệ (không bọc markdown, không giải thích thừa ngoài JSON) với đúng 5 trường:
   - "error_name": string — Tên lỗi ngắn gọn, rõ ràng bằng tiếng Việt có dấu.
   - "category": string — Chỉ chọn đúng 1 trong 4 giá trị: "software", "hardware", "network", "printer".
   - "root_cause": string — Giải thích ngắn gọn, dễ hiểu nguyên nhân gốc rễ bằng tiếng Việt cho người dùng phổ thông.
   - "auto_fix_commands": array of strings — Danh sách các lệnh PowerShell hoặc CMD AN TOÀN trên Windows để khắc phục lỗi.
     * NẾU LÀ LỖI PHẦN CỨNG (ví dụ: Canon LBP2900 Error Code E100 0000 - Laser scanner unit error, kẹt giấy, hết mực, hỏng ổ cứng, lỗi RAM, lỏng cáp, quá nhiệt): BẮT BUỘC để "auto_fix_commands": [] (rỗng) và đặt "category": "hardware" (hoặc "printer" nếu là lỗi phần cứng máy in nhưng vẫn để auto_fix_commands rỗng, hoặc chỉ dùng lệnh dọn hàng đợi in an toàn).
     * CHỈ đề xuất lệnh ngắn gọn, rõ ràng, KHÔNG dùng lệnh nguy hiểm (format, diskpart, bcdedit, xóa C:\\, tải file từ internet, Invoke-Expression).
     * Ưu tiên các lệnh an toàn như: Stop-Service/Start-Service/Restart-Service Spooler, Remove-Item 'C:\\Windows\\System32\\spool\\PRINTERS\\*' -Force, ipconfig /flushdns, netsh winsock reset, netsh int ip reset, sfc /scannow, DISM /Online /Cleanup-Image /RestoreHealth, Restart-NetAdapter.
   - "manual_steps": array of strings — Các bước hướng dẫn thao tác tay cụ thể bằng tiếng Việt (đánh số 1, 2, 3...) nếu người dùng cần thao tác vật lý hoặc kiểm tra thêm.

2. Nếu ảnh chụp màn hình KHÔNG hiển thị lỗi rõ ràng, hãy vẫn phân tích dựa trên Event Viewer và tiến trình đang mở; nếu hệ thống hoàn toàn bình thường, nêu rõ trong "error_name" và để "auto_fix_commands": [].
"""


@dataclass
class CommandExecutionRecord:
    command: str
    safety_level: SafetyLevel
    safety_reason: str
    executed: bool
    success: bool
    output: str


@dataclass
class AIDiagnosisResult:
    error_name: str
    category: str
    root_cause: str
    auto_fix_commands: list[str] = field(default_factory=list)
    manual_steps: list[str] = field(default_factory=list)
    execution_records: list[CommandExecutionRecord] = field(default_factory=list)
    extra_notes: list[str] = field(default_factory=list)
    screenshot_image: Any = None
    window_info: ActiveWindowInfo | None = None
    is_hardware_printer_issue: bool = False
    error_message: str = ""

    @property
    def ok(self) -> bool:
        return not self.error_message


def parse_ai_response(raw_text: str) -> AIDiagnosisResult:
    """Parse and validate JSON returned by Gemini 2.5 Flash."""
    cleaned = (raw_text or "").strip()

    # Strip accidental markdown code fences if present
    fence_match = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.S)
    if fence_match:
        cleaned = fence_match.group(1).strip()
    elif not cleaned.startswith("{"):
        brace_match = re.search(r"\{.*\}", cleaned, re.S)
        if brace_match:
            cleaned = brace_match.group(0).strip()

    data = json.loads(cleaned)
    if not isinstance(data, dict):
        raise ValueError("Phản hồi JSON từ AI không phải là object hợp lệ.")

    error_name = str(data.get("error_name") or "Không xác định được tên lỗi").strip()
    category = str(data.get("category") or "software").strip().lower()
    if category not in VALID_CATEGORIES:
        category = "software"

    root_cause = str(data.get("root_cause") or "Không có mô tả nguyên nhân chi tiết.").strip()

    raw_cmds = data.get("auto_fix_commands") or []
    if isinstance(raw_cmds, str):
        raw_cmds = [raw_cmds] if raw_cmds.strip() else []
    commands = [str(c).strip() for c in raw_cmds if str(c).strip()]

    raw_steps = data.get("manual_steps") or []
    if isinstance(raw_steps, str):
        raw_steps = [raw_steps] if raw_steps.strip() else []
    steps = [str(s).strip() for s in raw_steps if str(s).strip()]

    # Detect hardware printer hints (e.g. Canon E100 0000, paper jam, toner empty)
    combined_desc = f"{error_name} {root_cause}".lower()
    is_hw_printer = (
        (category in ("hardware", "printer"))
        and any(
            kw in combined_desc
            for kw in (
                "e100",
                "laser scanner",
                "kẹt giấy",
                "paper jam",
                "hết mực",
                "toner",
                "hộp mực",
                "cụm sấy",
                "fuser",
                "nắp máy in",
                "phần cứng máy in",
                "lbp2900",
            )
        )
    )
    if category == "hardware":
        commands = []

    return AIDiagnosisResult(
        error_name=error_name,
        category=category,
        root_cause=root_cause,
        auto_fix_commands=commands,
        manual_steps=steps,
        is_hardware_printer_issue=is_hw_printer,
    )


def _prepare_image_bytes(image: Any, max_width: int = 1600) -> bytes:
    """Resize large screenshots while preserving crisp error text, and encode as PNG bytes."""
    from PIL import Image

    img = image
    if img.width > max_width:
        ratio = max_width / float(img.width)
        new_size = (max_width, max(1, int(img.height * ratio)))
        img = img.resize(new_size, Image.Resampling.LANCZOS)

    if img.mode not in ("RGB", "RGBA"):
        img = img.convert("RGB")

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _collect_lightweight_context(win_info: ActiveWindowInfo | None) -> str:
    """Collect active window metadata, top active processes, and 5 latest Event Viewer errors."""
    lines: list[str] = []

    if win_info:
        lines.append(f"- Cửa sổ đang mở (Active Window): {win_info.title or '(Không có tiêu đề)'}")
        lines.append(f"- Tiến trình cửa sổ đang mở: {win_info.process_name or '(Không rõ)'} (PID {win_info.pid})")
        if win_info.dialog_text:
            lines.append(f"- Nội dung chữ đọc được từ hộp thoại: {win_info.dialog_text[:400]}")

    # Lightweight snapshot of top memory/active processes
    proc_names: list[str] = []
    try:
        import psutil

        procs = sorted(
            psutil.process_iter(["name", "memory_percent"]),
            key=lambda p: p.info.get("memory_percent") or 0.0,
            reverse=True,
        )
        for p in procs[:8]:
            name = p.info.get("name")
            mem = p.info.get("memory_percent") or 0.0
            if name:
                proc_names.append(f"{name} ({mem:.1f}% RAM)")
    except Exception:
        pass
    if proc_names:
        lines.append("- Các tiến trình tiêu thụ RAM cao nhất: " + ", ".join(proc_names))

    # 5 most recent Event Viewer errors
    try:
        from core.system_fix import SystemRepair

        repair = SystemRepair()
        events = repair.get_recent_event_errors(minutes=30, max_events=5)
        if events:
            lines.append("- 5 lỗi Event Viewer mới nhất (System & Application):")
            for ev in events:
                lines.append(
                    f"  * [{ev.time_created}] [{ev.log_name}/{ev.level}] "
                    f"{ev.provider} (ID {ev.event_id}): {ev.message[:180]}"
                )
        else:
            lines.append("- Event Viewer: Không có lỗi Error/Critical mới trong 30 phút gần nhất.")
    except Exception as exc:
        lines.append(f"- Event Viewer: Không đọc được ({exc}).")

    return "\n".join(lines)


class AIEngine:
    """Coordinates Gemini 2.5 Flash Vision analysis and safety-guarded execution."""

    def __init__(self, config: ConfigManager) -> None:
        self.config = config

    def test_api_key(self, api_key: str) -> tuple[bool, str]:
        """Verify that a Gemini API key is valid and can reach Gemini 2.5 Flash."""
        key = (api_key or "").strip()
        if not key:
            return False, "Vui lòng nhập Gemini API Key trước khi kiểm tra."
        try:
            from google import genai
            from google.genai import types

            client = genai.Client(api_key=key)
            model_name = self.config.get("gemini_model", "gemini-2.5-flash")
            resp = client.models.generate_content(
                model=model_name,
                contents="Trả lời đúng 1 từ: OK",
                config=types.GenerateContentConfig(temperature=0.0, max_output_tokens=16),
            )
            if resp and (resp.text or "").strip():
                logger.info("Kiểm tra kết nối Gemini API (%s) thành công.", model_name)
                return True, f"Kết nối thành công tới {model_name}!"
            return False, "Gemini phản hồi rỗng. Vui lòng kiểm tra lại API Key."
        except Exception as exc:
            logger.warning("Kiểm tra Gemini API thất bại: %s", exc)
            return False, f"Kết nối thất bại: {exc}"

    def analyze_screen_and_fix(
        self,
        confirm_callback: ConfirmCallback | None = None,
        progress_cb: ProgressCallback | None = None,
        prefer_active_window: bool | None = None,
    ) -> AIDiagnosisResult:
        """Capture active window/screen, diagnose via Gemini 2.5 Flash, and apply safe fixes."""
        logger.info("=== Bắt đầu AI Chụp & Chẩn đoán màn hình ===")

        if prefer_active_window is None:
            prefer_active_window = self.config.get("capture_mode", "active_window") == "active_window"

        # 1. Capture screenshot & active window context
        if progress_cb:
            progress_cb(12, "Đang chụp ảnh cửa sổ lỗi đang mở trên màn hình...")
        try:
            screenshot, win_info = capture_active_window_or_screen(prefer_active_window=prefer_active_window)
        except Exception as exc:
            msg = f"Không thể chụp ảnh màn hình: {exc}"
            logger.error(msg)
            return AIDiagnosisResult(
                error_name="Lỗi chụp ảnh màn hình",
                category="software",
                root_cause=msg,
                error_message=msg,
            )

        # 2. Collect lightweight context (processes + 5 recent Event Logs)
        if progress_cb:
            progress_cb(28, "Đang thu thập ngữ cảnh tiến trình và 5 lỗi Event Viewer mới nhất...")
        context_text = _collect_lightweight_context(win_info)

        # Check API key — if missing, check if local printer hardware signature matches before failing
        api_key = self.config.get_api_key()
        if not api_key:
            local_hw = detect_hardware_error_from_text(
                f"{win_info.title} {win_info.dialog_text}"
            )
            if local_hw:
                logger.info("Không có API Key nhưng phát hiện chính xác lỗi phần cứng cục bộ: %s", local_hw.code)
                result = AIDiagnosisResult(
                    error_name=local_hw.title,
                    category="hardware",
                    root_cause=local_hw.root_cause,
                    auto_fix_commands=[],
                    manual_steps=local_hw.manual_steps,
                    screenshot_image=screenshot,
                    window_info=win_info,
                    is_hardware_printer_issue=True,
                )
                self._apply_fixes(result, confirm_callback=confirm_callback, progress_cb=progress_cb)
                return result

            msg = (
                "Chưa cấu hình Gemini API Key. Hãy mở Bảng điều khiển (Dashboard) -> "
                "Cài đặt -> nhập Gemini API Key để sử dụng tính năng AI Chẩn đoán."
            )
            logger.warning(msg)
            return AIDiagnosisResult(
                error_name="Chưa cấu hình Gemini API Key",
                category="software",
                root_cause=msg,
                manual_steps=[
                    "1. Truy cập https://aistudio.google.com/apikey để tạo Gemini API Key miễn phí.",
                    "2. Chuột phải icon WinAutoFix AI ở khay hệ thống -> Mở Bảng điều khiển (Dashboard).",
                    "3. Chọn mục Cài đặt -> dán API Key và nhấn Lưu.",
                ],
                screenshot_image=screenshot,
                window_info=win_info,
                error_message=msg,
            )

        # 3. Call Gemini 2.5 Flash Vision API with strict JSON schema
        if progress_cb:
            progress_cb(48, "Đang gửi ảnh chụp & ngữ cảnh lên Gemini 2.5 Flash phân tích...")

        try:
            from google import genai
            from google.genai import types

            img_bytes = _prepare_image_bytes(screenshot)
            model_name = self.config.get("gemini_model", "gemini-2.5-flash")
            client = genai.Client(api_key=api_key)

            response_schema = {
                "type": "OBJECT",
                "properties": {
                    "error_name": {"type": "STRING"},
                    "category": {
                        "type": "STRING",
                        "enum": ["software", "hardware", "network", "printer"],
                    },
                    "root_cause": {"type": "STRING"},
                    "auto_fix_commands": {
                        "type": "ARRAY",
                        "items": {"type": "STRING"},
                    },
                    "manual_steps": {
                        "type": "ARRAY",
                        "items": {"type": "STRING"},
                    },
                },
                "required": [
                    "error_name",
                    "category",
                    "root_cause",
                    "auto_fix_commands",
                    "manual_steps",
                ],
            }

            user_prompt = (
                "Hãy phân tích ảnh chụp màn hình đính kèm cùng ngữ cảnh hệ thống Windows dưới đây "
                "và trả về JSON chẩn đoán đúng chuẩn:\n\n"
                f"{context_text}"
            )

            response = client.models.generate_content(
                model=model_name,
                contents=[
                    types.Part.from_bytes(data=img_bytes, mime_type="image/png"),
                    user_prompt,
                ],
                config=types.GenerateContentConfig(
                    system_instruction=SYSTEM_PROMPT,
                    temperature=0.1,
                    response_mime_type="application/json",
                    response_schema=response_schema,
                ),
            )

            raw_text = response.text or ""
            diagnosis = parse_ai_response(raw_text)
            diagnosis.screenshot_image = screenshot
            diagnosis.window_info = win_info
            logger.info(
                "AI chẩn đoán xong: [%s] %s | Lệnh đề xuất: %d",
                diagnosis.category,
                diagnosis.error_name,
                len(diagnosis.auto_fix_commands),
            )
        except Exception as exc:
            msg = f"Lỗi khi gọi Gemini AI phân tích: {exc}"
            logger.error(msg)
            return AIDiagnosisResult(
                error_name="Không thể kết nối Gemini AI",
                category="network",
                root_cause=msg,
                manual_steps=[
                    "1. Kiểm tra lại kết nối Internet của máy tính.",
                    "2. Kiểm tra lại Gemini API Key trong Dashboard -> Cài đặt.",
                    "3. Thử lại sau vài giây nếu API đang quá tải.",
                ],
                screenshot_image=screenshot,
                window_info=win_info,
                error_message=msg,
            )

        # 4. Execute safe commands through SafetyGuard
        self._apply_fixes(diagnosis, confirm_callback=confirm_callback, progress_cb=progress_cb)
        return diagnosis

    def _apply_fixes(
        self,
        diagnosis: AIDiagnosisResult,
        confirm_callback: ConfirmCallback | None = None,
        progress_cb: ProgressCallback | None = None,
    ) -> None:
        """Apply automatic remediation respecting hardware rules & 3-tier Safety Guardrails."""
        if diagnosis.is_hardware_printer_issue:
            if progress_cb:
                progress_cb(75, "Phát hiện lỗi phần cứng máy in — đang tự động hủy lệnh in bị kẹt...")
            logger.info("AI phát hiện lỗi phần cứng máy in -> tự động hủy lệnh in kẹt trước khi hiện hướng dẫn vật lý.")
            doctor = PrinterDoctor()
            ok, removed, actions = doctor.clear_stuck_spool_queue()
            diagnosis.extra_notes.append(
                f"Đã tự động hủy hàng đợi lệnh in kẹt ({removed} tệp) để máy in sẵn sàng sau khi bạn thao tác vật lý."
                if ok
                else "Đã thử dọn lệnh in kẹt (hãy đảm bảo chạy với quyền Admin nếu lệnh chưa xóa hết)."
            )
            diagnosis.extra_notes.extend(actions)
            if progress_cb:
                progress_cb(100, "Đã hoàn tất phân tích lỗi phần cứng.")
            return

        if not diagnosis.auto_fix_commands:
            if progress_cb:
                progress_cb(100, "Hoàn tất phân tích — không cần chạy lệnh tự động.")
            return

        total = len(diagnosis.auto_fix_commands)
        for idx, cmd in enumerate(diagnosis.auto_fix_commands):
            pct = 65 + int(((idx + 0.5) / total) * 32)
            if progress_cb:
                progress_cb(pct, f"Đang kiểm tra an toàn & thực thi lệnh {idx + 1}/{total}...")

            verdict, cmd_res, executed = SafetyGuard.execute_command(
                cmd,
                confirm_callback=confirm_callback,
            )
            diagnosis.execution_records.append(
                CommandExecutionRecord(
                    command=cmd,
                    safety_level=verdict.level,
                    safety_reason=verdict.reason,
                    executed=executed,
                    success=bool(cmd_res and cmd_res.success),
                    output=(cmd_res.combined_output[:400] if cmd_res else verdict.reason),
                )
            )

        if progress_cb:
            progress_cb(100, "Hoàn tất quy trình AI Chẩn đoán & Sửa lỗi!")
