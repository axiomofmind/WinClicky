import json
import re
from urllib.parse import quote_plus

import httpx

from . import http_client, observation_cache
from .config import settings
from .schemas import (
    ActionPlan,
    ActionStep,
    ChatRequest,
    FindControlRequest,
    FindControlResponse,
    LocateRequest,
    LocateResult,
    TaskPlan,
    TaskStep,
)
from .text_cleaning import clean_model_text

PLAN_JSON_SCHEMA: dict[str, object] = {
    "type": "object",
    "properties": {
        "summary": {"type": "string"},
        "steps": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "type": {
                        "type": "string",
                        "enum": [
                            "launch_app",
                            "activate_app",
                            "open_url",
                            "web_search",
                            "hotkey",
                            "press",
                            "type_text",
                            "scroll",
                            "wait",
                            "click_target",
                        ],
                    },
                    "app": {"type": "string"},
                    "url": {"type": "string"},
                    "query": {"type": "string"},
                    "text": {"type": "string"},
                    "key": {"type": "string"},
                    "keys": {"type": "array", "items": {"type": "string"}},
                    "amount": {"type": "integer"},
                    "durationMs": {"type": "integer"},
                    "target": {"type": "string"},
                },
                "required": ["type"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["summary", "steps"],
    "additionalProperties": False,
}

SYSTEM_PROMPT = (
    "You are the structured desktop action planner for WinClicky on Windows.\n"
    "Decompose the user's request into ALL required steps in exact order.\n"
    "Never drop the second or third action in a multi-step command.\n"
    "Only include steps the user actually asked for; never invent apps or URLs not mentioned.\n"
    "Never emit launch_app or activate_app for the app that is already the Active window.\n"
    "Return ONLY valid JSON matching the schema.\n\n"
    "Tools:\n"
    "- launch_app: {\"type\": \"launch_app\", \"app\": \"notepad\"} (opens or focuses an app directly)\n"
    "- activate_app: {\"type\": \"activate_app\", \"text\": \"firefox\"}\n"
    "- open_url: {\"type\": \"open_url\", \"url\": \"github.com\", \"app\": \"firefox\"}\n"
    "- web_search: {\"type\": \"web_search\", \"query\": \"rust tutorials\", \"app\": \"firefox\"}\n"
    "- hotkey: {\"type\": \"hotkey\", \"keys\": [\"ctrl\", \"c\"]}\n"
    "- press: {\"type\": \"press\", \"key\": \"enter\"}\n"
    "- type_text: {\"type\": \"type_text\", \"text\": \"hello world\"}\n"
    "- scroll: {\"type\": \"scroll\", \"amount\": -3} (negative=down, positive=up)\n"
    "- wait: {\"type\": \"wait\", \"durationMs\": 500}\n"
    "- click_target: {\"type\": \"click_target\", \"target\": \"Export\"}\n\n"
    "Examples:\n"
    "User: open notepad and type hello world\n"
    "{\"summary\": \"Open Notepad and type hello world.\", \"steps\": ["
    "{\"type\": \"launch_app\", \"app\": \"notepad\"}, "
    "{\"type\": \"type_text\", \"text\": \"hello world\"}]}\n\n"
    "User: click search box and type funny cats\n"
    "{\"summary\": \"Click search box and type funny cats.\", \"steps\": ["
    "{\"type\": \"click_target\", \"target\": \"search box\"}, "
    "{\"type\": \"type_text\", \"text\": \"funny cats\"}]}\n\n"
    "User: copy this and paste it in notepad\n"
    "{\"summary\": \"Copy selection and paste in Notepad.\", \"steps\": ["
    "{\"type\": \"hotkey\", \"keys\": [\"ctrl\", \"c\"]}, "
    "{\"type\": \"launch_app\", \"app\": \"notepad\"}, "
    "{\"type\": \"hotkey\", \"keys\": [\"ctrl\", \"v\"]}]}\n\n"
    "User: open calculator and type 2 plus 2\n"
    "{\"summary\": \"Open Calculator and compute 2+2.\", \"steps\": ["
    "{\"type\": \"launch_app\", \"app\": \"calculator\"}, "
    "{\"type\": \"type_text\", \"text\": \"2+2\"}, "
    "{\"type\": \"press\", \"key\": \"enter\"}]}\n\n"
    "User: click Post button and press enter\n"
    "{\"summary\": \"Click Post button and press Enter.\", \"steps\": ["
    "{\"type\": \"click_target\", \"target\": \"Post button\"}, "
    "{\"type\": \"press\", \"key\": \"enter\"}]}\n"
)


async def plan_with_llm(
    request: ChatRequest,
    desktop_context: dict[str, object] | None = None,
) -> TaskPlan | None:
    prompt = request.user_prompt.strip()
    if not prompt:
        return None

    active_window = _active_window_summary(desktop_context)
    direct = _try_click_and_type_plan(prompt)
    if direct is not None:
        parsed = direct
    else:
        user_content = (
            f"Active window: {active_window}\n"
            f"User: {prompt}"
        )
        payload = {
            "model": settings.llama_model,
            "stream": False,
            "temperature": 0.0,
            "max_tokens": 320,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "winclicky_action_plan",
                    "strict": True,
                    "schema": PLAN_JSON_SCHEMA,
                },
            },
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_content},
            ],
        }

        try:
            response = await http_client.get_client().post(
                f"{settings.llama_server_url.rstrip('/')}/v1/chat/completions",
                json=payload,
                timeout=25.0,
            )
            response.raise_for_status()
            raw_text = str(response.json()["choices"][0]["message"]["content"]).strip()
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError):
            return None

        parsed = _parse_json_object(clean_model_text(raw_text))
    raw_steps = parsed.get("steps")
    if not isinstance(raw_steps, list) or not raw_steps:
        return None

    actions: list[ActionStep] = []
    used_screenshot_coords = False
    used_screen_coords = False
    winclicky_active = "winclicky" in active_window.lower() or "winlocalclicky" in active_window.lower()
    total_raw_steps = len(raw_steps)
    for idx, item in enumerate(raw_steps):
        if not isinstance(item, dict):
            continue
        has_more_steps = idx < total_raw_steps - 1
        expanded, coord_space = await _expand_step(
            item,
            request=request,
            skip_uia_click=winclicky_active,
            has_more_steps=has_more_steps,
        )
        if expanded is None:
            return None
        if coord_space == "screenshot":
            used_screenshot_coords = True
        elif coord_space == "screen":
            used_screen_coords = True
        if used_screenshot_coords and used_screen_coords:
            return None
        actions.extend(expanded)
        if len(actions) > settings.action_max_steps:
            actions = actions[: settings.action_max_steps]
            break

    if not actions:
        return None

    summary = str(parsed.get("summary") or f"Run {prompt}").strip()
    plan = ActionPlan(
        summary=summary,
        actions=actions,
        requiresConfirmation=settings.action_require_confirmation,
        coordinateSpace="screenshot" if used_screenshot_coords else "screen",
        source="router-llm-planner",
    )
    return TaskPlan(
        goal=summary,
        intent="llm_multi_step",
        confidence=0.85,
        statusText=summary if summary.endswith(".") else f"{summary}.",
        steps=[
            TaskStep(
                type="llm_plan",
                label=summary,
                actionPlan=plan,
            )
        ],
    )


async def _expand_step(
    item: dict[str, object],
    request: ChatRequest | None = None,
    skip_uia_click: bool = False,
    has_more_steps: bool = False,
) -> tuple[list[ActionStep] | None, str | None]:
    step_type = str(item.get("type") or "").strip().lower()

    if step_type in {"launch_app", "open_app"}:
        app = str(item.get("app") or item.get("text") or "").strip()
        if not app:
            return [], None
        return [
            ActionStep(type="launch_app", text=app, label=f"launch {app}"),
            ActionStep(
                type="wait_for",
                text=f"active window contains {app}",
                duration_ms=2500,
                label=f"wait for {app}",
            ),
        ], None

    if step_type == "open_url":
        url = str(item.get("url") or item.get("text") or "").strip()
        if not url:
            return [], None
        app = str(item.get("app") or "firefox").strip()
        return [
            ActionStep(type="launch_app", text=app, label=f"launch {app}"),
            ActionStep(
                type="wait_for",
                text=f"active window contains {app}",
                duration_ms=2500,
                label=f"wait for {app}",
            ),
            ActionStep(type="hotkey", keys=["ctrl", "l"], label="focus address bar"),
            ActionStep(type="type_text", text=url, label=f'type "{url}"'),
            ActionStep(type="press", key="enter", label="press Enter"),
        ], None

    if step_type == "web_search":
        query = str(item.get("query") or item.get("text") or "").strip()
        if not query:
            return [], None
        app = str(item.get("app") or "firefox").strip()
        search_url = f"https://www.google.com/search?q={quote_plus(query)}"
        return [
            ActionStep(type="launch_app", text=app, label=f"launch {app}"),
            ActionStep(
                type="wait_for",
                text=f"active window contains {app}",
                duration_ms=2500,
                label=f"wait for {app}",
            ),
            ActionStep(type="hotkey", keys=["ctrl", "l"], label="focus address bar"),
            ActionStep(type="type_text", text=search_url, label=f'search "{query}"'),
            ActionStep(type="press", key="enter", label="press Enter"),
        ], None

    if step_type == "activate_app":
        text = str(item.get("text") or item.get("app") or "").strip()
        if not text:
            return [], None
        return [
            ActionStep(type="activate_app", text=text, label=f"activate {text}"),
            ActionStep(
                type="wait_for",
                text=f"active window contains {text}",
                duration_ms=1500,
                label=f"wait for {text}",
            ),
        ], None

    if step_type == "hotkey":
        raw_keys = item.get("keys")
        if isinstance(raw_keys, list):
            keys = [str(k).strip().lower() for k in raw_keys if str(k).strip()]
            if keys:
                return [ActionStep(type="hotkey", keys=keys, label=f"hotkey {'+'.join(keys)}")], None
        return [], None

    if step_type == "press":
        key = str(item.get("key") or "").strip().lower()
        if not key:
            return [], None
        return [ActionStep(type="press", key=key, label=f"press {key}")], None

    if step_type == "type_text":
        text = str(item.get("text") or "")
        if not text:
            return [], None
        return [ActionStep(type="type_text", text=text, label=f'type "{text}"')], None

    if step_type == "scroll":
        try:
            amount = int(item.get("amount") or -3)
        except (TypeError, ValueError):
            amount = -3
        amount = max(-20, min(20, amount)) or -3
        return [ActionStep(type="scroll", amount=amount, label=f"scroll {amount}")], None

    if step_type == "wait":
        try:
            ms = int(item.get("durationMs") or item.get("duration_ms") or 500)
        except (TypeError, ValueError):
            ms = 500
        ms = max(100, min(5000, ms))
        return [ActionStep(type="wait", duration_ms=ms, label=f"wait {ms}ms")], None

    if step_type == "click_target":
        target = str(item.get("target") or item.get("text") or "").strip()
        if not target:
            return None, None
        control = None if skip_uia_click else await _resolve_uia_control(target)
        coord_space = "screen"
        if control is None and request is not None:
            control = await _resolve_locate_control(request, target)
            coord_space = "screenshot"
        if control is None:
            return None, None
        steps = [
            ActionStep(
                type="click",
                x=control[0],
                y=control[1],
                label=f"click {target}",
            )
        ]
        if has_more_steps:
            steps.append(ActionStep(type="wait", duration_ms=180, label="wait for focus"))
        return steps, coord_space

    return [], None


async def _resolve_uia_control(query: str) -> tuple[float, float] | None:
    req = FindControlRequest(query=query, control_types=[], max_depth=8, max_results=5)
    try:
        response = await http_client.get_client().post(
            f"{settings.desktop_action_url.rstrip('/')}/find-control",
            json=req.model_dump(by_alias=True),
            timeout=3.0,
        )
        response.raise_for_status()
        result = FindControlResponse.model_validate(response.json())
    except Exception:
        return None

    if not result.found or not result.control or result.control.center_x is None or result.control.center_y is None:
        return None

    # Hand off ambiguous duplicate UIA matches to Locate3b visual grounding.
    top = result.control
    for other in result.matches[1:]:
        if other.center_x is None or other.center_y is None:
            continue
        if abs(top.score - other.score) <= 5:
            dist = ((top.center_x - other.center_x) ** 2 + (top.center_y - other.center_y) ** 2) ** 0.5
            if dist > 40.0:
                return None

    return float(top.center_x), float(top.center_y)


async def _resolve_locate_control(request: ChatRequest, target: str) -> tuple[float, float] | None:
    if not request.use_locate or not request.screens:
        return None
    screen = request.screens[0]
    cache_key = observation_cache.locate_key(screen, target)
    cached = observation_cache.get(cache_key)
    result: LocateResult | None = None
    if isinstance(cached, dict):
        observation_cache.record_cache_hit("locate", cache_key)
        result = LocateResult.model_validate(cached)
    else:
        locate_req = LocateRequest(
            target=target,
            image_base64=screen.base64,
            mime_type=screen.mime_type,
            mode=settings.locate_default_mode,
            generation_mode=settings.locate_default_generation_mode,
            max_new_tokens=settings.locate_default_max_tokens,
            temperature=settings.locate_default_temperature,
        )
        try:
            response = await http_client.get_client().post(
                f"{settings.locate_server_url.rstrip('/')}/locate",
                json=locate_req.model_dump(),
                timeout=180.0,
            )
            response.raise_for_status()
            result = LocateResult.model_validate(response.json())
            observation_cache.set_value(
                cache_key,
                result.model_dump(),
                observation_cache.LOCATE_TTL_SECONDS,
            )
        except Exception:
            return None

    if result.points:
        pt = result.points[0]
        return float(pt.x), float(pt.y)
    if result.boxes:
        box = result.boxes[0]
        return float((box.x1 + box.x2) / 2.0), float((box.y1 + box.y2) / 2.0)
    return None


def _try_click_and_type_plan(prompt: str) -> dict[str, object] | None:
    match = re.match(
        r"^\s*(?:please\s+)?click(?:\s+on)?\s+(?P<target>.+?)\s*(?:,|\s+and|\s+then)\s*(?:type|write|enter)\s+(?P<text>.+?)\s*$",
        prompt,
        re.IGNORECASE,
    )
    if not match:
        return None
    target = match.group("target").strip(" \"'.,")
    text = match.group("text").strip()
    press_enter = False
    enter_match = re.search(r"\s*(?:,|\s+and|\s+then)\s*(?:press|hit)\s+enter\s*[.!?]*$", text, re.IGNORECASE)
    if enter_match:
        press_enter = True
        text = text[: enter_match.start()].strip()
    text = text.strip("\"'").rstrip(".")
    if not target or not text:
        return None
    steps: list[dict[str, object]] = [
        {"type": "click_target", "target": target},
        {"type": "type_text", "text": text},
    ]
    if press_enter:
        steps.append({"type": "press", "key": "enter"})
    return {
        "summary": f"Click {target} and type {text}.",
        "steps": steps,
    }


def _active_window_summary(desktop_context: dict[str, object] | None) -> str:
    if not isinstance(desktop_context, dict):
        return "unknown"
    win = desktop_context.get("active_window")
    if isinstance(win, dict):
        name = str(win.get("name") or "").strip()
        cls = str(win.get("class_name") or "").strip()
        if name or cls:
            return f"{name} ({cls})".strip()
    return "unknown"


def _parse_json_object(text: str) -> dict[str, object]:
    try:
        value = json.loads(text)
        return value if isinstance(value, dict) else {}
    except json.JSONDecodeError:
        pass
    match = re.search(r"\{.*\}", text, flags=re.DOTALL)
    if not match:
        return {}
    try:
        value = json.loads(match.group(0))
        return value if isinstance(value, dict) else {}
    except json.JSONDecodeError:
        return {}
