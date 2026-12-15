import base64
import ctypes
import io
import json
import os
import re
import shutil
import subprocess
import time
import winreg
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

try:
    import pyautogui
except Exception:  # pragma: no cover - reported by /health
    pyautogui = None

try:
    import pywinauto
except Exception:  # pragma: no cover - reported by /health
    pywinauto = None

try:
    import uiautomation as auto
except Exception:  # pragma: no cover - reported by /health
    auto = None

app = FastAPI(title="WinLocalClicky Desktop Action Service")

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010

ALLOWED_KEYS = {
    "enter",
    "tab",
    "space",
    "esc",
    "escape",
    "backspace",
    "delete",
    "home",
    "end",
    "left",
    "right",
    "up",
    "down",
    "ctrl",
    "shift",
    "alt",
    "win",
    "a",
    "c",
    "v",
    "x",
    "z",
    "y",
}


class ActionStep(BaseModel):
    type: Literal[
        "move_mouse",
        "move_relative",
        "click",
        "double_click",
        "drag",
        "type_text",
        "press",
        "hotkey",
        "scroll",
        "wait",
        "wait_for",
        "activate_app",
        "launch_app",
    ]
    x: float | None = None
    y: float | None = None
    start_x: float | None = Field(default=None, alias="startX")
    start_y: float | None = Field(default=None, alias="startY")
    end_x: float | None = Field(default=None, alias="endX")
    end_y: float | None = Field(default=None, alias="endY")
    delta_x: float | None = Field(default=None, alias="deltaX")
    delta_y: float | None = Field(default=None, alias="deltaY")
    button: str = "left"
    text: str | None = None
    key: str | None = None
    keys: list[str] = []
    amount: int | None = None
    duration_ms: int | None = Field(default=None, alias="durationMs")
    label: str | None = None


class ActionPlan(BaseModel):
    summary: str = ""
    actions: list[ActionStep] = []
    requires_confirmation: bool = Field(default=True, alias="requiresConfirmation")
    coordinate_space: str = Field(default="screen", alias="coordinateSpace")
    refusal: str | None = None
    source: str = "router"


class RunActionRequest(BaseModel):
    plan: ActionPlan


class RunActionResponse(BaseModel):
    status: str
    message: str = ""
    executedActions: int = 0


class UiControl(BaseModel):
    name: str = ""
    control_type: str = ""
    automation_id: str = ""
    class_name: str = ""
    bounds: list[int] = []
    center_x: float | None = None
    center_y: float | None = None
    score: int = 0


class FindControlRequest(BaseModel):
    query: str
    control_types: list[str] = Field(default_factory=list, alias="controlTypes")
    max_depth: int = Field(default=8, alias="maxDepth")
    max_results: int = Field(default=5, alias="maxResults")


class FindControlResponse(BaseModel):
    found: bool
    query: str
    control: UiControl | None = None
    matches: list[UiControl] = []


@app.get("/health")
def health() -> dict[str, str]:
    return {
        "desktop_action": "ok",
        "pyautogui": "ok" if pyautogui else "missing",
        "pywinauto": "ok" if pywinauto else "missing",
        "uiautomation": "ok" if auto else "missing",
    }


@app.get("/context")
def context() -> dict[str, object]:
    if auto is None:
        return {"uiautomation": "missing", "active_window": None, "focused_element": None, "visible_elements": []}

    def serialize_control(control) -> dict[str, object] | None:
        if control is None:
            return None
        rect = control.BoundingRectangle
        return {
            "name": control.Name,
            "control_type": control.ControlTypeName,
            "automation_id": control.AutomationId,
            "class_name": control.ClassName,
            "bounds": [rect.left, rect.top, rect.right, rect.bottom],
        }

    root = auto.GetForegroundControl()

    return {
        "uiautomation": "ok",
        "active_window": serialize_control(root),
        "focused_element": serialize_control(auto.GetFocusedControl()),
        "visible_elements": _collect_visible_controls(root),
    }


@app.get("/screenshot")
def screenshot() -> dict[str, object]:
    if pyautogui is None:
        raise HTTPException(status_code=500, detail="pyautogui is not installed in desktop-action venv")

    image = pyautogui.screenshot()
    width, height = image.size
    output = io.BytesIO()
    image.convert("RGB").save(output, format="JPEG", quality=85)
    return {
        "label": "desktop-action screenshot",
        "mimeType": "image/jpeg",
        "base64": base64.b64encode(output.getvalue()).decode("ascii"),
        "isCursorScreen": True,
        "screenNumber": 1,
        "screenshotWidthPixels": width,
        "screenshotHeightPixels": height,
    }


@app.post("/find-control", response_model=FindControlResponse)
def find_control(request: FindControlRequest) -> FindControlResponse:
    if auto is None:
        return FindControlResponse(found=False, query=request.query)

    root = auto.GetForegroundControl()
    if root is None:
        return FindControlResponse(found=False, query=request.query)

    preferred_types = {_normalize_text(control_type) for control_type in request.control_types}
    matches: list[UiControl] = []
    visited = 0

    def visit(control, depth: int) -> None:
        nonlocal visited
        if control is None or depth > request.max_depth or visited > 500:
            return
        visited += 1

        ui_control = _serialize_ui_control(control)
        if ui_control is not None:
            score = _score_control(request.query, ui_control, preferred_types)
            if score > 0:
                ui_control.score = score
                matches.append(ui_control)

        try:
            children = control.GetChildren()
        except Exception:
            return

        for child in children:
            visit(child, depth + 1)

    visit(root, 0)
    matches.sort(key=lambda item: item.score, reverse=True)
    matches = matches[: max(1, min(request.max_results, 20))]

    return FindControlResponse(
        found=bool(matches),
        query=request.query,
        control=matches[0] if matches else None,
        matches=matches,
    )


@app.post("/actions/run", response_model=RunActionResponse)
def run_actions(request: RunActionRequest) -> RunActionResponse:
    if pyautogui is None:
        raise HTTPException(status_code=500, detail="pyautogui is not installed in desktop-action venv")
    if request.plan.coordinate_space != "screen":
        raise HTTPException(status_code=400, detail="desktop-action requires screen coordinates")
    if request.plan.refusal:
        raise HTTPException(status_code=400, detail=request.plan.refusal)
    if not request.plan.actions:
        raise HTTPException(status_code=400, detail="action plan has no actions")
    if len(request.plan.actions) > 10:
        raise HTTPException(status_code=400, detail="action plan has too many actions")

    pyautogui.FAILSAFE = True
    executed = 0
    for action in request.plan.actions:
        _validate_action(action)
        _execute_action(action)
        executed += 1

    return RunActionResponse(status="ok", message="actions executed", executedActions=executed)


@app.post("/actions/stream")
def stream_actions(request: RunActionRequest) -> StreamingResponse:
    if pyautogui is None:
        raise HTTPException(status_code=500, detail="pyautogui is not installed in desktop-action venv")
    if request.plan.coordinate_space != "screen":
        raise HTTPException(status_code=400, detail="desktop-action requires screen coordinates")
    if request.plan.refusal:
        raise HTTPException(status_code=400, detail=request.plan.refusal)
    if not request.plan.actions:
        raise HTTPException(status_code=400, detail="action plan has no actions")
    if len(request.plan.actions) > 10:
        raise HTTPException(status_code=400, detail="action plan has too many actions")

    def generate():
        pyautogui.FAILSAFE = True
        executed = 0
        for index, action in enumerate(request.plan.actions, start=1):
            action_data = action.model_dump(by_alias=True)
            try:
                _validate_action(action)
                yield _sse(
                    "action_started",
                    {
                        "index": index,
                        "action": action_data,
                        "message": action.label or action.type,
                    },
                )
                _execute_action(action)
                executed += 1
                yield _sse(
                    "action_finished",
                    {
                        "index": index,
                        "action": action_data,
                        "executedActions": executed,
                        "message": action.label or action.type,
                    },
                )
            except Exception as exc:
                yield _sse(
                    "action_failed",
                    {
                        "index": index,
                        "action": action_data,
                        "executedActions": executed,
                        "message": str(exc),
                    },
                )
                return

        yield _sse(
            "run_finished",
            {
                "status": "ok",
                "message": "actions executed",
                "executedActions": executed,
            },
        )

    return StreamingResponse(generate(), media_type="text/event-stream")


def _validate_action(action: ActionStep) -> None:
    if action.type in {"move_mouse", "click", "double_click"}:
        if action.x is None or action.y is None:
            raise HTTPException(status_code=400, detail=f"{action.type} requires x and y")
        if abs(action.x) > 100000 or abs(action.y) > 100000:
            raise HTTPException(status_code=400, detail=f"{action.type} target is outside a reasonable desktop range")

    if action.type == "drag":
        if action.start_x is None or action.start_y is None or action.end_x is None or action.end_y is None:
            raise HTTPException(status_code=400, detail="drag requires startX, startY, endX, and endY")
        if max(abs(action.start_x), abs(action.start_y), abs(action.end_x), abs(action.end_y)) > 100000:
            raise HTTPException(status_code=400, detail="drag target is outside a reasonable desktop range")

    if action.type == "move_relative":
        if action.delta_x is None and action.delta_y is None:
            raise HTTPException(status_code=400, detail="move_relative requires deltaX or deltaY")
        if max(abs(action.delta_x or 0), abs(action.delta_y or 0)) > 2000:
            raise HTTPException(status_code=400, detail="move_relative delta is too large")

    if action.type == "scroll":
        if action.amount is None:
            raise HTTPException(status_code=400, detail="scroll requires amount")
        if abs(action.amount) > 2000:
            raise HTTPException(status_code=400, detail="scroll amount is too large")

    if action.type == "type_text":
        if not action.text:
            raise HTTPException(status_code=400, detail="type_text requires text")
        if len(action.text) > 300:
            raise HTTPException(status_code=400, detail="type_text is too long")

    if action.type == "press":
        _validate_key(action.key)

    if action.type == "hotkey":
        if not action.keys or len(action.keys) > 4:
            raise HTTPException(status_code=400, detail="hotkey requires 1-4 keys")
        for key in action.keys:
            _validate_key(key)

    if action.type == "wait_for" and not action.text:
        raise HTTPException(status_code=400, detail="wait_for requires text condition")

    if action.type == "activate_app" and not action.text:
        raise HTTPException(status_code=400, detail="activate_app requires app text")
    if action.type == "launch_app" and not action.text:
        raise HTTPException(status_code=400, detail="launch_app requires app name")


def _validate_key(key: str | None) -> None:
    if not key:
        raise HTTPException(status_code=400, detail="key is required")
    normalized = key.lower().strip()
    if normalized in ALLOWED_KEYS:
        return
    if re.fullmatch(r"f(?:[1-9]|1[0-2])", normalized):
        return
    if re.fullmatch(r"[a-z0-9]", normalized):
        return
    raise HTTPException(status_code=400, detail=f"key is not allowed: {key}")


def _serialize_ui_control(control) -> UiControl | None:
    try:
        rect = control.BoundingRectangle
        left = int(rect.left)
        top = int(rect.top)
        right = int(rect.right)
        bottom = int(rect.bottom)
    except Exception:
        return None

    if right <= left or bottom <= top:
        return None

    try:
        name = str(control.Name or "")
    except Exception:
        name = ""
    try:
        control_type = str(control.ControlTypeName or "")
    except Exception:
        control_type = ""
    try:
        automation_id = str(control.AutomationId or "")
    except Exception:
        automation_id = ""
    try:
        class_name = str(control.ClassName or "")
    except Exception:
        class_name = ""

    return UiControl(
        name=name,
        control_type=control_type,
        automation_id=automation_id,
        class_name=class_name,
        bounds=[left, top, right, bottom],
        center_x=(left + right) / 2,
        center_y=(top + bottom) / 2,
    )


def _collect_visible_controls(root, max_depth: int = 6, max_results: int = 80) -> list[dict[str, object]]:
    if root is None:
        return []

    preferred_types = {
        "buttoncontrol",
        "editcontrol",
        "comboboxcontrol",
        "checkboxcontrol",
        "radiobuttoncontrol",
        "tabitemcontrol",
        "menuitemcontrol",
        "hyperlinkcontrol",
        "documentcontrol",
    }
    results: list[dict[str, object]] = []
    visited = 0

    def visit(control, depth: int) -> None:
        nonlocal visited
        if control is None or depth > max_depth or visited > 800 or len(results) >= max_results:
            return
        visited += 1

        ui_control = _serialize_ui_control(control)
        if ui_control is not None:
            control_type = _normalize_text(ui_control.control_type)
            has_identity = bool(ui_control.name or ui_control.automation_id)
            if control_type in preferred_types and has_identity:
                results.append(
                    {
                        "name": ui_control.name,
                        "control_type": ui_control.control_type,
                        "automation_id": ui_control.automation_id,
                        "class_name": ui_control.class_name,
                        "bounds": ui_control.bounds,
                        "center_x": ui_control.center_x,
                        "center_y": ui_control.center_y,
                    }
                )

        try:
            children = control.GetChildren()
        except Exception:
            return

        for child in children:
            visit(child, depth + 1)

    visit(root, 0)
    return results


def _score_control(query: str, control: UiControl, preferred_types: set[str]) -> int:
    query_text = _normalize_query(query)
    if not query_text:
        return 0

    name = _normalize_text(control.name)
    automation_id = _normalize_text(control.automation_id)
    class_name = _normalize_text(control.class_name)
    control_type = _normalize_text(control.control_type)
    haystack = " ".join(part for part in [name, automation_id, class_name, control_type] if part)
    score = 0

    if preferred_types and control_type in preferred_types:
        score += 35
    elif preferred_types:
        score -= 10

    if query_text == name:
        score += 100
    elif query_text and query_text in name:
        score += 80
    elif query_text and query_text in haystack:
        score += 55

    query_words = [word for word in query_text.split() if len(word) > 1]
    if query_words:
        matched_words = sum(1 for word in query_words if word in haystack)
        score += int((matched_words / len(query_words)) * 45)

    if _looks_like_text_field(query_text) and control_type in {"editcontrol", "documentcontrol", "comboboxcontrol"}:
        score += 35
    if control_type in {"editcontrol", "buttoncontrol", "comboboxcontrol", "hyperlinkcontrol"}:
        score += 5

    return max(score, 0)


def _normalize_query(text: str) -> str:
    normalized = _normalize_text(text)
    normalized = re.sub(r"\b(?:field|box|input|textbox|text box|button|control)\b", " ", normalized)
    normalized = re.sub(r"\s+", " ", normalized).strip()
    aliases = {
        "url": "address",
        "location": "address",
        "website": "address",
    }
    return aliases.get(normalized, normalized)


def _normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", text.lower())).strip()


def _looks_like_text_field(query: str) -> bool:
    return bool(
        re.search(
            r"\b(search|address|url|email|password|user|username|name|field|box|input|message|comment)\b",
            query,
            re.IGNORECASE,
        )
    )


def _execute_action(action: ActionStep) -> None:
    duration = max(0, min(action.duration_ms or 0, 2000)) / 1000

    if action.type == "move_mouse":
        pyautogui.moveTo(action.x, action.y, duration=duration)
    elif action.type == "move_relative":
        pyautogui.moveRel(action.delta_x or 0, action.delta_y or 0, duration=duration)
    elif action.type == "click":
        pyautogui.click(action.x, action.y, button=action.button)
        time.sleep(0.25)
    elif action.type == "double_click":
        pyautogui.doubleClick(action.x, action.y, button=action.button, interval=0.12)
        time.sleep(0.30)
    elif action.type == "drag":
        _win32_drag(
            int(round(action.start_x)),
            int(round(action.start_y)),
            int(round(action.end_x)),
            int(round(action.end_y)),
            action.button,
            duration or 0.7,
        )
    elif action.type == "type_text":
        pyautogui.write(action.text, interval=0.01)
    elif action.type == "press":
        pyautogui.press(action.key)
    elif action.type == "hotkey":
        pyautogui.hotkey(*action.keys)
    elif action.type == "scroll":
        pyautogui.scroll(action.amount or 0, x=action.x, y=action.y)
    elif action.type == "wait":
        time.sleep(max(0, min(action.duration_ms or 250, 5000)) / 1000)
    elif action.type == "wait_for":
        _wait_for_condition(action.text or "", action.duration_ms or 2500)
    elif action.type == "activate_app":
        _activate_app_window(action.text or "")
    elif action.type == "launch_app":
        _launch_app(action.text or "")


def _wait_for_condition(condition: str, timeout_ms: int) -> None:
    deadline = time.monotonic() + max(50, min(timeout_ms, 10000)) / 1000
    normalized = _normalize_text(condition)
    while time.monotonic() < deadline:
        if _condition_is_ready(normalized):
            return
        time.sleep(0.05)


def _condition_is_ready(condition: str) -> bool:
    if condition.startswith("active window contains "):
        needle = condition.removeprefix("active window contains ").strip()
        return bool(needle and _window_matches_app(_active_window_text(), _normalize_app_name(needle)))
    if condition == "focused element exists":
        return _focused_element_exists()
    if condition == "document control appears":
        return _active_window_has_control_type("DocumentControl")
    return False


def _activate_app_window(app_name: str) -> None:
    if auto is None:
        raise RuntimeError("uiautomation is not available")
    target = _normalize_app_name(app_name)
    try:
        root = auto.GetRootControl()
        candidates = root.GetChildren()
    except Exception as exc:
        raise RuntimeError(f"could not enumerate windows: {exc}") from exc

    for control in candidates:
        try:
            text = _normalize_text(
                " ".join(
                    [
                        str(control.Name or ""),
                        str(control.ClassName or ""),
                        str(control.AutomationId or ""),
                        str(control.ControlTypeName or ""),
                    ]
                )
            )
            if _window_matches_app(text, target):
                try:
                    control.SetActive()
                except Exception:
                    pass
                try:
                    control.SetFocus()
                except Exception:
                    pass
                time.sleep(0.15)
                if _window_matches_app(_active_window_text(), target):
                    return
        except Exception:
            continue

    raise RuntimeError(f"could not activate {app_name}")


def _normalize_app_name(app_name: str) -> str:
    normalized = _normalize_text(app_name)
    aliases = {
        "fire fox": "firefox",
        "mozilla firefox": "firefox",
        "google chrome": "chrome",
        "microsoft edge": "edge",
        "browser": "firefox",
    }
    return aliases.get(normalized, normalized)


def _window_matches_app(window_text: str, app_name: str) -> bool:
    if app_name == "firefox":
        return "firefox" in window_text or "mozilla" in window_text
    if app_name == "chrome":
        return "chrome" in window_text
    if app_name == "edge":
        return "edge" in window_text or "msedge" in window_text
    return bool(app_name and app_name in window_text)


def _active_window_text() -> str:
    if auto is None:
        return ""
    try:
        control = auto.GetForegroundControl()
        parts = [
            str(control.Name or ""),
            str(control.ClassName or ""),
            str(control.AutomationId or ""),
            str(control.ControlTypeName or ""),
        ]
        return _normalize_text(" ".join(parts))
    except Exception:
        return ""


def _focused_element_exists() -> bool:
    if auto is None:
        return False
    try:
        control = auto.GetFocusedControl()
        rect = getattr(control, "BoundingRectangle", None)
        return bool(control and rect and rect.width() > 0 and rect.height() > 0)
    except Exception:
        return False


def _active_window_has_control_type(control_type: str) -> bool:
    if auto is None:
        return False
    try:
        target = _normalize_text(control_type)
        stack = [auto.GetForegroundControl()]
        inspected = 0
        while stack:
            inspected += 1
            if inspected > 200:
                return False
            control = stack.pop()
            try:
                if _normalize_text(control.ControlTypeName or "") == target:
                    return True
                stack.extend(control.GetChildren()[:20])
            except Exception:
                continue
        return False
    except Exception:
        return False


def _win32_drag(start_x: int, start_y: int, end_x: int, end_y: int, button: str, duration: float) -> None:
    down_flag = MOUSEEVENTF_RIGHTDOWN if button == "right" else MOUSEEVENTF_LEFTDOWN
    up_flag = MOUSEEVENTF_RIGHTUP if button == "right" else MOUSEEVENTF_LEFTUP
    steps = max(12, min(80, int(duration * 60)))

    ctypes.windll.user32.SetCursorPos(start_x, start_y)
    time.sleep(0.12)
    ctypes.windll.user32.mouse_event(down_flag, 0, 0, 0, 0)
    time.sleep(0.25)

    try:
        for index in range(1, steps + 1):
            t = index / steps
            x = round(start_x + (end_x - start_x) * t)
            y = round(start_y + (end_y - start_y) * t)
            ctypes.windll.user32.SetCursorPos(x, y)
            ctypes.windll.user32.mouse_event(MOUSEEVENTF_MOVE, 0, 0, 0, 0)
            time.sleep(duration / steps)
        time.sleep(0.18)
    finally:
        ctypes.windll.user32.mouse_event(up_flag, 0, 0, 0, 0)
        time.sleep(0.08)


def _sse(event_type: str, data: dict[str, object]) -> str:
    return f"event: {event_type}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"


APP_ALIASES: dict[str, list[str]] = {
    "firefox": ["firefox.exe", "Mozilla Firefox"],
    "mozilla firefox": ["firefox.exe", "Mozilla Firefox"],
    "chrome": ["chrome.exe", "Google Chrome"],
    "google chrome": ["chrome.exe", "Google Chrome"],
    "edge": ["msedge.exe", "Microsoft Edge"],
    "microsoft edge": ["msedge.exe", "Microsoft Edge"],
    "notepad": ["notepad.exe"],
    "calculator": ["calc.exe"],
    "calc": ["calc.exe"],
    "paint": ["mspaint.exe"],
    "microsoft paint": ["mspaint.exe"],
    "ms paint": ["mspaint.exe"],
    "mspaint": ["mspaint.exe"],
    "explorer": ["explorer.exe"],
    "file explorer": ["explorer.exe"],
    "settings": ["ms-settings:"],
    "windows settings": ["ms-settings:"],
    "terminal": ["wt.exe", "Windows Terminal"],
    "windows terminal": ["wt.exe", "Windows Terminal"],
    "powershell": ["pwsh.exe", "powershell.exe"],
    "cmd": ["cmd.exe"],
    "command prompt": ["cmd.exe"],
    "task manager": ["taskmgr.exe"],
    "snipping tool": ["snippingtool.exe"],
    "vscode": ["Code.exe", "Visual Studio Code"],
    "vs code": ["Code.exe", "Visual Studio Code"],
    "visual studio code": ["Code.exe", "Visual Studio Code"],
}

_START_APPS_CACHE: tuple[float, list[tuple[str, str]]] | None = None
_START_APPS_TTL_SECONDS = 300.0


def _launch_app(app_name: str) -> None:
    raw = app_name.strip()
    if not raw:
        raise RuntimeError("launch_app requires a non-empty app name")

    # 1. If already open, bring the existing window to the foreground.
    try:
        _activate_app_window(raw)
        return
    except Exception:
        pass

    normalized = _normalize_app_name(raw)
    stripped_vendor = re.sub(r"^(?:microsoft|windows|ms)\s+", "", normalized).strip()
    candidates = list(APP_ALIASES.get(normalized, []))
    if stripped_vendor and stripped_vendor != normalized:
        for item in APP_ALIASES.get(stripped_vendor, []):
            if item not in candidates:
                candidates.append(item)
    if raw not in candidates:
        candidates.append(raw)
    if stripped_vendor and stripped_vendor not in candidates:
        candidates.append(stripped_vendor)
    if not normalized.endswith(".exe"):
        candidates.append(f"{normalized}.exe")
    if stripped_vendor and stripped_vendor != normalized and not stripped_vendor.endswith(".exe"):
        candidates.append(f"{stripped_vendor}.exe")

    # 2. URI schemes (e.g. ms-settings:) or executables on PATH / App Paths registry.
    for candidate in candidates:
        if candidate.endswith(":"):
            os.startfile(candidate)
            return
        found = shutil.which(candidate)
        if found:
            subprocess.Popen([found], close_fds=True)
            return
        reg_path = _resolve_registry_app_path(candidate)
        if reg_path and Path(reg_path).exists():
            subprocess.Popen([reg_path], close_fds=True)
            return

    # 3. Installed Start Menu .lnk shortcuts (exact or partial stem match).
    shortcut = _find_start_menu_shortcut(normalized, candidates)
    if shortcut is not None:
        os.startfile(str(shortcut))
        return

    # 4. Windows Store / MSIX / UWP apps via Get-StartApps + shell:AppsFolder.
    app_id = _find_start_app_id(normalized, stripped_vendor, candidates)
    if app_id:
        subprocess.Popen(["explorer.exe", f"shell:AppsFolder\\{app_id}"], close_fds=True)
        return

    raise RuntimeError(f"Could not find installed application '{raw}'.")


def _load_start_apps() -> list[tuple[str, str]]:
    global _START_APPS_CACHE
    now = time.monotonic()
    if _START_APPS_CACHE is not None and (now - _START_APPS_CACHE[0]) < _START_APPS_TTL_SECONDS:
        return _START_APPS_CACHE[1]

    try:
        completed = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-Command",
                "Get-StartApps | ConvertTo-Json -Compress",
            ],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
        if completed.returncode != 0 or not completed.stdout.strip():
            return []
        parsed = json.loads(completed.stdout)
        items = parsed if isinstance(parsed, list) else [parsed]
        apps: list[tuple[str, str]] = []
        for entry in items:
            if not isinstance(entry, dict):
                continue
            name = _normalize_text(str(entry.get("Name") or ""))
            app_id = str(entry.get("AppID") or "").strip()
            if name and app_id:
                apps.append((name, app_id))
        _START_APPS_CACHE = (now, apps)
        return apps
    except Exception:
        return []


def _find_start_app_id(normalized_target: str, stripped_vendor: str, candidates: list[str]) -> str | None:
    needles = {
        _normalize_text(normalized_target),
        _normalize_text(stripped_vendor),
        *(_normalize_text(c.removesuffix(".exe")) for c in candidates),
    }
    needles.discard("")
    apps = _load_start_apps()
    partial_match: str | None = None
    for name, app_id in apps:
        if name in needles:
            return app_id
        if partial_match is None and any(n in name for n in needles if len(n) >= 3):
            partial_match = app_id
    return partial_match


def _resolve_registry_app_path(exe_name: str) -> str:
    if not exe_name.lower().endswith(".exe"):
        exe_name = f"{exe_name}.exe"
    subkey = rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe_name}"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, subkey) as key:
                value, _ = winreg.QueryValueEx(key, None)
                if isinstance(value, str) and value.strip():
                    return value.strip().strip('"')
        except OSError:
            continue
    return ""


def _find_start_menu_shortcut(normalized_target: str, candidates: list[str]) -> Path | None:
    roots = [
        Path(os.environ.get("PROGRAMDATA", r"C:\ProgramData")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
        Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs",
    ]
    needles = {_normalize_text(normalized_target)} | {_normalize_text(c.removesuffix(".exe")) for c in candidates}
    needles.discard("")
    partial_match: Path | None = None
    for root in roots:
        if not root.exists():
            continue
        for lnk in root.rglob("*.lnk"):
            stem = _normalize_text(lnk.stem)
            if stem in needles:
                return lnk
            if partial_match is None and any(n in stem for n in needles if len(n) >= 3):
                partial_match = lnk
    return partial_match
