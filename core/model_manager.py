"""Flexible Gemini/Gemma Model Manager with RPM/RPD quota tracking, live API discovery, and auto-failover."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from threading import RLock
from typing import Any

from core.config_manager import ConfigManager
from core.logger import get_logger

logger = get_logger("ModelManager")


# Selection modes
MODE_AUTO_BALANCED = "auto_balanced"      # Quality first (Flash -> Flash Lite -> Gemma) + auto-failover
MODE_AUTO_HIGH_QUOTA = "auto_high_quota"  # High RPD first (Flash Lite 500 RPD -> Flash -> Gemma) + auto-failover
MODE_MANUAL = "manual"                    # User-picked model first (+ optional auto-failover)

# Models to exclude during live client.models.list() sync (not suitable for JSON diagnostic text+vision)
_EXCLUDED_MODEL_KEYWORDS = (
    "embedding",
    "tts",
    "lyria",
    "imagen",
    "veo",
    "image",
    "nano-banana",
    "live",
    "native-audio",
    "transcribe",
    "translate",
    "aqa",
    "bisociative",
    "robotics",
    "deep-research",
    "computer-use",
    "decision",
)


@dataclass
class ModelSpec:
    """Metadata and quota limits for a Gemini/Gemma model usable by WinAutoFix AI."""

    key: str                          # Canonical internal key (e.g., "gemini-3.1-flash-lite")
    display_name: str                 # Friendly name matching Google AI Studio / Excel
    api_id: str                       # Exact model ID passed to google-genai client
    aliases: list[str] = field(default_factory=list)
    category: str = "Text-out models"
    rpm_limit: int = 5                # Requests per minute
    tpm_limit: int = 250_000          # Tokens per minute
    rpd_limit: int = 20               # Requests per day
    supports_vision: bool = True
    supports_structured_json: bool = True
    supports_system_instruction: bool = True
    balanced_rank: int = 50           # Lower = higher priority in auto_balanced
    high_quota_rank: int = 50         # Lower = higher priority in auto_high_quota
    verified_in_api: bool | None = None  # None = not synced yet, True = verified live, False = not listed

    @property
    def is_gemma(self) -> bool:
        return "gemma" in self.key.lower() or "gemma" in self.api_id.lower()

    def label_with_quota(self) -> str:
        rpd_str = f"{self.rpd_limit / 1000:.1f}K" if self.rpd_limit >= 1000 else str(self.rpd_limit)
        return f"{self.display_name} ({self.rpm_limit} RPM | {rpd_str} RPD)"


# Curated catalog built from the user's Google AI Studio quota sheet (non-zero Text-out / Gemma models)
DEFAULT_MODEL_CATALOG: list[ModelSpec] = [
    ModelSpec(
        key="gemini-3.8-flash",
        display_name="Gemini 3.8 Flash",
        api_id="gemini-3.8-flash-preview",
        aliases=["gemini-3.8-flash", "gemini-3.8-flash-preview"],
        rpm_limit=5,
        tpm_limit=250_000,
        rpd_limit=20,
        balanced_rank=1,
        high_quota_rank=5,
    ),
    ModelSpec(
        key="gemini-3.6-flash",
        display_name="Gemini 3.6 Flash",
        api_id="gemini-3.6-flash-preview",
        aliases=["gemini-3.6-flash", "gemini-3.6-flash-preview"],
        rpm_limit=5,
        tpm_limit=250_000,
        rpd_limit=20,
        balanced_rank=2,
        high_quota_rank=6,
    ),
    ModelSpec(
        key="gemini-3-flash",
        display_name="Gemini 3 Flash",
        api_id="gemini-3-flash-preview",
        aliases=["gemini-3-flash-preview", "gemini-3-flash", "gemini-3.0-flash"],
        rpm_limit=5,
        tpm_limit=250_000,
        rpd_limit=20,
        balanced_rank=3,
        high_quota_rank=7,
    ),
    ModelSpec(
        key="gemini-4-hydrogen",
        display_name="Gemini 4 Hydrogen",
        api_id="gemini-4-hydrogen-preview",
        aliases=["gemini-4-hydrogen", "gemini-4-hydrogen-preview"],
        rpm_limit=5,
        tpm_limit=250_000,
        rpd_limit=20,
        balanced_rank=4,
        high_quota_rank=8,
    ),
    ModelSpec(
        key="gemini-3.5-flash-lite",
        display_name="Gemini 3.5 Flash Lite",
        api_id="gemini-3.5-flash-lite-preview",
        aliases=["gemini-3.5-flash-lite", "gemini-3.5-flash-lite-preview"],
        rpm_limit=15,
        tpm_limit=250_000,
        rpd_limit=500,
        balanced_rank=5,
        high_quota_rank=1,
    ),
    ModelSpec(
        key="gemini-3.1-flash-lite",
        display_name="Gemini 3.1 Flash Lite",
        api_id="gemini-3.1-flash-lite-preview",
        aliases=["gemini-3.1-flash-lite-preview", "gemini-3.1-flash-lite"],
        rpm_limit=15,
        tpm_limit=250_000,
        rpd_limit=500,
        balanced_rank=6,
        high_quota_rank=2,
    ),
    ModelSpec(
        key="gemini-2.5-flash",
        display_name="Gemini 2.5 Flash",
        api_id="gemini-2.5-flash",
        aliases=["gemini-2.5-flash", "gemini-2.5-flash-preview"],
        rpm_limit=10,
        tpm_limit=250_000,
        rpd_limit=20,
        balanced_rank=7,
        high_quota_rank=4,
    ),
    ModelSpec(
        key="gemini-2.5-flash-lite",
        display_name="Gemini 2.5 Flash Lite",
        api_id="gemini-2.5-flash-lite",
        aliases=["gemini-2.5-flash-lite", "gemini-2.5-flash-lite-preview"],
        rpm_limit=10,
        tpm_limit=250_000,
        rpd_limit=20,
        balanced_rank=8,
        high_quota_rank=3,
    ),
    ModelSpec(
        key="gemma-4-31b",
        display_name="Gemma 4 31B",
        api_id="gemma-4-31b-it",
        aliases=["gemma-4-31b-it", "gemma-4-31b"],
        category="Other models",
        rpm_limit=30,
        tpm_limit=16_000,
        rpd_limit=14_400,
        supports_vision=True,
        supports_structured_json=False,
        supports_system_instruction=False,
        balanced_rank=9,
        high_quota_rank=9,
    ),
    ModelSpec(
        key="gemma-4-26b",
        display_name="Gemma 4 26B",
        api_id="gemma-4-26b-it",
        aliases=["gemma-4-26b-it", "gemma-4-26b"],
        category="Other models",
        rpm_limit=30,
        tpm_limit=16_000,
        rpd_limit=14_400,
        supports_vision=True,
        supports_structured_json=False,
        supports_system_instruction=False,
        balanced_rank=10,
        high_quota_rank=10,
    ),
]


def _today_utc_str() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _normalize_name(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (text or "").lower())


def classify_api_error(exc: Exception) -> str:
    """Classify a Gemini API error into actionable failover buckets.

    Returns one of:
    - ``quota_rpm``: Per-minute rate limit (429 transient)
    - ``quota_rpd``: Daily quota exhausted (429 daily)
    - ``not_found``: Model ID not found / not available for this key (404 / 403 / 400 unsupported)
    - ``overloaded``: Server overloaded / temporary outage (500 / 503 / 504)
    - ``auth``: Invalid API key (401 / API_KEY_INVALID) -> stop failing over
    - ``other``: Unclassified error
    """
    msg = str(exc).lower()
    if any(k in msg for k in ("api_key_invalid", "api key not valid", "invalid api key", "unauthenticated", "401")):
        return "auth"
    if any(k in msg for k in ("resource_exhausted", "429", "quota", "rate limit", "too many requests")):
        if any(k in msg for k in ("per day", "daily", "rpd", "requestsperday", "free_tier_requests")):
            return "quota_rpd"
        return "quota_rpm"
    if any(k in msg for k in ("404", "not found", "is not found", "not supported", "permission_denied", "403")):
        return "not_found"
    if any(k in msg for k in ("503", "500", "504", "unavailable", "overloaded", "deadline_exceeded", "timed out")):
        return "overloaded"
    return "other"


class ModelManager:
    """Manages Gemini/Gemma model selection, live API model discovery, RPM/RPD tracking, and auto-failover."""

    def __init__(self, config: ConfigManager) -> None:
        self.config = config
        self._lock = RLock()
        self._specs: dict[str, ModelSpec] = {}
        self._rpm_timestamps: dict[str, list[float]] = {}
        self._cooldown_until: dict[str, float] = {}
        self._cooldown_reason: dict[str, str] = {}
        self._daily_counts: dict[str, int] = {}
        self._daily_date: str = _today_utc_str()

        self._load_catalog_and_state()

    def _load_catalog_and_state(self) -> None:
        """Initialize catalog from defaults and restore persisted synced API IDs & daily quota usage."""
        with self._lock:
            self._specs = {
                spec.key: ModelSpec(
                    key=spec.key,
                    display_name=spec.display_name,
                    api_id=spec.api_id,
                    aliases=list(spec.aliases),
                    category=spec.category,
                    rpm_limit=spec.rpm_limit,
                    tpm_limit=spec.tpm_limit,
                    rpd_limit=spec.rpd_limit,
                    supports_vision=spec.supports_vision,
                    supports_structured_json=spec.supports_structured_json,
                    supports_system_instruction=spec.supports_system_instruction,
                    balanced_rank=spec.balanced_rank,
                    high_quota_rank=spec.high_quota_rank,
                    verified_in_api=None,
                )
                for spec in DEFAULT_MODEL_CATALOG
            }

            # Apply cached live API model bindings if previously synced
            synced_map = self.config.get("synced_model_ids", {}) or {}
            if isinstance(synced_map, dict) and synced_map:
                for key, spec in self._specs.items():
                    if key in synced_map:
                        spec.api_id = str(synced_map[key])
                        spec.verified_in_api = True
                    else:
                        spec.verified_in_api = False

                # Also restore any extra live models discovered beyond the default list
                for key, api_id in synced_map.items():
                    if key not in self._specs and isinstance(api_id, str) and api_id:
                        is_gemma = "gemma" in api_id.lower()
                        self._specs[key] = ModelSpec(
                            key=key,
                            display_name=api_id,
                            api_id=api_id,
                            aliases=[api_id],
                            rpm_limit=10,
                            tpm_limit=250_000 if not is_gemma else 16_000,
                            rpd_limit=100,
                            supports_structured_json=not is_gemma,
                            supports_system_instruction=not is_gemma,
                            balanced_rank=20,
                            high_quota_rank=20,
                            verified_in_api=True,
                        )

            # Restore daily usage counters if still on the same UTC date
            usage_state = self.config.get("model_daily_usage", {}) or {}
            today = _today_utc_str()
            if isinstance(usage_state, dict) and usage_state.get("date") == today:
                counts = usage_state.get("counts", {})
                if isinstance(counts, dict):
                    self._daily_counts = {str(k): int(v) for k, v in counts.items()}
                self._daily_date = today
            else:
                self._daily_counts = {}
                self._daily_date = today

    def _roll_daily_if_needed(self) -> None:
        today = _today_utc_str()
        if self._daily_date != today:
            self._daily_date = today
            self._daily_counts = {}
            self._cooldown_until.clear()
            self._cooldown_reason.clear()
            self._persist_daily_usage()

    def _persist_daily_usage(self) -> None:
        self.config.set(
            "model_daily_usage",
            {"date": self._daily_date, "counts": dict(self._daily_counts)},
            persist=True,
        )

    # ------------------------------------------------------------------
    # Live API Model Sync (client.models.list)
    # ------------------------------------------------------------------

    def sync_models_from_api(self, api_key: str) -> tuple[bool, str, list[ModelSpec]]:
        """Query Google Gemini API live to verify which models are enabled for this API key."""
        key = (api_key or "").strip()
        if not key:
            return False, "Vui lòng nhập Gemini API Key trước khi đồng bộ danh sách model.", self.list_models()

        try:
            from google import genai

            client = genai.Client(api_key=key)
            remote_models = list(client.models.list())
        except Exception as exc:
            logger.warning("Không thể đồng bộ danh sách model từ Gemini API: %s", exc)
            return False, f"Lỗi đồng bộ model từ API: {exc}", self.list_models()

        usable_remote: list[tuple[str, str]] = []  # (short_id, display_name)
        for m in remote_models:
            raw_name = str(getattr(m, "name", "") or "")
            short_id = raw_name.removeprefix("models/").strip()
            display = str(getattr(m, "display_name", "") or short_id).strip()
            actions = [str(a).lower() for a in (getattr(m, "supported_actions", None) or [])]

            if not short_id:
                continue
            # Filter to generateContent models only (when metadata is provided)
            if actions and "generatecontent" not in actions:
                continue
            low_combined = f"{short_id} {display}".lower()
            if not any(k in low_combined for k in ("gemini", "gemma")):
                continue
            if any(excl in low_combined for excl in _EXCLUDED_MODEL_KEYWORDS):
                continue
            usable_remote.append((short_id, display))

        if not usable_remote:
            return False, "API không trả về model generateContent nào khả dụng.", self.list_models()

        synced_map: dict[str, str] = {}
        matched_remote_ids: set[str] = set()

        with self._lock:
            # 1. Match catalog entries against live models (exact alias first, then normalized display/ID)
            for spec in self._specs.values():
                spec.verified_in_api = False
                alias_set = {a.lower() for a in spec.aliases} | {spec.key.lower(), spec.api_id.lower()}
                norm_display = _normalize_name(spec.display_name)
                norm_key = _normalize_name(spec.key)

                chosen_id: str | None = None
                for short_id, _disp in usable_remote:
                    if short_id.lower() in alias_set:
                        chosen_id = short_id
                        break
                if chosen_id is None:
                    for short_id, disp in usable_remote:
                        n_id = _normalize_name(short_id)
                        n_disp = _normalize_name(disp)
                        if (
                            norm_display == n_disp
                            or norm_key == n_id
                            or n_id.startswith(norm_key)
                            or norm_display in n_disp
                        ):
                            # Avoid matching "flash" to "flash-lite" unintentionally
                            if "lite" in n_id and "lite" not in norm_key:
                                continue
                            if "lite" not in n_id and "lite" in norm_key:
                                continue
                            chosen_id = short_id
                            break

                if chosen_id:
                    spec.api_id = chosen_id
                    spec.verified_in_api = True
                    synced_map[spec.key] = chosen_id
                    matched_remote_ids.add(chosen_id)

            # 2. Add any additional live Gemini/Gemma text-out models returned by API
            extra_rank = 20
            for short_id, disp in usable_remote:
                if short_id in matched_remote_ids:
                    continue
                is_gemma = "gemma" in short_id.lower()
                extra_key = short_id.lower()
                self._specs[extra_key] = ModelSpec(
                    key=extra_key,
                    display_name=disp or short_id,
                    api_id=short_id,
                    aliases=[short_id],
                    rpm_limit=10,
                    tpm_limit=250_000 if not is_gemma else 16_000,
                    rpd_limit=100,
                    supports_structured_json=not is_gemma,
                    supports_system_instruction=not is_gemma,
                    balanced_rank=extra_rank,
                    high_quota_rank=extra_rank,
                    verified_in_api=True,
                )
                synced_map[extra_key] = short_id
                extra_rank += 1

            # Clear stale not_found cooldowns after a fresh sync
            self._cooldown_until.clear()
            self._cooldown_reason.clear()
            self.config.set("synced_model_ids", synced_map, persist=True)

        active_count = sum(1 for s in self._specs.values() if s.verified_in_api)
        msg = f"Đã đồng bộ thành công {active_count} model khả dụng từ API Key của bạn!"
        logger.info("%s (%s)", msg, ", ".join(synced_map.values()))
        return True, msg, self.list_models()

    # ------------------------------------------------------------------
    # Quota Inspection & Routing
    # ------------------------------------------------------------------

    def list_models(self, only_verified: bool = False) -> list[ModelSpec]:
        """Return all known models sorted by balanced priority."""
        with self._lock:
            models = list(self._specs.values())
            if only_verified and any(m.verified_in_api is True for m in models):
                models = [m for m in models if m.verified_in_api is True]
            models.sort(key=lambda m: (0 if m.verified_in_api is not False else 1, m.balanced_rank, m.display_name))
            return models

    def get_model(self, key_or_api_id: str) -> ModelSpec | None:
        target = (key_or_api_id or "").strip().lower()
        with self._lock:
            if target in self._specs:
                return self._specs[target]
            for spec in self._specs.values():
                if (
                    spec.api_id.lower() == target
                    or spec.display_name.lower() == target
                    or target in (a.lower() for a in spec.aliases)
                ):
                    return spec
        return None

    def get_rpm_used(self, model_key: str) -> int:
        now = time.monotonic()
        with self._lock:
            ts = [t for t in self._rpm_timestamps.get(model_key, []) if now - t < 60.0]
            self._rpm_timestamps[model_key] = ts
            return len(ts)

    def get_rpd_used(self, model_key: str) -> int:
        with self._lock:
            self._roll_daily_if_needed()
            return self._daily_counts.get(model_key, 0)

    def is_model_available(self, model_key: str) -> tuple[bool, str]:
        """Check whether a model currently has available RPM, RPD, and is not in cooldown."""
        with self._lock:
            self._roll_daily_if_needed()
            spec = self._specs.get(model_key)
            if not spec:
                return False, "Model không tồn tại trong danh sách."

            now = time.monotonic()
            cd_until = self._cooldown_until.get(model_key, 0.0)
            if cd_until > now:
                remaining = int(cd_until - now)
                reason = self._cooldown_reason.get(model_key, "Đang tạm nghỉ")
                return False, f"{reason} (thử lại sau {remaining}s)"

            rpd_used = self._daily_counts.get(model_key, 0)
            if spec.rpd_limit > 0 and rpd_used >= spec.rpd_limit:
                return False, f"Đã đạt giới hạn ngày ({rpd_used}/{spec.rpd_limit} RPD)"

            rpm_used = self.get_rpm_used(model_key)
            if spec.rpm_limit > 0 and rpm_used >= spec.rpm_limit:
                return False, f"Đã đạt giới hạn phút ({rpm_used}/{spec.rpm_limit} RPM)"

            if spec.verified_in_api is False:
                return False, "Không có trong danh sách API Key hiện tại"

            return True, f"Sẵn sàng ({rpd_used}/{spec.rpd_limit} RPD)"

    def get_candidate_chain(self, require_vision: bool = True) -> list[ModelSpec]:
        """Build the ordered failover chain according to user mode, preferred model, and live quotas."""
        mode = str(self.config.get("model_selection_mode", MODE_AUTO_BALANCED))
        preferred_id = str(self.config.get("gemini_model", "gemini-3.5-flash-lite"))
        auto_fallback = bool(self.config.get("auto_model_fallback", True))

        with self._lock:
            self._roll_daily_if_needed()
            all_models = list(self._specs.values())
            if require_vision:
                all_models = [m for m in all_models if m.supports_vision]

            # If live sync ran, prioritize verified models first (keep unverified only as last resort)
            has_verified = any(m.verified_in_api is True for m in all_models)

            def _sort_key(m: ModelSpec) -> tuple[int, int, int]:
                verified_bucket = 0 if (not has_verified or m.verified_in_api is True) else 1
                avail, _ = self.is_model_available(m.key)
                avail_bucket = 0 if avail else 1
                rank = m.high_quota_rank if mode == MODE_AUTO_HIGH_QUOTA else m.balanced_rank
                return (avail_bucket, verified_bucket, rank)

            ordered = sorted(all_models, key=_sort_key)

            # In manual mode (or when a preferred model is explicitly set), place preferred model first
            preferred = self.get_model(preferred_id)
            if mode == MODE_MANUAL and preferred is not None:
                if not auto_fallback:
                    return [preferred]
                ordered = [preferred] + [m for m in ordered if m.key != preferred.key]
                return ordered

            # In auto modes, skip hard-exhausted/cooldown models unless ALL models are unavailable
            eligible = [m for m in ordered if self.is_model_available(m.key)[0]]
            if eligible:
                return eligible

            # Fallback if every model is locally rate-limited: try non-not_found models sorted by soonest cooldown
            non_missing = [m for m in ordered if m.verified_in_api is not False]
            return non_missing or ordered

    def record_success(self, model_key: str) -> None:
        """Record a successful API call against RPM & RPD counters."""
        now = time.monotonic()
        with self._lock:
            self._roll_daily_if_needed()
            self._rpm_timestamps.setdefault(model_key, []).append(now)
            self._daily_counts[model_key] = self._daily_counts.get(model_key, 0) + 1
            self._cooldown_until.pop(model_key, None)
            self._cooldown_reason.pop(model_key, None)
            self._persist_daily_usage()

    def record_failure(self, model_key: str, error_kind: str) -> None:
        """Apply appropriate cooldown or daily exhaustion flag when a model fails."""
        now = time.monotonic()
        with self._lock:
            self._roll_daily_if_needed()
            spec = self._specs.get(model_key)
            if error_kind == "quota_rpd":
                if spec:
                    self._daily_counts[model_key] = max(self._daily_counts.get(model_key, 0), spec.rpd_limit)
                    self._persist_daily_usage()
                self._cooldown_until[model_key] = now + 3600  # 1 hour cooldown
                self._cooldown_reason[model_key] = "Hết hạn mức ngày (429 RPD)"
            elif error_kind == "quota_rpm":
                self._cooldown_until[model_key] = now + 65  # 65 seconds RPM window
                self._cooldown_reason[model_key] = "Chạm giới hạn phút (429 RPM)"
            elif error_kind == "not_found":
                self._cooldown_until[model_key] = now + 1800  # 30 minutes
                self._cooldown_reason[model_key] = "Model không khả dụng trên API Key này (404)"
            elif error_kind == "overloaded":
                self._cooldown_until[model_key] = now + 120  # 2 minutes
                self._cooldown_reason[model_key] = "Máy chủ model đang quá tải (503)"
            logger.warning(
                "Đánh dấu model '%s' tạm nghỉ (%s): %s",
                model_key,
                error_kind,
                self._cooldown_reason.get(model_key, ""),
            )

    def reset_cooldowns(self) -> None:
        """Clear temporary cooldowns so user can retry models immediately."""
        with self._lock:
            self._cooldown_until.clear()
            self._cooldown_reason.clear()
            self._rpm_timestamps.clear()
            logger.info("Đã đặt lại trạng thái chờ (cooldown) của tất cả model AI.")

    def get_quota_status_rows(self) -> list[dict[str, Any]]:
        """Return structured status rows for displaying in Dashboard Settings."""
        rows: list[dict[str, Any]] = []
        with self._lock:
            self._roll_daily_if_needed()
            for spec in self.list_models():
                avail, status_msg = self.is_model_available(spec.key)
                rows.append({
                    "key": spec.key,
                    "display_name": spec.display_name,
                    "api_id": spec.api_id,
                    "rpm_used": self.get_rpm_used(spec.key),
                    "rpm_limit": spec.rpm_limit,
                    "rpd_used": self.get_rpd_used(spec.key),
                    "rpd_limit": spec.rpd_limit,
                    "tpm_limit": spec.tpm_limit,
                    "available": avail,
                    "status": status_msg,
                    "verified": spec.verified_in_api,
                })
        return rows
