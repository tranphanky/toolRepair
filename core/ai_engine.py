"""Module AI Agent: Enterprise Multi-Model Gemini/Gemma Vision & Prompt-Driven Diagnostics with Auto-Quota Failover."""

from __future__ import annotations

import io
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from core.config_manager import ConfigManager
from core.deep_diagnostics import DeepDiagnostics
from core.logger import get_logger
from core.model_manager import ModelManager, ModelSpec, classify_api_error
from core.office_apps_fix import LEGACY_OFFICE_EXTENSIONS, OOXML_EXTENSIONS, OfficeDoctor
from core.printer_fix import PrinterDoctor, detect_hardware_error_from_text
from core.safety import SafetyGuard, SafetyLevel
from core.system_utils import ActiveWindowInfo, capture_active_window_or_screen, get_active_window_info

logger = get_logger("AIEngine")

ProgressCallback = Callable[[int, str], None]
ConfirmCallback = Callable[[str, str], bool]

VALID_CATEGORIES = ("software", "hardware", "network", "printer", "office", "driver", "security")

SYSTEM_PROMPT = """Bạn là WinAutoFix AI Enterprise — Kỹ sư Hệ thống Windows Cấp cao (Senior L3 Enterprise IT Engineer) kiêm chuyên gia Microsoft Office (Excel/Word/Outlook), Mạng doanh nghiệp, Driver phần cứng và Máy in.

Nhiệm vụ của bạn: Phân tích ĐỒNG THỜI:
1. Yêu cầu / mô tả sự cố do người dùng nhập trực tiếp (rất quan trọng — nhiều lỗi không xuất hiện trên màn hình!).
2. Ảnh chụp màn hình cửa sổ lỗi (nếu có đính kèm).
3. Báo cáo quét sâu hệ thống thực tế (Event Viewer 24h, Device Manager lỗi Driver, Dịch vụ Windows, Proxy/Mạng, Ổ đĩa, Office zombie/DisabledItems, Máy in).
4. Kết quả kiểm tra cấu trúc tệp đính kèm (.xlsx/.docx/.pptx/.log nếu người dùng chọn).

QUY TẮC BẮT BUỘC:
1. Trả về DUY NHẤT một đối tượng JSON hợp lệ (không bọc markdown, không giải thích thừa ngoài JSON) với đúng 5 trường:
   - "error_name": string — Tên lỗi ngắn gọn, chính xác bằng tiếng Việt có dấu.
   - "category": string — Chỉ chọn đúng 1 trong 7 giá trị: "software", "hardware", "network", "printer", "office", "driver", "security".
   - "root_cause": string — Giải thích rõ ràng, sâu sắc nguyên nhân gốc rễ (kèm tên file/tiến trình/mã lỗi cụ thể từ dữ liệu quét sâu) bằng tiếng Việt dễ hiểu.
   - "auto_fix_commands": array of strings — Danh sách các lệnh PowerShell hoặc CMD AN TOÀN trên Windows để xử lý triệt để vấn đề.
     * NẾU LÀ LỖI PHẦN CỨNG (ví dụ: Canon LBP2900 Error Code E100 0000, kẹt giấy, hết mực, ổ cứng SMART hỏng, lỗi RAM, lỏng cáp): BẮT BUỘC để "auto_fix_commands": [] (rỗng) và đặt "category": "hardware".
     * CHỈ đề xuất lệnh chính xác, an toàn, KHÔNG dùng lệnh nguy hiểm (format, diskpart, bcdedit, xóa C:\\, tải file từ internet, Invoke-Expression).
     * Các lệnh ưu tiên: Stop-Service/Start-Service/Restart-Service (Spooler, AudioSrv, wuauserv, BITS, ClickToRunSvc, w32time, LanmanWorkstation, msiserver), Remove-Item 'C:\\Windows\\System32\\spool\\PRINTERS\\*' -Force, ipconfig /flushdns, netsh winsock reset, netsh int ip reset, w32tm /resync /force, pnputil /scan-devices, msiexec /regserver, Unblock-File -LiteralPath '...', sfc /scannow, DISM /Online /Cleanup-Image /RestoreHealth.
   - "manual_steps": array of strings — Các bước hướng dẫn thao tác tay chi tiết, đánh số 1, 2, 3... bằng tiếng Việt.

2. Ưu tiên giải quyết đúng trọng tâm yêu cầu người dùng đã nhập (nếu có), kết hợp bằng chứng từ ảnh chụp và log quét sâu hệ thống.
"""

RESPONSE_SCHEMA = {
    "type": "OBJECT",
    "properties": {
        "error_name": {"type": "STRING"},
        "category": {
            "type": "STRING",
            "enum": list(VALID_CATEGORIES),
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
    model_used: str = ""
    model_api_id: str = ""
    fallback_notes: list[str] = field(default_factory=list)
    error_message: str = ""

    @property
    def ok(self) -> bool:
        return not self.error_message


def parse_ai_response(raw_text: str) -> AIDiagnosisResult:
    """Parse and validate JSON returned by Gemini/Gemma models."""
    cleaned = (raw_text or "").strip()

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


def _prepare_image_bytes(image: Any, max_width: int = 1600, compact_jpeg: bool = False) -> tuple[bytes, str]:
    """Resize large screenshots while preserving crisp error text."""
    from PIL import Image

    img = image
    if img.width > max_width:
        ratio = max_width / float(img.width)
        new_size = (max_width, max(1, int(img.height * ratio)))
        img = img.resize(new_size, Image.Resampling.LANCZOS)

    buf = io.BytesIO()
    if compact_jpeg:
        if img.mode != "RGB":
            img = img.convert("RGB")
        img.save(buf, format="JPEG", quality=78, optimize=True)
        return buf.getvalue(), "image/jpeg"

    if img.mode not in ("RGB", "RGBA"):
        img = img.convert("RGB")
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue(), "image/png"


def _inspect_attached_file(attached_file: str | None) -> tuple[str, list[str]]:
    """Inspect an optional user-attached Excel/Word/PowerPoint or text/log file.

    Returns ``(context_text_for_ai, auto_repair_notes)``.
    """
    if not attached_file:
        return "", []
    path = Path(attached_file)
    if not path.exists() or not path.is_file():
        return f"- Tệp đính kèm không tồn tại: {attached_file}", []

    ext = path.suffix.lower()
    notes: list[str] = []

    if ext in (OOXML_EXTENSIONS | LEGACY_OFFICE_EXTENSIONS):
        office_doc = OfficeDoctor()
        rep = office_doc.inspect_office_file(path)
        lines = [
            f"=== PHÂN TÍCH TỆP OFFICE ĐÍNH KÈM: {path.name} ({path.stat().st_size:,} bytes) ===",
            f"- Đường dẫn: {path}",
            f"- Tình trạng: {'Bình thường' if rep.is_healthy else 'PHÁT HIỆN LỖI'}",
        ]
        if rep.issues:
            lines.extend(f"  * {iss}" for iss in rep.issues)
            # Automatically create safe backup & repair corrupted/blocked Office file!
            repaired = office_doc.repair_office_file(path)
            notes.extend(repaired.actions_taken)
            lines.append("- Đã chạy tự động sao lưu & sửa cấu trúc tệp:")
            lines.extend(f"  * {act}" for act in repaired.actions_taken)
        return "\n".join(lines), notes

    # Text / Log / Config file inspection (read last 3500 chars safely)
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
        snippet = raw[-3500:]
        return (
            f"=== NỘI DUNG TỆP LOG/VĂN BẢN ĐÍNH KÈM: {path.name} ===\n{snippet}",
            [f"📎 Đã đọc nội dung tệp đính kèm '{path.name}' gửi AI phân tích."],
        )
    except OSError as exc:
        return f"- Không đọc được tệp đính kèm '{path.name}': {exc}", []


class AIEngine:
    """Coordinates Multi-Model Gemini/Gemma Vision + Deep Context + Prompt-Driven Diagnostics."""

    def __init__(self, config: ConfigManager, model_manager: ModelManager | None = None) -> None:
        self.config = config
        self.model_manager = model_manager or ModelManager(config)

    def _call_single_model(
        self,
        client: Any,
        spec: ModelSpec,
        screenshot: Any | None,
        context_text: str,
        user_prompt: str = "",
    ) -> str:
        """Invoke one Gemini/Gemma model (supports both Vision+Text and pure Text-only fast mode)."""
        from google.genai import types

        prompt_parts: list[str] = []
        if user_prompt.strip():
            prompt_parts.append(f"=== YÊU CẦU / MÔ TẢ SỰ CỐ TỪ NGƯỜI DÙNG ===\n{user_prompt.strip()}\n")
        prompt_parts.append(
            "Hãy phân tích kỹ thông tin dưới đây"
            + (" cùng ảnh chụp màn hình đính kèm" if screenshot is not None else " (không đính kèm ảnh chụp màn hình)")
            + " và trả về JSON chẩn đoán đúng chuẩn:\n\n"
            + context_text
        )
        full_user_prompt = "\n".join(prompt_parts)

        contents: list[Any] = []
        if screenshot is not None:
            is_compact = spec.tpm_limit <= 32_000 or spec.is_gemma
            img_bytes, mime_type = _prepare_image_bytes(
                screenshot,
                max_width=960 if is_compact else 1600,
                compact_jpeg=is_compact,
            )
            contents.append(types.Part.from_bytes(data=img_bytes, mime_type=mime_type))

        if spec.supports_system_instruction and spec.supports_structured_json:
            contents.append(full_user_prompt)
            response = client.models.generate_content(
                model=spec.api_id,
                contents=contents if len(contents) > 1 else full_user_prompt,
                config=types.GenerateContentConfig(
                    system_instruction=SYSTEM_PROMPT,
                    temperature=0.1,
                    response_mime_type="application/json",
                    response_schema=RESPONSE_SCHEMA,
                ),
            )
            return response.text or ""

        # Adaptive path for Gemma / models without native system_instruction or response_schema
        combined_prompt = f"{SYSTEM_PROMPT}\n\n{full_user_prompt}"
        if screenshot is not None:
            try:
                response = client.models.generate_content(
                    model=spec.api_id,
                    contents=[contents[0], combined_prompt],
                    config=types.GenerateContentConfig(temperature=0.1),
                )
                return response.text or ""
            except Exception as exc:
                err_low = str(exc).lower()
                if not any(k in err_low for k in ("image", "multimodal", "unsupported", "mime", "modality")):
                    raise
                logger.info("Model '%s' không hỗ trợ ảnh trực tiếp, chuyển sang phân tích ngữ cảnh chữ.", spec.api_id)

        response = client.models.generate_content(
            model=spec.api_id,
            contents=combined_prompt,
            config=types.GenerateContentConfig(temperature=0.1),
        )
        return response.text or ""

    def test_api_key(self, api_key: str) -> tuple[bool, str]:
        """Sync enabled models from API Key and verify live generation using the best available model."""
        key = (api_key or "").strip()
        if not key:
            return False, "Vui lòng nhập Gemini API Key trước khi kiểm tra."

        sync_ok, sync_msg, _ = self.model_manager.sync_models_from_api(key)

        try:
            from google import genai
            from google.genai import types

            client = genai.Client(api_key=key)
            candidates = self.model_manager.get_candidate_chain(require_vision=False)
            last_err = ""

            for spec in candidates[:5]:
                try:
                    resp = client.models.generate_content(
                        model=spec.api_id,
                        contents="Trả lời đúng 1 từ: OK",
                        config=types.GenerateContentConfig(temperature=0.0, max_output_tokens=16),
                    )
                    if resp and (resp.text or "").strip():
                        self.model_manager.record_success(spec.key)
                        extra = f" | {sync_msg}" if sync_ok else ""
                        msg = f"Kết nối thành công tới {spec.display_name} ({spec.api_id})!{extra}"
                        logger.info(msg)
                        return True, msg
                except Exception as exc:
                    kind = classify_api_error(exc)
                    last_err = f"{spec.display_name}: {exc}"
                    if kind == "auth":
                        return False, f"API Key không hợp lệ: {exc}"
                    self.model_manager.record_failure(spec.key, kind)
                    continue

            return False, f"Không kết nối được model nào khả dụng. Chi tiết: {last_err}"
        except Exception as exc:
            logger.warning("Kiểm tra Gemini API thất bại: %s", exc)
            return False, f"Kết nối thất bại: {exc}"

    def analyze_screen_and_fix(
        self,
        confirm_callback: ConfirmCallback | None = None,
        progress_cb: ProgressCallback | None = None,
        prefer_active_window: bool | None = None,
        user_prompt: str = "",
        include_screenshot: bool = True,
        include_deep_scan: bool = True,
        attached_file: str | None = None,
    ) -> AIDiagnosisResult:
        """Run Prompt + Optional Screen + Fast Deep System Audit + File Inspection -> Multi-Model AI -> Safe Fix."""
        logger.info(
            "=== Bắt đầu AI Chẩn đoán (Prompt=%s, Screenshot=%s, DeepScan=%s, File=%s) ===",
            bool(user_prompt.strip()),
            include_screenshot,
            include_deep_scan,
            attached_file or "None",
        )

        if prefer_active_window is None:
            prefer_active_window = self.config.get("capture_mode", "active_window") == "active_window"

        # 1. Optional Screenshot Capture
        screenshot = None
        win_info: ActiveWindowInfo | None = None
        if include_screenshot:
            if progress_cb:
                progress_cb(10, "Đang chụp ảnh cửa sổ lỗi đang mở trên màn hình...")
            try:
                screenshot, win_info = capture_active_window_or_screen(prefer_active_window=prefer_active_window)
            except Exception as exc:
                logger.warning("Không thể chụp ảnh màn hình (%s) — tiếp tục bằng ngữ cảnh hệ thống.", exc)
        else:
            win_info = get_active_window_info()

        # 2. Fast Parallel Deep System Scan + Attached File Inspection
        context_sections: list[str] = []
        file_repair_notes: list[str] = []

        if win_info and (win_info.title or win_info.dialog_text):
            context_sections.append(
                f"=== CỬA SỔ ĐANG MỞ ===\n"
                f"- Tiêu đề: {win_info.title} | Tiến trình: {win_info.process_name} (PID {win_info.pid})\n"
                + (f"- Nội dung hộp thoại: {win_info.dialog_text[:400]}" if win_info.dialog_text else "")
            )

        if attached_file:
            if progress_cb:
                progress_cb(20, f"Đang kiểm tra chuyên sâu tệp đính kèm '{Path(attached_file).name}'...")
            file_ctx, file_repair_notes = _inspect_attached_file(attached_file)
            if file_ctx:
                context_sections.append(file_ctx)

        if include_deep_scan:
            if progress_cb:
                progress_cb(28, "Đang quét sâu song song 10 phân hệ (Driver, Mạng/Proxy, Office, Event 24h)...")
            try:
                deep_report = DeepDiagnostics().run_fast_scan()
                context_sections.append(deep_report.to_ai_context_text())
            except Exception as exc:
                logger.warning("Lỗi quét sâu trước AI: %s", exc)

        context_text = "\n\n".join(context_sections) or "Không có ngữ cảnh bổ sung."

        # Check API key (allow local hardware catch if key unset)
        api_key = self.config.get_api_key()
        if not api_key:
            probe_text = f"{user_prompt} {(win_info.title if win_info else '')} {(win_info.dialog_text if win_info else '')}"
            local_hw = detect_hardware_error_from_text(probe_text)
            if local_hw:
                result = AIDiagnosisResult(
                    error_name=local_hw.title,
                    category="hardware",
                    root_cause=local_hw.root_cause,
                    auto_fix_commands=[],
                    manual_steps=local_hw.manual_steps,
                    screenshot_image=screenshot,
                    window_info=win_info,
                    is_hardware_printer_issue=True,
                    model_used="Nhận diện cục bộ (Không cần API)",
                    extra_notes=file_repair_notes,
                )
                self._apply_fixes(result, confirm_callback=confirm_callback, progress_cb=progress_cb)
                return result

            msg = (
                "Chưa cấu hình Gemini API Key. Hãy mở Bảng điều khiển (Dashboard) -> "
                "Cài đặt & AI Key -> nhập Gemini API Key để sử dụng tính năng AI Chẩn đoán."
            )
            return AIDiagnosisResult(
                error_name="Chưa cấu hình Gemini API Key",
                category="software",
                root_cause=msg,
                manual_steps=[
                    "1. Truy cập https://aistudio.google.com/apikey để tạo Gemini API Key miễn phí.",
                    "2. Mở Dashboard -> Cài đặt & AI Key -> dán API Key và bấm 'Đồng bộ Model từ API'.",
                ],
                screenshot_image=screenshot,
                window_info=win_info,
                extra_notes=file_repair_notes,
                error_message=msg,
            )

        # 3. Auto-sync live models once if not synced yet
        if not self.config.get("synced_model_ids"):
            if progress_cb:
                progress_cb(38, "Đang đồng bộ danh sách model khả dụng từ API Key của bạn...")
            self.model_manager.sync_models_from_api(api_key)

        # 4. Run diagnosis across prioritized failover chain
        candidates = self.model_manager.get_candidate_chain(require_vision=include_screenshot)
        auto_fallback = bool(self.config.get("auto_model_fallback", True))

        diagnosis: AIDiagnosisResult | None = None
        fallback_notes: list[str] = []
        last_error_text = ""

        try:
            from google import genai

            client = genai.Client(api_key=api_key)

            for idx, spec in enumerate(candidates):
                if progress_cb:
                    pct = min(68, 44 + idx * 5)
                    prefix = "Đang tự chuyển sang" if idx > 0 else "Đang phân tích bằng"
                    progress_cb(pct, f"{prefix} {spec.display_name} ({spec.api_id})...")

                try:
                    raw_text = self._call_single_model(
                        client,
                        spec,
                        screenshot=screenshot,
                        context_text=context_text,
                        user_prompt=user_prompt,
                    )
                    diagnosis = parse_ai_response(raw_text)
                    diagnosis.screenshot_image = screenshot
                    diagnosis.window_info = win_info
                    diagnosis.model_used = spec.display_name
                    diagnosis.model_api_id = spec.api_id
                    diagnosis.fallback_notes = list(fallback_notes)

                    self.model_manager.record_success(spec.key)
                    logger.info(
                        "AI chẩn đoán xong bằng [%s / %s]: [%s] %s | Lệnh đề xuất: %d",
                        spec.display_name,
                        spec.api_id,
                        diagnosis.category,
                        diagnosis.error_name,
                        len(diagnosis.auto_fix_commands),
                    )
                    break
                except Exception as exc:
                    err_kind = classify_api_error(exc)
                    last_error_text = f"{spec.display_name}: {exc}"
                    logger.warning("Model '%s' (%s) lỗi [%s]: %s", spec.display_name, spec.api_id, err_kind, exc)

                    if err_kind == "auth":
                        return AIDiagnosisResult(
                            error_name="Gemini API Key không hợp lệ",
                            category="network",
                            root_cause=f"API Key bị từ chối xác thực: {exc}",
                            manual_steps=[
                                "1. Mở Dashboard -> Cài đặt & AI Key.",
                                "2. Kiểm tra lại API Key từ Google AI Studio (https://aistudio.google.com/apikey).",
                                "3. Nhấn 'Kiểm tra kết nối AI' để xác nhận.",
                            ],
                            screenshot_image=screenshot,
                            window_info=win_info,
                            extra_notes=file_repair_notes,
                            error_message=str(exc),
                        )

                    self.model_manager.record_failure(spec.key, err_kind)
                    reason_vi = {
                        "quota_rpm": "chạm giới hạn phút (RPM)",
                        "quota_rpd": "hết hạn mức ngày (RPD)",
                        "not_found": "không khả dụng trên API Key",
                        "overloaded": "máy chủ đang quá tải",
                    }.get(err_kind, "gặp lỗi phản hồi")
                    fallback_notes.append(f"Đã tự chuyển từ {spec.display_name} ({reason_vi}).")

                    if not auto_fallback:
                        break
        except Exception as exc:
            last_error_text = str(exc)

        if diagnosis is None:
            msg = f"Tất cả các model AI khả dụng đều đang hết hạn mức hoặc gặp lỗi. Chi tiết cuối: {last_error_text}"
            logger.error(msg)
            return AIDiagnosisResult(
                error_name="Không thể kết nối các model Gemini AI",
                category="network",
                root_cause=msg,
                manual_steps=[
                    "1. Mở Dashboard -> Cài đặt & AI Key -> bấm 'Đồng bộ Model từ API' để cập nhật danh sách model.",
                    "2. Đợi 60 giây nếu vừa chạm giới hạn RPM hoặc bật chế độ 'Tự động tiết kiệm hạn mức'.",
                ],
                screenshot_image=screenshot,
                window_info=win_info,
                fallback_notes=fallback_notes,
                extra_notes=file_repair_notes,
                error_message=msg,
            )

        model_info_line = f"🤖 Model AI đã xử lý: {diagnosis.model_used} ({diagnosis.model_api_id})"
        if diagnosis.fallback_notes:
            model_info_line += " — " + " ".join(diagnosis.fallback_notes)
        diagnosis.extra_notes = [model_info_line, *file_repair_notes, *diagnosis.extra_notes]

        # 5. Execute safe commands through SafetyGuard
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
                progress_cb(78, "Phát hiện lỗi phần cứng máy in — đang tự động hủy lệnh in bị kẹt...")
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
            pct = 72 + int(((idx + 0.5) / total) * 26)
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
