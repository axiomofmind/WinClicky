import re

import httpx
from fastapi import APIRouter, HTTPException

from .config import settings
from . import http_client, observation_cache
from .schemas import (
    ActionPlan,
    ActionStep,
    ChatRequest,
    ChatResponse,
    FindControlRequest,
    FindControlResponse,
    LocateRequest,
    LocateResult,
    Point,
    UiControl,
    VisionAnalyzeResponse,
)
from .text_cleaning import clean_model_text, clean_spoken_text
from .vision import analyze_screen

router = APIRouter()

POINT_TAG_RE = re.compile(
    r"\[POINT:(?:none|(\d+(?:\.\d+)?)\s*,\s*(\d+(?:\.\d+)?)(?::([^\]:]+))?(?::screen(\d+))?)\]\s*$",
    re.IGNORECASE,
)
LOCATE_INTENT_RE = re.compile(
    r"\b("
    r"where|find|locate|point|show me|click|press|select|open|"
    r"move|hover|cursor|mouse|pointer|"
    r"button|checkbox|menu|tab|field|node|icon|window|control|"
    r"what should i click|where do i|which .*?(button|node|control|field)"
    r")\b",
    re.IGNORECASE,
)
SCREEN_ANALYSIS_INTENT_RE = re.compile(
    r"\b("
    r"what (am i looking at|is on|does .* mean)|"
    r"what (program|app|application|window) .* (open|up|showing|running)|"
    r"what .* have (open|up)|"
    r"currently have (open|up)|active window|foreground window|"
    r"describe|summarize|analy[sz]e|screen|screenshot|visible|read|"
    r"error|dialog|warning|why|fields?|settings|state"
    r")\b",
    re.IGNORECASE,
)
QUESTION_START_RE = re.compile(r"^\s*(what|which|who|where|why|how|is|are|do|does|can|could)\b", re.IGNORECASE)
ACTION_INTENT_RE = re.compile(
    r"\b(click|double[- ]?click|drag|type|write|enter|press|hit|hotkey|scroll|search|submit|run|open|close|select|move|hover|wait|pause|delete|clear|erase|backspace)\b",
    re.IGNORECASE,
)
TYPE_TEXT_RE = re.compile(
    r"\b(?:type|write|enter|search for)\s+(?:the\s+text\s+)?[\"']?([^\"'\n]+?)[\"']?(?:\s+(?:then|and|press|hit)\b|$)",
    re.IGNORECASE,
)
PRESS_KEY_RE = re.compile(r"\b(?:press|hit)\s+([a-z0-9+_\- ]+)\b", re.IGNORECASE)
DIRECTION_RE = re.compile(r"\b(up|down|left|right)\b", re.IGNORECASE)

@router.post("/chat", response_model=ChatResponse)
async def chat(request: ChatRequest) -> ChatResponse:
    locate_result = None
    action_plan = try_build_fast_action_plan(request)
    if action_plan is None:
        action_plan = await _maybe_build_uia_type_action_plan(request)
    if action_plan is None:
        action_plan = _maybe_build_keyboard_type_action_plan(request)
    if action_plan is None:
        action_plan = _maybe_build_context_click_action_plan(request)
    if action_plan is None:
        action_plan = await _maybe_build_uia_target_action_plan(request)
    if action_plan is None:
        locate_result = await _maybe_locate(request)
        action_plan = await _maybe_build_action_plan(request, locate_result)
    vision_result = await _maybe_analyze_screen(request, locate_result, action_plan)
    if action_plan and action_plan.actions:
        raw_model_text = ""
        model_text = _deterministic_action_response(
            action_plan,
            _point_from_locate(locate_result) or _point_from_action_plan(action_plan),
        )
    elif vision_result and vision_result.summary and _is_screen_analysis_question(request.user_prompt):
        raw_model_text = ""
        model_text = f"{vision_result.summary.rstrip('.')}." + " [POINT:none]"
    else:
        raw_model_text = await _call_llama(request, locate_result, vision_result, action_plan)
        model_text = clean_model_text(raw_model_text)
    spoken_text, parsed_point = _strip_point_tag(model_text)
    spoken_text = clean_spoken_text(spoken_text)

    point = parsed_point or _point_from_locate(locate_result) or _point_from_action_plan(action_plan)
    if not POINT_TAG_RE.search(model_text):
        if point:
            model_text = f"{model_text.rstrip()} [POINT:{round(point.x)},{round(point.y)}:{point.label or 'target'}]"
        else:
            model_text = f"{model_text.rstrip()} [POINT:none]"
        spoken_text, parsed_point = _strip_point_tag(model_text)
        spoken_text = clean_spoken_text(spoken_text)
        point = parsed_point or point

    return ChatResponse(
        text=model_text,
        spoken_text=spoken_text,
        point=point,
        locate=locate_result,
        vision=vision_result,
        action_plan=action_plan,
        raw_model_text=raw_model_text,
    )


async def _maybe_locate(request: ChatRequest) -> LocateResult | None:
    if not request.use_locate or not request.screens:
        return None

    target = (request.locate_target or _infer_locate_target(request.user_prompt) or request.user_prompt).strip()
    if not target:
        return None
    if not request.locate_target and not _should_use_locate(request.user_prompt):
        return None

    return await _locate_target(
        request,
        _scope_locate_target(target, request.user_prompt),
        display_target=_display_locate_target(target, request.user_prompt),
    )


async def _locate_target(request: ChatRequest, target: str, display_target: str = "") -> LocateResult | None:
    if not request.screens:
        return None

    screen = request.screens[0]
    cache_key = observation_cache.locate_key(screen, target)
    cached = observation_cache.get(cache_key)
    if isinstance(cached, dict):
        observation_cache.record_cache_hit("locate", cache_key)
        result = LocateResult.model_validate(cached)
        if display_target:
            result.display_target = display_target
        return result

    locate_request = LocateRequest(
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
            json=locate_request.model_dump(),
            timeout=180.0,
        )
        response.raise_for_status()
    except httpx.HTTPError:
        return None

    result = LocateResult.model_validate(response.json())
    result.display_target = display_target or result.display_target
    observation_cache.set_value(
        cache_key,
        result.model_dump(),
        observation_cache.LOCATE_TTL_SECONDS,
    )
    return result


def _scope_locate_target(target: str, prompt: str) -> str:
    normalized_target = _normalize_target(target)
    normalized_prompt = _normalize_target(prompt)
    if _is_search_result_target(normalized_target, normalized_prompt):
        return (
            f"{target} in the visible Google/web search results page content; "
            "choose the first organic result link title, not the browser address bar, search box, tabs, toolbar, ads, or suggestions"
        )
    if not _is_generic_search_target(normalized_target):
        if _is_field_click_prompt(prompt):
            return (
                f"{target} editable input field or placeholder inside the active app/browser content; "
                "choose the center of the editable field, not surrounding article text, labels, toolbar, tabs, or taskbar"
            )
        return target
    if re.search(r"\b(taskbar|windows search|start menu|system tray)\b", normalized_prompt, re.IGNORECASE):
        return target

    if _is_search_field_click_prompt(prompt):
        field_target = _extract_search_field_target(prompt) or target
        return (
            f"{field_target} visible search input field or search box inside the active browser/page content; "
            "choose the center of the editable search field, not the browser address bar, tabs, toolbar, taskbar, or WinClicky toolbar"
        )

    if re.search(r"\b(google|browser|firefox|chrome|edge|web|page|site|url)\b", normalized_prompt, re.IGNORECASE):
        return (
            f"{target} inside the visible browser or web page content; "
            "ignore the Windows taskbar search box, Start menu, system tray, and WinClicky toolbar"
        )

    return (
        f"{target} inside the active application window; "
        "ignore the Windows taskbar search box, Start menu, system tray, and WinClicky toolbar"
    )


def _display_locate_target(target: str, prompt: str) -> str:
    normalized_target = _normalize_target(target)
    normalized_prompt = _normalize_target(prompt)
    if _is_search_result_target(normalized_target, normalized_prompt):
        ordinal = re.search(r"\b(first|1st|top|second|2nd|third|3rd)\b", f"{normalized_target} {normalized_prompt}", re.IGNORECASE)
        if ordinal:
            value = ordinal.group(1).lower()
            if value in {"1st", "top"}:
                value = "first"
            elif value == "2nd":
                value = "second"
            elif value == "3rd":
                value = "third"
            return f"{value} result"
        return "search result"
    if _is_search_field_click_prompt(prompt):
        return _extract_search_field_target(prompt) or target
    return target


async def _find_control(query: str, control_types: list[str] | None = None) -> FindControlResponse | None:
    query = query.strip()
    if not query:
        return None

    find_request = FindControlRequest(
        query=query,
        control_types=control_types or [],
        max_depth=8,
        max_results=5,
    )

    try:
        response = await http_client.get_client().post(
            f"{settings.desktop_action_url.rstrip('/')}/find-control",
            json=find_request.model_dump(by_alias=True),
            timeout=5.0,
        )
        response.raise_for_status()
    except httpx.HTTPError:
        return None

    return FindControlResponse.model_validate(response.json())


def _should_use_locate(prompt: str) -> bool:
    if _is_screen_analysis_question(prompt):
        return False
    if _extract_type_text(prompt) and not _extract_type_target(prompt) and not _has_explicit_target_action(prompt):
        return False
    if _is_browser_empty_space_click_prompt(prompt):
        return False
    if _is_scroll_prompt(prompt) or _is_relative_move_prompt(prompt):
        return False
    return bool(LOCATE_INTENT_RE.search(prompt) or _action_needs_locate(prompt))


async def _maybe_analyze_screen(
    request: ChatRequest,
    locate_result: LocateResult | None,
    action_plan: ActionPlan | None,
) -> VisionAnalyzeResponse | None:
    if not settings.vision_enabled or not request.screens:
        return None
    if not _should_use_vision(request.user_prompt, locate_result, action_plan):
        return None

    try:
        return await analyze_screen(
            prompt=(
                "Summarize only the screenshot details needed to answer this user request: "
                f"{request.user_prompt.strip()}"
            ),
            screen=request.screens[0],
        )
    except HTTPException:
        return None


def _should_use_vision(
    prompt: str,
    locate_result: LocateResult | None,
    action_plan: ActionPlan | None,
) -> bool:
    if _is_screen_analysis_question(prompt):
        return True
    if action_plan and action_plan.actions and locate_result and (locate_result.points or locate_result.boxes):
        return False
    if _is_target_finding_question(prompt) and locate_result and (locate_result.points or locate_result.boxes):
        return False
    if SCREEN_ANALYSIS_INTENT_RE.search(prompt):
        return True
    if _should_use_locate(prompt) and locate_result is not None and not locate_result.points and not locate_result.boxes:
        return True
    return False


async def _call_llama(
    request: ChatRequest,
    locate_result: LocateResult | None,
    vision_result: VisionAnalyzeResponse | None,
    action_plan: ActionPlan | None,
) -> str:
    messages: list[dict[str, str]] = [
        {
            "role": "system",
            "content": request.system_prompt or _default_system_prompt(),
        }
    ]
    for turn in request.conversation_history[-8:]:
        if turn.user:
            messages.append({"role": "user", "content": turn.user})
        if turn.assistant:
            messages.append({"role": "assistant", "content": turn.assistant})

    messages.append({"role": "user", "content": _build_user_context(request, locate_result, vision_result, action_plan)})

    payload = {
        "model": settings.llama_model,
        "stream": False,
        "temperature": settings.llama_default_temperature,
        "max_tokens": settings.llama_default_max_tokens,
        "messages": messages,
    }

    try:
        response = await http_client.get_client().post(
            f"{settings.llama_server_url.rstrip('/')}/v1/chat/completions",
            json=payload,
            timeout=240.0,
        )
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"llama-server request failed: {exc}") from exc

    data = response.json()
    try:
        return str(data["choices"][0]["message"]["content"]).strip()
    except (KeyError, IndexError, TypeError) as exc:
        raise HTTPException(status_code=502, detail="llama-server returned an unexpected response") from exc


def _build_user_context(
    request: ChatRequest,
    locate_result: LocateResult | None,
    vision_result: VisionAnalyzeResponse | None,
    action_plan: ActionPlan | None,
) -> str:
    parts = [f"User request: {request.user_prompt.strip()}"]
    if request.screens:
        screen = request.screens[0]
        parts.append(
            "Screenshot context: "
            f"{screen.label}, {screen.screenshot_width_pixels}x{screen.screenshot_height_pixels} pixels, "
            f"screen{screen.screen_number}."
        )
    if request.agent_context:
        context_lines = []
        if request.agent_context.active_task_summary:
            context_lines.append(f"active task={request.agent_context.active_task_summary}")
        if request.agent_context.last_transcript:
            context_lines.append(f"last transcript={request.agent_context.last_transcript}")
        if request.agent_context.last_screenshot:
            context_lines.append(f"last screenshot={request.agent_context.last_screenshot}")
        if request.agent_context.last_action_result:
            context_lines.append(f"last action={request.agent_context.last_action_result}")
        if request.agent_context.last_shell_result:
            context_lines.append(f"last shell={request.agent_context.last_shell_result}")
        if context_lines:
            parts.append("Compact agent context: " + "; ".join(context_lines))
    if locate_result:
        parts.append("Locate3b result:")
        if locate_result.points:
            point_lines = [
                f"- point x={round(point.x)} y={round(point.y)} label={point.label or locate_result.target}"
                for point in locate_result.points
            ]
            parts.extend(point_lines)
        if locate_result.boxes:
            box_lines = [
                f"- box x1={round(box.x1)} y1={round(box.y1)} x2={round(box.x2)} y2={round(box.y2)}"
                for box in locate_result.boxes
            ]
            parts.extend(box_lines)
        if not locate_result.points and not locate_result.boxes:
            parts.append("- no confident GUI target found")
    else:
        parts.append("No GUI locating was requested or no Locate3b result is available. Do not invent coordinates.")

    if vision_result:
        parts.append("Gemma 4 screen analysis:")
        parts.append(vision_result.summary)

    if action_plan and action_plan.actions:
        parts.append("Pending desktop action plan:")
        parts.append(action_plan.summary)
        for index, action in enumerate(action_plan.actions, start=1):
            parts.append(f"{index}. {action.type} {action.label or action.text or action.key or ''}".strip())

    parts.append(
        "Answer in one or two short spoken sentences. "
        "If a Locate3b point is available and pointing helps, end with exactly one tag "
        "[POINT:x,y:label]. Otherwise end with [POINT:none]."
    )
    return "\n".join(parts)


def _default_system_prompt() -> str:
    return (
        "You are WinLocalClicky, a small cursor-side tutor on Windows. "
        "You receive the user's request, optional Locate3b coordinate grounding, "
        "optional Gemma 4 screen analysis, and optional pending desktop action plans. "
        "Do not claim to see the screen beyond the provided grounding. "
        "Be concise and practical because your answer will be spoken aloud. "
        "Return only the final answer. Do not include hidden reasoning, analysis, chain of thought, "
        "scratchpad text, explanations of your instructions, or think tags."
    )


def _strip_point_tag(text: str) -> tuple[str, Point | None]:
    match = POINT_TAG_RE.search(text)
    if not match:
        return text.strip(), None
    spoken = text[: match.start()].strip()
    if not match.group(1) or not match.group(2):
        return spoken, None
    return spoken, Point(x=float(match.group(1)), y=float(match.group(2)), label=match.group(3))


def _point_from_locate(locate_result: LocateResult | None) -> Point | None:
    if locate_result and locate_result.points:
        point = locate_result.points[0]
        return Point(x=point.x, y=point.y, label=point.label or locate_result.display_target or locate_result.target)
    return None


def _scroll_anchor_point(request: ChatRequest) -> Point | None:
    context = request.agent_context
    left = context.last_working_window_left
    top = context.last_working_window_top
    right = context.last_working_window_right
    bottom = context.last_working_window_bottom

    has_window = all(value is not None for value in (left, top, right, bottom))
    if has_window:
        assert left is not None and top is not None and right is not None and bottom is not None
        last_x = context.last_click_x
        last_y = context.last_click_y
        if (
            last_x is not None
            and last_y is not None
            and left <= last_x <= right
            and top <= last_y <= bottom
        ):
            return Point(x=last_x, y=last_y, label="last clicked page point")

        width = max(1.0, right - left)
        height = max(1.0, bottom - top)
        return Point(
            x=left + width * 0.5,
            y=top + height * 0.5,
            label="working window center",
        )

    return None


def _browser_empty_space_click_point(request: ChatRequest) -> tuple[Point | None, str]:
    context = request.agent_context
    left = context.last_working_window_left
    top = context.last_working_window_top
    right = context.last_working_window_right
    bottom = context.last_working_window_bottom
    if all(value is not None for value in (left, top, right, bottom)):
        assert left is not None and top is not None and right is not None and bottom is not None
        if right > left and bottom > top:
            return (
                Point(
                    x=left + (right - left) * 0.5,
                    y=top + (bottom - top) * 0.5,
                    label="browser page space",
                ),
                "screen",
            )

    if request.screens:
        screen = request.screens[0]
        return (
            Point(
                x=max(1, screen.screenshot_width_pixels) * 0.5,
                y=max(1, screen.screenshot_height_pixels) * 0.5,
                label="browser page space",
            ),
            "screenshot",
        )

    return None, "screen"


def _infer_locate_target(prompt: str) -> str | None:
    normalized = prompt.strip()
    close_target = _extract_close_target(normalized)
    if close_target:
        return close_target

    type_target = _extract_type_target(normalized)
    if type_target:
        return type_target

    click_targets = _extract_click_targets(normalized)
    if click_targets:
        return click_targets[0]

    if _extract_type_text(normalized):
        return None

    if re.search(r"\b(search bar|search box|search field)\b", normalized, re.IGNORECASE):
        return "search bar"
    if re.search(r"\bsearch for\b", normalized, re.IGNORECASE):
        return "search bar"

    target_patterns = [
        r"\b(?:move|hover)\s+(?:the\s+)?(?:cursor|mouse|pointer)?\s*(?:to|over|onto)\s+(?:the\s+)?(.+?)(?:\s+(?:then|and)\b|$)",
        r"\b(?:click\s+and\s+drag|drag)\s+(?:the\s+)?(.+?)\s+(?:up|down|left|right)\b",
        r"\b(?:click|press|select|open)\s+(?:on\s+)?(?:the\s+)?(.+?)(?:\s*(?:,|\bthen\b|\band\b)|$)",
        r"\b(?:find|locate|point to|show me)\s+(?:the\s+)?(.+?)(?:\s+(?:then|and)\b|$)",
    ]
    for pattern in target_patterns:
        match = re.search(pattern, normalized, re.IGNORECASE)
        if match:
            raw_target = re.split(r"(?:\.\s+|[?!\r\n])", match.group(1), maxsplit=1)[0]
            target = _clean_target_text(raw_target)
            target = re.sub(r"\b(type|write|enter|search for)\b.*$", "", target, flags=re.IGNORECASE).strip()
            if target:
                return target
    return None


def _should_plan_action(prompt: str) -> bool:
    if _is_screen_analysis_question(prompt):
        return False
    return bool(ACTION_INTENT_RE.search(prompt)) and not re.search(r"\b(point to|show me where|where is|where are)\b", prompt, re.IGNORECASE)


def _action_needs_locate(prompt: str) -> bool:
    if not _should_plan_action(prompt):
        return False
    if _is_scroll_prompt(prompt):
        return False
    if _is_relative_move_prompt(prompt):
        return False
    return True


def _has_explicit_target_action(prompt: str) -> bool:
    if _extract_click_targets(prompt):
        return True
    return bool(
        re.search(
            r"\b(?:"
            r"click|double[- ]?click|open|select|"
            r"move\s+(?:the\s+)?(?:cursor|mouse|pointer)\s+(?:to|over|onto)|"
            r"hover\s+(?:over\s+)?"
            r")\b",
            prompt,
            re.IGNORECASE,
        )
    )


def try_build_fast_action_plan(request: ChatRequest) -> ActionPlan | None:
    prompt = request.user_prompt.strip()
    if not settings.enable_desktop_actions or not _should_plan_action(prompt):
        return None

    if _is_close_current_tab_prompt(prompt):
        return _action_plan(
            [ActionStep(type="hotkey", keys=["ctrl", "w"], label="close current tab")],
            coordinate_space="screen",
            source="router-fast",
        )

    text_delete_actions = _extract_text_delete_actions(prompt)
    if text_delete_actions:
        return _action_plan(text_delete_actions, coordinate_space="screen", source="router-fast")

    typed_text = _extract_type_text(prompt)
    if typed_text and not _extract_type_target(prompt) and not _has_explicit_target_action(prompt):
        actions = [
            ActionStep(type="wait", duration_ms=250, label="wait for focus"),
            ActionStep(type="type_text", text=typed_text, label=f'type "{typed_text}"'),
        ]
        if _should_press_enter_after_type(prompt):
            actions.append(ActionStep(type="press", key="enter", label="press Enter"))
        return _action_plan(actions, coordinate_space="screen", source="router-fast")

    wait_ms = _extract_wait_duration_ms(prompt)
    if wait_ms is not None:
        return _action_plan(
            [ActionStep(type="wait", duration_ms=wait_ms, label=f"wait {wait_ms}ms")],
            coordinate_space="screen",
            source="router-fast",
        )

    hotkey = _extract_hotkey(prompt)
    if hotkey:
        return _action_plan(
            [ActionStep(type="hotkey", keys=hotkey, label="press " + "+".join(hotkey))],
            coordinate_space="screen",
            source="router-fast",
        )

    press_key = _extract_press_key(prompt)
    if press_key and _is_plain_keyboard_press(prompt):
        return _action_plan(
            [ActionStep(type="press", key=press_key, label=f"press {press_key}")],
            coordinate_space="screen",
            source="router-fast",
        )

    direction = _extract_direction(prompt)
    if _is_scroll_prompt(prompt):
        scroll_point = _scroll_anchor_point(request)
        return _action_plan(
            [
                ActionStep(
                    type="scroll",
                    x=scroll_point.x if scroll_point else None,
                    y=scroll_point.y if scroll_point else None,
                    amount=_direction_amount(direction or "down", default=600),
                    label=f"scroll {direction or 'down'}",
                )
            ],
            coordinate_space="screen",
            source="router-fast",
        )

    if _is_relative_move_prompt(prompt):
        delta_x, delta_y = _direction_delta(direction or "down", default=120)
        return _action_plan(
            [
                ActionStep(
                    type="move_relative",
                    delta_x=delta_x,
                    delta_y=delta_y,
                    duration_ms=200,
                    label=f"move cursor {direction or 'down'}",
                )
            ],
            coordinate_space="screen",
            source="router-fast",
        )

    return None


async def _maybe_build_action_plan(request: ChatRequest, locate_result: LocateResult | None) -> ActionPlan | None:
    prompt = request.user_prompt.strip()
    if not settings.enable_desktop_actions or not _should_plan_action(prompt):
        return None

    actions: list[ActionStep] = []
    point = _point_from_locate(locate_result)
    typed_text = _extract_type_text(prompt)
    type_target = _extract_type_target(prompt)
    press_key = _extract_press_key(prompt)
    direction = _extract_direction(prompt)
    click_targets = _extract_click_targets(prompt)
    close_target = _extract_close_target(prompt)

    if close_target and point:
        return _action_plan(
            [
                ActionStep(
                    type="click",
                    x=point.x,
                    y=point.y,
                    button="left",
                    label=point.label or close_target,
                )
            ],
            source="router-locate",
            requires_confirmation=False,
        )

    if typed_text and type_target:
        type_actions = await _build_type_into_control_actions(prompt, typed_text, type_target)
        if type_actions:
            return _action_plan(type_actions, coordinate_space="screen")

    if len(click_targets) > 1:
        click_actions = await _build_multi_click_actions(request, locate_result, click_targets)
        if click_actions:
            actions.extend(click_actions)

            if typed_text:
                if actions and actions[-1].type in {"click", "double_click"}:
                    actions.append(ActionStep(type="wait", duration_ms=450, label="wait for focus"))
                actions.append(ActionStep(type="type_text", text=typed_text, label=f'type "{typed_text}"'))
                if re.search(r"\b(search|submit|press enter|hit enter)\b", prompt, re.IGNORECASE):
                    actions.append(ActionStep(type="press", key="enter", label="press Enter"))
            elif press_key and not re.search(r"\bpress\s+(?:on\s+)?(?:the\s+)?", prompt, re.IGNORECASE):
                actions.append(ActionStep(type="press", key=press_key, label=f"press {press_key}"))

            return _action_plan(actions, source="router-locate")

    if _is_scroll_prompt(prompt):
        scroll_point = _scroll_anchor_point(request)
        actions.append(
            ActionStep(
                type="scroll",
                x=scroll_point.x if scroll_point else None,
                y=scroll_point.y if scroll_point else None,
                amount=_direction_amount(direction or "down", default=600),
                label=f"scroll {direction or 'down'}",
            )
        )
        return _action_plan(actions)

    if _is_relative_move_prompt(prompt):
        delta_x, delta_y = _direction_delta(direction or "down", default=120)
        actions.append(
            ActionStep(
                type="move_relative",
                delta_x=delta_x,
                delta_y=delta_y,
                duration_ms=200,
                label=f"move cursor {direction or 'down'}",
            )
        )
        return _action_plan(actions)

    if point and re.search(r"\b(click\s+and\s+drag|drag)\b", prompt, re.IGNORECASE):
        delta_x, delta_y = _direction_delta(direction or "down", default=180)
        actions.append(
            ActionStep(
                type="drag",
                start_x=point.x,
                start_y=point.y,
                end_x=point.x + delta_x,
                end_y=point.y + delta_y,
                button="left",
                duration_ms=450,
                label=f"drag {point.label or 'target'} {direction or 'down'}",
            )
        )
    elif point and re.search(r"\b(move|hover)\b", prompt, re.IGNORECASE):
        actions.append(
            ActionStep(
                type="move_mouse",
                x=point.x,
                y=point.y,
                duration_ms=250,
                label=point.label or "target",
            )
        )
    elif point and re.search(r"\bdouble[- ]?click\b", prompt, re.IGNORECASE):
        actions.append(
            ActionStep(
                type="double_click",
                x=point.x,
                y=point.y,
                button="left",
                label=point.label or "target",
            )
        )
    elif point and re.search(r"\b(click|type|write|enter|search|submit|select|open|close)\b", prompt, re.IGNORECASE):
        actions.append(
            ActionStep(
                type="click",
                x=point.x,
                y=point.y,
                button="left",
                label=point.label or "target",
            )
        )

    if typed_text:
        if type_target and not actions:
            return None
        if actions and actions[-1].type in {"click", "double_click"}:
            actions.append(ActionStep(type="wait", duration_ms=450, label="wait for focus"))
        actions.append(ActionStep(type="type_text", text=typed_text, label=f'type "{typed_text}"'))
        if re.search(r"\b(search|submit|press enter|hit enter)\b", prompt, re.IGNORECASE):
            actions.append(ActionStep(type="press", key="enter", label="press Enter"))
    elif press_key:
        actions.append(ActionStep(type="press", key=press_key, label=f"press {press_key}"))

    if not actions:
        return None

    return _action_plan(actions, source="router-locate" if point else "router-deterministic")


async def _maybe_build_uia_type_action_plan(request: ChatRequest) -> ActionPlan | None:
    prompt = request.user_prompt.strip()
    if not settings.enable_desktop_actions or not _should_plan_action(prompt):
        return None

    typed_text = _extract_type_text(prompt)
    type_target = _extract_type_target(prompt)
    if not typed_text or not type_target:
        return None

    actions = await _build_type_into_control_actions(prompt, typed_text, type_target)
    if not actions:
        return None

    return _action_plan(actions, coordinate_space="screen", source="router-uia")


def _maybe_build_keyboard_type_action_plan(request: ChatRequest) -> ActionPlan | None:
    prompt = request.user_prompt.strip()
    if not settings.enable_desktop_actions or not _should_plan_action(prompt):
        return None

    typed_text = _extract_type_text(prompt)
    if not typed_text or _extract_type_target(prompt) or _has_explicit_target_action(prompt):
        return None

    actions = [
        ActionStep(type="wait", duration_ms=250, label="wait for focus"),
        ActionStep(type="type_text", text=typed_text, label=f'type "{typed_text}"'),
    ]
    if _should_press_enter_after_type(prompt):
        actions.append(ActionStep(type="press", key="enter", label="press Enter"))

    return _action_plan(actions, coordinate_space="screen")


def _maybe_build_context_click_action_plan(request: ChatRequest) -> ActionPlan | None:
    prompt = request.user_prompt.strip()
    if not settings.enable_desktop_actions or not _should_plan_action(prompt):
        return None
    if not _is_browser_empty_space_click_prompt(prompt):
        return None

    point, coordinate_space = _browser_empty_space_click_point(request)
    if point is None:
        return None

    return _action_plan(
        [
            ActionStep(
                type="click",
                x=point.x,
                y=point.y,
                button="left",
                label=point.label or "browser page space",
            )
        ],
        coordinate_space=coordinate_space,
        source="router-context",
        requires_confirmation=False,
    )


async def _maybe_build_uia_target_action_plan(request: ChatRequest) -> ActionPlan | None:
    prompt = request.user_prompt.strip()
    if not settings.enable_desktop_actions or not _should_plan_action(prompt):
        return None
    if request.screens and _is_search_field_click_prompt(prompt):
        return None
    if _is_scroll_prompt(prompt) or _is_relative_move_prompt(prompt):
        return None
    if re.search(r"\b(click\s+and\s+drag|drag)\b", prompt, re.IGNORECASE):
        return None
    if _extract_close_target(prompt):
        return None
    if _is_plain_keyboard_press(prompt):
        return None
    if _extract_type_text(prompt):
        return None
    if _is_search_result_click_prompt(prompt):
        return None

    click_targets = _extract_click_targets(prompt)
    if len(click_targets) > 1:
        return None

    target = (click_targets[0] if click_targets else _infer_locate_target(prompt) or "").strip()
    if not target:
        return None
    if _looks_like_visual_only_target(target):
        return None

    control = await _find_high_confidence_control(
        target,
        _preferred_control_types_for_target(prompt, target),
        reject_ambiguous=bool(request.screens and request.use_locate),
    )
    if control is None or control.center_x is None or control.center_y is None:
        return None

    action_type = "click"
    if re.search(r"\bdouble[- ]?click\b", prompt, re.IGNORECASE):
        action_type = "double_click"
    elif re.search(r"\b(move|hover)\b", prompt, re.IGNORECASE):
        action_type = "move_mouse"

    label = control.name or target
    actions = [
        ActionStep(
            type=action_type,
            x=control.center_x,
            y=control.center_y,
            button="left",
            duration_ms=250 if action_type == "move_mouse" else None,
            label=label,
        )
    ]
    return _action_plan(actions, coordinate_space="screen", source="router-uia")


def _is_search_result_click_prompt(prompt: str) -> bool:
    normalized = _normalize_target(prompt)
    return _is_search_result_target(normalized, normalized) and bool(
        re.search(r"\b(click|open|select|press)\b", prompt, re.IGNORECASE)
    )


def _is_search_result_target(normalized_target: str, normalized_prompt: str) -> bool:
    text = f"{normalized_target} {normalized_prompt}"
    return bool(
        re.search(
            r"\b(first|1st|top|second|2nd|third|3rd)?\s*(?:google\s+|web\s+)?search\s+result\b|\b(?:first|1st|top)\s+result\b",
            text,
            re.IGNORECASE,
        )
    )


async def _build_type_into_control_actions(prompt: str, typed_text: str, target: str) -> list[ActionStep]:
    control = await _find_high_confidence_control(
        target,
        ["EditControl", "ComboBoxControl", "DocumentControl"],
    )
    if control is None or control.center_x is None or control.center_y is None:
        return []

    label = control.name or target
    actions = [
        ActionStep(
            type="click",
            x=control.center_x,
            y=control.center_y,
            button="left",
            label=label,
        ),
        ActionStep(type="wait", duration_ms=450, label="wait for focus"),
        ActionStep(type="type_text", text=typed_text, label=f'type "{typed_text}"'),
    ]
    if _should_press_enter_after_type(prompt):
        actions.append(ActionStep(type="press", key="enter", label="press Enter"))

    return actions


async def _find_high_confidence_control(
    target: str,
    control_types: list[str],
    min_score: int = 80,
    reject_ambiguous: bool = False,
) -> UiControl | None:
    control_result = await _find_control(target, control_types)
    control = control_result.control if control_result and control_result.found else None
    if control is None:
        return None
    if control.center_x is None or control.center_y is None:
        return None
    if control_types and _normalize_control_type(control.control_type) not in {
        _normalize_control_type(control_type) for control_type in control_types
    }:
        return None
    if control.score < min_score:
        return None
    if reject_ambiguous and control_result and len(control_result.matches) > 1:
        for alt in control_result.matches[1:]:
            if alt.center_x is None or alt.center_y is None:
                continue
            far_enough = (
                abs(alt.center_x - control.center_x) > 40
                or abs(alt.center_y - control.center_y) > 40
            )
            if far_enough and alt.score >= control.score - 5:
                return None
    return control


async def _build_multi_click_actions(
    request: ChatRequest,
    locate_result: LocateResult | None,
    targets: list[str],
) -> list[ActionStep]:
    actions: list[ActionStep] = []
    initial_target = _normalize_target(locate_result.target) if locate_result else ""

    for target in targets[: settings.action_max_steps]:
        target_locate = locate_result if _normalize_target(target) == initial_target else await _locate_target(
            request,
            target,
            display_target=_display_locate_target(target, request.user_prompt),
        )
        point = _point_from_locate(target_locate)
        if point is None:
            return []

        actions.append(
            ActionStep(
                type="click",
                x=point.x,
                y=point.y,
                button="left",
                label=target,
            )
        )

    return actions


def _extract_click_targets(prompt: str) -> list[str]:
    prompt = _single_line_prompt(prompt)
    parts = re.split(r"\s*(?:,|\bthen\b|\band then\b)\s*", prompt.strip(), flags=re.IGNORECASE)
    targets: list[str] = []
    for part in parts:
        match = re.search(
            r"\b(?:click|press|select|open)\s+(?:on\s+)?(?:the\s+)?(.+?)\s*$",
            part,
            re.IGNORECASE,
        )
        if not match:
            continue

        target = _clean_target_text(match.group(1))
        if target:
            targets.append(target)

    return targets


def _clean_target_text(target: str) -> str:
    target = re.split(r"(?:\.\s+|[?!\r\n])", target, maxsplit=1)[0]
    target = target.strip(" .,:;\"'")
    target = re.sub(
        r"\s+(?:and|then)\s+(?:type|write|enter|search for|press|hit)\b.*$",
        "",
        target.strip(),
        flags=re.IGNORECASE,
    ).strip()
    target = re.sub(
        r"\b(?:button|icon|control|field|input|textbox|text\s+box|edit\s+box|editable\s+area)\b$",
        "",
        target.strip(),
        flags=re.IGNORECASE,
    ).strip()
    target = target.strip(" .,:;\"'")
    return target


def _normalize_target(target: str) -> str:
    return re.sub(r"\s+", " ", target.strip().lower())


def _is_generic_search_target(normalized_target: str) -> bool:
    return bool(
        re.fullmatch(
            r"(?:search|google search|search bar|search box|search field|search input|url|address|address bar|url bar|location bar)",
            normalized_target,
        )
    )


def _action_plan(
    actions: list[ActionStep],
    coordinate_space: str = "screenshot",
    source: str = "router-deterministic",
    requires_confirmation: bool | None = None,
) -> ActionPlan:
    return ActionPlan(
        summary=_summarize_action_plan(actions),
        actions=actions[: settings.action_max_steps],
        requires_confirmation=settings.action_require_confirmation if requires_confirmation is None else requires_confirmation,
        coordinate_space=coordinate_space,
        source=source,
    )


def _point_from_action_plan(action_plan: ActionPlan | None) -> Point | None:
    if not action_plan:
        return None
    for action in action_plan.actions:
        if action.x is not None and action.y is not None:
            return Point(x=action.x, y=action.y, label=action.label or "target")
        if action.start_x is not None and action.start_y is not None:
            return Point(x=action.start_x, y=action.start_y, label=action.label or "target")
    return None


def _preferred_control_types_for_target(prompt: str, target: str) -> list[str]:
    target_text = f"{prompt} {target}"
    if re.search(
        r"\b(search|address|url|location|website|field|box|input|textbox|text box|email|password|username)\b",
        target_text,
        re.IGNORECASE,
    ):
        return [
            "EditControl",
            "ComboBoxControl",
            "DocumentControl",
            "ButtonControl",
            "HyperlinkControl",
        ]

    return [
        "ButtonControl",
        "MenuItemControl",
        "TabItemControl",
        "HyperlinkControl",
        "CheckBoxControl",
        "RadioButtonControl",
        "ComboBoxControl",
        "EditControl",
    ]


def _looks_like_visual_only_target(target: str) -> bool:
    return bool(
        re.search(
            r"\b("
            r"red|green|blue|yellow|orange|purple|pink|cyan|magenta|black|white|gray|grey|"
            r"color|colour|pixel|area|region|shape|circle|square|triangle|line|"
            r"image|picture|photo|canvas|chart|graph|map"
            r")\b",
            target,
            re.IGNORECASE,
        )
    )


def _normalize_control_type(control_type: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", control_type.lower())


def _extract_type_text(prompt: str) -> str | None:
    quoted = re.search(
        r"\b(?:type|write|enter|search for)\s+(?:the\s+text\s+)?[\"'](.+?)[\"'](?:\s+(?:then|and|press|hit)\b|$)",
        prompt,
        re.IGNORECASE | re.DOTALL,
    )
    if quoted:
        text = _single_line_prompt(quoted.group(1)).strip()
        return text[:300] or None

    match = TYPE_TEXT_RE.search(prompt)
    if not match:
        return None
    text = match.group(1).strip()
    text = re.sub(r"\s+(?:into|in)\s+(?:the\s+)?.*$", "", text, flags=re.IGNORECASE).strip()
    return text[:300] or None


def _single_line_prompt(prompt: str) -> str:
    return re.sub(r"\s+", " ", prompt).strip()


def _extract_type_target(prompt: str) -> str | None:
    if re.search(r"\bsearch for\b", prompt, re.IGNORECASE):
        return "search bar"

    match = re.search(
        r"\b(?:type|write|enter)\s+.+?\s+(?:into|in)\s+(?:the\s+)?(.+?)(?:\s+(?:then|and|press|hit)\b|$)",
        prompt,
        re.IGNORECASE,
    )
    if not match:
        return None

    target = _clean_target_text(match.group(1))
    return target or None


def _extract_close_target(prompt: str) -> str | None:
    match = re.search(
        r"\b(?:close|exit|quit)\s+(?:the\s+)?(.+?)(?:\s+(?:window|app|application))?\s*$",
        prompt,
        re.IGNORECASE,
    )
    if not match:
        return None

    target = _clean_target_text(match.group(1))
    target = re.sub(r"\b(?:window|app|application)\b$", "", target, flags=re.IGNORECASE).strip()
    if not target:
        target = "active window"
    return f"close button for {target} window"


def _should_press_enter_after_type(prompt: str) -> bool:
    return bool(re.search(r"\b(search|submit|press enter|hit enter)\b", prompt, re.IGNORECASE))


def _extract_text_delete_actions(prompt: str) -> list[ActionStep]:
    text = prompt.strip()
    normalized = re.sub(r"\s+", " ", text.lower()).strip(" .")
    focus_wait = ActionStep(type="wait", duration_ms=120, label="wait for focus")

    if re.fullmatch(r"(?:backspace|delete|delete character|delete last character|erase character|erase last character)", normalized):
        return [
            focus_wait,
            ActionStep(type="press", key="backspace", label="press backspace"),
        ]

    if re.fullmatch(r"(?:press|hit|tap)\s+(?:the\s+)?backspace(?:\s+key)?(?:\s+to\s+delete(?:\s+(?:the\s+)?text)?)?", normalized):
        return [
            focus_wait,
            ActionStep(type="press", key="backspace", label="press backspace"),
        ]

    if re.fullmatch(r"(?:delete|clear|erase)\s+(?:the\s+)?(?:text|field|input|box|search|search box|search field|address bar|url bar)", normalized):
        return [
            focus_wait,
            ActionStep(type="hotkey", keys=["ctrl", "a"], label="select all text"),
            ActionStep(type="press", key="backspace", label="delete selected text"),
        ]

    return []


def _extract_press_key(prompt: str) -> str | None:
    match = PRESS_KEY_RE.search(prompt)
    if not match:
        return None
    key = _normalize_key_name(match.group(1))
    return key[:40] or None


def _extract_hotkey(prompt: str) -> list[str]:
    match = re.search(
        r"^\s*(?:press|hit|hotkey)\s+([a-z0-9+_\- ]+?)\s*$",
        prompt,
        re.IGNORECASE,
    )
    if not match:
        return []

    raw = match.group(1).strip()
    if "+" in raw:
        parts = re.split(r"\s*\+\s*", raw)
    else:
        parts = raw.split()
    keys = [_normalize_key_name(part) for part in parts if part.strip()]
    if len(keys) < 2 or len(keys) > 4:
        return []
    if not all(_is_supported_fast_key(key) for key in keys):
        return []
    return keys


def _extract_wait_duration_ms(prompt: str) -> int | None:
    match = re.search(
        r"^\s*(?:wait|pause)(?:\s+(?:for\s+)?)?(?:(\d+(?:\.\d+)?)\s*(ms|milliseconds?|s|sec|secs|seconds?))?\s*$",
        prompt,
        re.IGNORECASE,
    )
    if not match:
        return None
    if not match.group(1):
        return 1000

    amount = float(match.group(1))
    unit = (match.group(2) or "ms").lower()
    duration_ms = int(amount if unit.startswith("m") else amount * 1000)
    return max(50, min(duration_ms, 5000))


def _is_plain_keyboard_press(prompt: str) -> bool:
    match = re.search(r"^\s*(?:press|hit)\s+([a-z0-9+_\- ]+?)\s*$", prompt, re.IGNORECASE)
    if not match:
        return False
    key = _normalize_key_name(match.group(1))
    return _is_supported_fast_key(key)


def _normalize_key_name(key: str) -> str:
    normalized = key.strip().lower().replace("_", " ").replace("-", " ")
    normalized = re.sub(r"\s+", " ", normalized)
    aliases = {
        "return": "enter",
        "spacebar": "space",
        "escape": "esc",
        "control": "ctrl",
        "windows": "win",
        "cmd": "win",
        "command": "win",
        "page up": "pageup",
        "page down": "pagedown",
        "pg up": "pageup",
        "pg down": "pagedown",
        "arrow up": "up",
        "arrow down": "down",
        "arrow left": "left",
        "arrow right": "right",
    }
    return aliases.get(normalized, normalized.replace(" ", ""))


def _is_supported_fast_key(key: str) -> bool:
    named_keys = {
        "enter",
        "tab",
        "esc",
        "space",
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
    if key in named_keys:
        return True
    return bool(re.fullmatch(r"f(?:[1-9]|1[0-2])", key))


def _summarize_action_plan(actions: list[ActionStep]) -> str:
    labels = [action.label or action.type for action in actions]
    return "Ready to run: " + ", ".join(labels) + "."


def _deterministic_action_response(action_plan: ActionPlan, point: Point | None) -> str:
    if len(action_plan.actions) > 1:
        labels = [action.label or action.type for action in action_plan.actions]
        sentence = f"I'll run {len(action_plan.actions)} steps: " + ", ".join(labels) + "."
        if point:
            return f"{sentence} [POINT:{round(point.x)},{round(point.y)}:{point.label or labels[0]}]"
        return f"{sentence} [POINT:none]"

    first = action_plan.actions[0]
    label = first.label or "the target"
    verb = {
        "click": "I'll click",
        "double_click": "I'll double-click",
        "drag": "I'll drag",
        "move_mouse": "I'll move to",
        "move_relative": "I'll move",
        "type_text": "I'll type",
        "press": "I'll press",
        "hotkey": "I'll press",
        "scroll": "I'll scroll",
        "wait": "I'll wait",
    }.get(first.type, "I'll run")

    if first.type == "type_text" and first.text:
        sentence = f'{verb} "{first.text}".'
    elif first.type == "press" and first.key:
        sentence = f"{verb} {first.key}."
    elif first.type == "drag" and label.lower().startswith("drag "):
        sentence = f"I'll {label}."
    elif first.type == "wait":
        sentence = "I'll wait."
    elif first.type == "scroll":
        sentence = f"I'll {label}." if label.lower().startswith("scroll ") else f"{verb} {label}."
    else:
        sentence = f"{verb} {label}."

    if point:
        return f"{sentence} [POINT:{round(point.x)},{round(point.y)}:{point.label or label}]"
    return f"{sentence} [POINT:none]"


def _is_scroll_prompt(prompt: str) -> bool:
    return bool(re.search(r"\bscroll\b", prompt, re.IGNORECASE))


def _is_close_current_tab_prompt(prompt: str) -> bool:
    normalized = re.sub(r"\s+", " ", prompt.strip().lower()).strip(" .")
    return bool(
        re.search(r"\b(close|quit|exit)\b", normalized)
        and re.search(r"\b(?:the\s+)?(?:current|active|this|open|up|right now|that's open|that is open|that's up|that is up)?\s*tab\b|\btab\s+(?:that's|that is)?\s*(?:open|up|active|current)\b", normalized)
    )


def _is_browser_empty_space_click_prompt(prompt: str) -> bool:
    return bool(
        re.search(r"\b(click|press|select)\b", prompt, re.IGNORECASE)
        and re.search(r"\b(?:white|blank|empty)\s+(?:space|area)\b|\bspace\s+in\s+(?:the\s+)?(?:browser|page|window|content)\b", prompt, re.IGNORECASE)
        and re.search(r"\b(browser|page|window|content|website|site)\b", prompt, re.IGNORECASE)
    )


def _is_search_field_click_prompt(prompt: str) -> bool:
    return bool(
        re.search(r"\b(click|press|select|focus|open)\b", prompt, re.IGNORECASE)
        and re.search(r"\bsearch\s+(?:field|box|bar|input)\b", prompt, re.IGNORECASE)
    )


def _extract_search_field_target(prompt: str) -> str:
    match = re.search(r"\b(search\s+(?:field|box|bar|input))\b", prompt, re.IGNORECASE)
    return match.group(1).strip() if match else ""


def _is_field_click_prompt(prompt: str) -> bool:
    return bool(
        re.search(r"\b(click|press|select|open)\b", prompt, re.IGNORECASE)
        and re.search(r"\b(field|input|textbox|text\s+box|edit\s+box|editable\s+area)\b", prompt, re.IGNORECASE)
    )


def _is_screen_analysis_question(prompt: str) -> bool:
    if _is_target_finding_question(prompt):
        return False
    if not QUESTION_START_RE.search(prompt):
        return False
    return bool(SCREEN_ANALYSIS_INTENT_RE.search(prompt))


def _is_target_finding_question(prompt: str) -> bool:
    return bool(
        re.search(
            r"\b(?:help me\s+)?(?:find|locate|show me|point to|click|press|select|open)\b",
            prompt,
            re.IGNORECASE,
        )
    )


def _is_relative_move_prompt(prompt: str) -> bool:
    return bool(
        re.search(r"\bmove\s+(?:the\s+)?(?:cursor|mouse|pointer)\s+(?:up|down|left|right)\b", prompt, re.IGNORECASE)
    )


def _extract_direction(prompt: str) -> str | None:
    match = DIRECTION_RE.search(prompt)
    return match.group(1).lower() if match else None


def _direction_delta(direction: str, default: int) -> tuple[int, int]:
    if direction == "up":
        return 0, -default
    if direction == "down":
        return 0, default
    if direction == "left":
        return -default, 0
    if direction == "right":
        return default, 0
    return 0, default


def _direction_amount(direction: str, default: int) -> int:
    return default if direction == "up" else -default
