import hashlib
import time
from collections import deque
from threading import Lock
from typing import Any

from .schemas import ActionStep, ScreenPayload


_cache: dict[str, tuple[float, Any]] = {}
_events: deque[dict[str, object]] = deque(maxlen=100)
_lock = Lock()

MAX_CACHE_ENTRIES = 128
UIA_TTL_SECONDS = 6.0
SCREENSHOT_TTL_SECONDS = 12.0
LOCATE_TTL_SECONDS = 6.0
GEMMA_TTL_SECONDS = 12.0


def _prune_locked(now: float) -> None:
    expired = [key for key, (expires_at, _) in _cache.items() if expires_at <= now]
    for key in expired:
        _cache.pop(key, None)
    while len(_cache) >= MAX_CACHE_ENTRIES:
        oldest_key = min(_cache.items(), key=lambda item: item[1][0])[0]
        _cache.pop(oldest_key, None)


def get(key: str) -> Any | None:
    now = time.monotonic()
    with _lock:
        item = _cache.get(key)
        if item is None:
            return None
        expires_at, value = item
        if expires_at <= now:
            _cache.pop(key, None)
            return None
        return value


def set_value(key: str, value: Any, ttl_seconds: float) -> None:
    now = time.monotonic()
    with _lock:
        _prune_locked(now)
        _cache[key] = (now + ttl_seconds, value)


def record_cache_hit(kind: str, key: str) -> None:
    with _lock:
        _events.append({"kind": kind, "key": key})


def take_events() -> list[dict[str, object]]:
    with _lock:
        events = list(_events)
        _events.clear()
        return events


def invalidate(reason: str = "manual") -> None:
    with _lock:
        _cache.clear()
        _events.append({"kind": "cache_invalidated", "key": reason})


def invalidate_after_actions(actions: list[ActionStep]) -> bool:
    invalidating_types = {
        "click",
        "double_click",
        "drag",
        "type_text",
        "press",
        "hotkey",
        "activate_app",
        "launch_app",
    }
    if any(action.type in invalidating_types for action in actions):
        invalidate("action_changed_ui")
        return True
    return False


def invalidate_after_shell() -> None:
    invalidate("shell_command")


def invalidate_after_app_launch() -> None:
    invalidate("app_launch")


def invalidate_after_navigation() -> None:
    invalidate("browser_navigation")


def screenshot_identity(screen: ScreenPayload | None) -> str:
    if screen is None:
        return "no-screen"
    raw = screen.base64
    sample = f"{len(raw)}:{raw[:512]}:{raw[-512:]}" if len(raw) > 1024 else raw
    digest = hashlib.sha1(sample.encode("ascii", errors="ignore")).hexdigest()[:16]
    return f"{screen.screen_number}:{screen.screenshot_width_pixels}x{screen.screenshot_height_pixels}:{digest}"


def screen_metadata_key(screen: ScreenPayload) -> str:
    return f"screen-meta:{screenshot_identity(screen)}"


def locate_key(screen: ScreenPayload, target: str, active_window: str = "") -> str:
    return f"locate:{active_window}:{screenshot_identity(screen)}:{_normalize(target)}"


def gemma_key(screen: ScreenPayload, prompt: str, active_window: str = "") -> str:
    return f"gemma:{active_window}:{screenshot_identity(screen)}:{_normalize(prompt)}"


def uia_key(active_window: str = "") -> str:
    return f"uia:{_normalize(active_window) or 'foreground'}"


def active_window_identity(desktop_context: dict[str, object] | None) -> str:
    if not desktop_context:
        return ""
    active_window = desktop_context.get("active_window")
    if not isinstance(active_window, dict):
        return ""
    parts = [
        str(active_window.get("name") or ""),
        str(active_window.get("class_name") or ""),
        str(active_window.get("automation_id") or ""),
    ]
    return "|".join(part for part in parts if part)


def _normalize(value: str) -> str:
    return " ".join(value.lower().split())
