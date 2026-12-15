import difflib
import json
import re

import httpx
from fastapi import APIRouter, HTTPException

from . import http_client
from .config import settings
from .schemas import (
    AlwaysOnClassifyRequest,
    AlwaysOnClassifyResponse,
    SmallModelRouteRequest,
    SmallModelRouteResponse,
)
from .text_cleaning import clean_model_text

router = APIRouter(prefix="/small-model")

ALLOWED_INTENTS = {
    "ignore",
    "text_only",
    "screen_question",
    "desktop_action",
    "shell_action",
    "clarification_needed",
}

ALLOWED_ALWAYS_ON_INTENTS = {
    "ignore",
    "wake",
    "command",
    "continuation",
    "cancel",
}


@router.post("/route", response_model=SmallModelRouteResponse)
async def route_request(request: SmallModelRouteRequest) -> SmallModelRouteResponse:
    return await classify_request(request)


@router.post("/always-on", response_model=AlwaysOnClassifyResponse)
async def classify_always_on_request(request: AlwaysOnClassifyRequest) -> AlwaysOnClassifyResponse:
    return await classify_always_on(request)


async def classify_request(request: SmallModelRouteRequest) -> SmallModelRouteResponse:
    deterministic = _try_deterministic_route(request)
    if deterministic is not None:
        return deterministic

    if settings.decision_model_enabled:
        d1_data = await _call_decision_model_for_route(request)
        if d1_data is not None:
            return _normalize_response(d1_data, request, json.dumps(d1_data))

    if not settings.small_llm_enabled:
        return _normalize_response({}, request, "")

    raw_text = await _call_small_model(request)
    cleaned = clean_model_text(raw_text)
    data = _parse_json_object(cleaned)
    return _normalize_response(data, request, raw_text)


async def classify_always_on(request: AlwaysOnClassifyRequest) -> AlwaysOnClassifyResponse:
    deterministic = _deterministic_always_on(request)
    if deterministic.intent in {"wake", "command", "continuation", "cancel"}:
        return deterministic

    if settings.decision_model_enabled:
        d1_data = await _call_decision_model_for_always_on(request)
        if d1_data is not None:
            return _normalize_always_on_response(d1_data, request, json.dumps(d1_data), deterministic)

    if not settings.small_llm_enabled:
        return deterministic

    try:
        raw_text = await _call_small_model_for_always_on(request)
        cleaned = clean_model_text(raw_text)
        data = _parse_json_object(cleaned)
        return _normalize_always_on_response(data, request, raw_text, deterministic)
    except HTTPException:
        return deterministic


def _try_deterministic_route(request: SmallModelRouteRequest) -> SmallModelRouteResponse | None:
    prompt = request.user_prompt.strip()
    normalized = _normalize_text(prompt)
    if not normalized:
        return SmallModelRouteResponse(
            intent="ignore",
            cleanedUserRequest="",
            needsScreen=False,
            needsLocate=False,
            needsUia=False,
            needsVision=False,
            confidence=0.99,
            statusText="",
        )

    if _is_cancel_phrase(normalized) or _is_clicky_interrupt_phrase(normalized):
        return SmallModelRouteResponse(
            intent="ignore",
            cleanedUserRequest=prompt,
            needsScreen=False,
            needsLocate=False,
            needsUia=False,
            needsVision=False,
            confidence=0.98,
            statusText="Stopping.",
        )

    if _looks_like_wait_request(prompt):
        return SmallModelRouteResponse(
            intent="desktop_action",
            cleanedUserRequest=prompt,
            needsScreen=False,
            needsLocate=False,
            needsUia=False,
            needsVision=False,
            confidence=0.96,
            statusText="I am waiting.",
        )

    if _looks_like_key_request(prompt) and not _looks_like_visual_target_action(prompt):
        key_match = re.sub(r"^\s*(?:press|hit|hotkey)\s+", "", prompt, flags=re.IGNORECASE).strip()
        return SmallModelRouteResponse(
            intent="desktop_action",
            cleanedUserRequest=prompt,
            needsScreen=False,
            needsLocate=False,
            needsUia=False,
            needsVision=False,
            key=key_match,
            confidence=0.95,
            statusText="Pressing key.",
        )

    if (
        re.search(r"^\s*scroll\s+(up|down|left|right)\b", prompt, re.IGNORECASE)
        and " on " not in normalized
        and not re.search(r"\b(and|then|click|type|open|select)\b", normalized)
    ):
        return SmallModelRouteResponse(
            intent="desktop_action",
            cleanedUserRequest=prompt,
            needsScreen=False,
            needsLocate=False,
            needsUia=False,
            needsVision=False,
            confidence=0.95,
            statusText="Scrolling.",
        )

    if re.search(
        r"^\s*(?:(?:open\s+)?(?:a\s+)?new\s+(?:tab|window|private\s+window|incognito(?:\s+window)?)|"
        r"close\s+(?:this\s+|the\s+)?(?:tab|window)|reopen\s+(?:the\s+)?(?:last\s+|closed\s+)?tab|"
        r"(?:go\s+to\s+|switch\s+to\s+)?(?:next|previous|prev|last)\s+tab|"
        r"(?:refresh|reload)(?:\s+(?:this\s+|the\s+)?page)?|"
        r"(?:go\s+)?(?:back|forward)(?:\s+a\s+page)?|"
        r"(?:switch|next)\s+window|(?:maximize|minimize)(?:\s+(?:this\s+|the\s+)?window)?|"
        r"(?:copy|paste|cut|undo|redo)(?:\s+(?:that|this))?|select\s+all|save(?:\s+(?:this|file))?|find(?:\s+on\s+page)?)\s*$",
        prompt,
        re.IGNORECASE,
    ):
        return SmallModelRouteResponse(
            intent="desktop_action",
            cleanedUserRequest=prompt,
            needsScreen=False,
            needsLocate=False,
            needsUia=True,
            needsVision=False,
            confidence=0.95,
            statusText="Running shortcut.",
        )

    if (
        re.search(r"^\s*(?:open|launch|start)\s+[a-z0-9][a-z0-9 ._-]{1,32}$", prompt, re.IGNORECASE)
        and not re.search(r"\b(and|then|to|for|with|in|into|on)\b", prompt, re.IGNORECASE)
    ):
        return SmallModelRouteResponse(
            intent="desktop_action",
            cleanedUserRequest=prompt,
            needsScreen=False,
            needsLocate=False,
            needsUia=True,
            needsVision=False,
            confidence=0.92,
            statusText="Opening application.",
        )

    if re.search(
        r"^\s*(?:(?:go to|navigate to|open|visit|at|to)\s+)?(?:https?://|www\.)?[a-z0-9.-]+\.[a-z]{2,}(?:/[\w\-./?%&=#]*)?\s*$",
        prompt,
        re.IGNORECASE,
    ) or re.search(
        r"^\s*open\s+(?:the\s+)?(?:firefox|chrome|edge|browser)(?:\s+browser)?\s+(?:(?:and|then)\s+)?(?:go\s+)?to\s+\S+\.\S+",
        prompt,
        re.IGNORECASE,
    ):
        return SmallModelRouteResponse(
            intent="desktop_action",
            cleanedUserRequest=prompt,
            needsScreen=False,
            needsLocate=False,
            needsUia=True,
            needsVision=False,
            confidence=0.93,
            statusText="Opening link.",
        )

    if re.search(r"^\s*(?:(?:web\s+)?search|google|look\s+up)\s+\S+", prompt, re.IGNORECASE):
        return SmallModelRouteResponse(
            intent="desktop_action",
            cleanedUserRequest=prompt,
            needsScreen=False,
            needsLocate=False,
            needsUia=True,
            needsVision=False,
            confidence=0.93,
            statusText="Searching the web.",
        )

    if (
        _looks_like_type_request(prompt)
        and not re.search(r"\b(into|in the|on the)\b", prompt, re.IGNORECASE)
        and not _looks_like_visual_target_action(prompt)
    ):
        typed = _extract_type_text(prompt)
        if typed:
            return SmallModelRouteResponse(
                intent="desktop_action",
                cleanedUserRequest=prompt,
                needsScreen=False,
                needsLocate=False,
                needsUia=False,
                needsVision=False,
                typedText=typed,
                confidence=0.92,
                statusText="Typing.",
            )

    return None


async def _call_decision_model_for_route(request: SmallModelRouteRequest) -> dict[str, object] | None:
    state = (
        f"Active window: {request.active_window.strip() or 'unknown'}\n"
        f"Screen available: {'true' if request.screen_available else 'false'}\n"
        f"User request: {request.user_prompt.strip()}"
    )
    payload = {
        "state": state,
        "questions": {
            "intent": {
                "type": "choice",
                "instructions": "Classify the user's request for a Windows desktop assistant.",
                "criteria": {
                    "desktop_action": "Click, type, press keys, scroll, open/close apps, navigate URLs, or manipulate GUI controls.",
                    "screen_question": "Question about what is currently visible on the screen or in a window.",
                    "shell_action": "Explicit request to run a terminal command, script, git, build, or test.",
                    "text_only": "General knowledge or conversational question that does not need the screen or actions.",
                    "clarification_needed": "Ambiguous request missing required details.",
                    "ignore": "Background speech, noise, or non-command fragment.",
                },
            },
        },
    }
    raw = await _post_systemone(payload)
    if raw is None:
        return None

    intent_val, intent_conf = _extract_systemone_answer(raw, "intent")
    if not intent_val:
        return None

    is_desktop = intent_val == "desktop_action"
    is_screen_q = intent_val == "screen_question"
    target = _extract_click_target(request.user_prompt) if is_desktop else ""
    needs_visual = is_desktop and bool(target or _looks_like_visual_target_action(request.user_prompt))

    return {
        "intent": intent_val,
        "cleanedUserRequest": request.user_prompt.strip(),
        "needsScreen": is_screen_q or needs_visual,
        "needsUia": is_desktop,
        "needsLocate": needs_visual,
        "needsVision": is_screen_q,
        "target": target,
        "typedText": _extract_type_text(request.user_prompt) if _looks_like_type_request(request.user_prompt) else "",
        "key": "",
        "confidence": intent_conf,
        "statusText": "",
    }


async def _call_decision_model_for_always_on(request: AlwaysOnClassifyRequest) -> dict[str, object] | None:
    state = (
        f"agentRunning: {request.agent_running}\n"
        f"wakeWindowActive: {request.wake_window_active}\n"
        f"activeTaskSummary: {request.active_task_summary}\n"
        f"recentAssistantResponse: {request.recent_assistant_response}\n"
        f"transcript: {request.transcript.strip()}"
    )
    payload = {
        "state": state,
        "questions": {
            "intent": {
                "type": "choice",
                "instructions": "Classify always-on microphone speech for WinClicky (wake word: winclicky).",
                "criteria": {
                    "cancel": "User asks to stop, cancel, pause, abort, or interrupt.",
                    "wake": "Transcript is only the wake word.",
                    "command": "Clear actionable command directed at WinClicky.",
                    "continuation": "Follow-up response to an active task or assistant prompt.",
                    "ignore": "Background speech, fragments, or speech not directed at WinClicky.",
                },
            },
        },
    }
    raw = await _post_systemone(payload)
    if raw is None:
        return None

    intent_val, intent_conf = _extract_systemone_answer(raw, "intent")
    if not intent_val:
        return None

    return {
        "intent": intent_val,
        "cleanedCommand": _strip_wake_word(request.transcript),
        "confidence": intent_conf,
        "statusText": "",
    }


async def _post_systemone(payload: dict[str, object]) -> dict[str, object] | None:
    url = f"{settings.decision_model_url.rstrip('/')}/v1/systemone"
    try:
        response = await http_client.get_client().post(url, json=payload, timeout=settings.decision_model_timeout_seconds)
        response.raise_for_status()
        data = response.json()
        return data if isinstance(data, dict) else None
    except (httpx.HTTPError, ValueError):
        return None


def _extract_systemone_answer(data: dict[str, object], key: str) -> tuple[str, float]:
    container = data.get("answers") or data.get("results") or data
    if not isinstance(container, dict):
        return "", 0.0
    entry = container.get(key)
    if isinstance(entry, dict):
        value = entry.get("value") or entry.get("answer") or entry.get("label") or entry.get("choice") or ""
        probs = entry.get("probabilities") or entry.get("scores")
        conf = _float(entry.get("confidence") or entry.get("probability") or entry.get("score"))
        if conf == 0.0 and isinstance(probs, dict) and str(value) in probs:
            conf = _float(probs[str(value)])
        return _string(value), max(0.0, min(conf or 0.85, 1.0))
    if entry is not None:
        return _string(entry), 0.85
    return "", 0.0


def _extract_click_target(text: str) -> str:
    match = re.search(
        r"\b(?:click|double[- ]?click|select|hover|move to)\s+(?:on\s+)?(?:the\s+)?([^\n,.]+)",
        text,
        re.IGNORECASE,
    )
    return _clean_target_value(match.group(1)) if match else ""


async def _call_small_model(request: SmallModelRouteRequest) -> str:
    payload = {
        "model": settings.small_llm_model,
        "stream": False,
        "temperature": settings.small_llm_default_temperature,
        "max_tokens": settings.small_llm_default_max_tokens,
        "messages": [
            {
                "role": "system",
                "content": (
                    "You are the fast routing model for WinClicky. "
                    "Classify the user's request and extract only routing fields. "
                    "Return exactly one JSON object with no markdown, prose, or reasoning. "
                    "Allowed intents: ignore, text_only, screen_question, desktop_action, "
                    "shell_action, clarification_needed. "
                    "Never create executable desktop actions or shell commands."
                ),
            },
            {
                "role": "user",
                "content": _build_routing_prompt(request),
            },
        ],
    }

    try:
        response = await http_client.get_client().post(
            f"{settings.small_llm_server_url.rstrip('/')}/v1/chat/completions",
            json=payload,
            timeout=45.0,
        )
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"small LLM request failed: {exc}") from exc

    data = response.json()
    try:
        return str(data["choices"][0]["message"]["content"]).strip()
    except (KeyError, IndexError, TypeError) as exc:
        raise HTTPException(status_code=502, detail="small LLM returned an unexpected response") from exc


async def _call_small_model_for_always_on(request: AlwaysOnClassifyRequest) -> str:
    payload = {
        "model": settings.small_llm_model,
        "stream": False,
        "temperature": 0.0,
        "max_tokens": 128,
        "messages": [
            {
                "role": "system",
                "content": (
                    "You classify always-on speech for WinClicky. "
                    "Return exactly one JSON object with no markdown, prose, or reasoning. "
                    "Allowed intents: ignore, wake, command, continuation, cancel. "
                    "Use cancel for stop, cancel that, never mind, hold on, or interruption. "
                    "Use wake only when the transcript is just the wake phrase. "
                    "Use command only for clear actionable requests. "
                    "Use continuation for follow-ups to the active task. "
                    "Use ignore for background speech, fragments, or uncertain text."
                ),
            },
            {
                "role": "user",
                "content": _build_always_on_prompt(request),
            },
        ],
    }

    try:
        response = await http_client.get_client().post(
            f"{settings.small_llm_server_url.rstrip('/')}/v1/chat/completions",
            json=payload,
            timeout=20.0,
        )
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"small LLM request failed: {exc}") from exc

    data = response.json()
    try:
        return str(data["choices"][0]["message"]["content"]).strip()
    except (KeyError, IndexError, TypeError) as exc:
        raise HTTPException(status_code=502, detail="small LLM returned an unexpected response") from exc


def _build_routing_prompt(request: SmallModelRouteRequest) -> str:
    prompt = request.user_prompt.strip()
    transcript = request.transcript.strip()
    active_window = request.active_window.strip() or "unknown"
    screen_available = "true" if request.screen_available else "false"
    return (
        "Return JSON with these keys: "
        "intent, cleanedUserRequest, needsScreen, needsLocate, needsUia, needsVision, "
        "target, typedText, key, confidence, statusText.\n"
        "Rules:\n"
        "- Use desktop_action for click, type, press, scroll, move, open, select, or GUI control requests.\n"
        "- Use screen_question for questions about what is visible on screen.\n"
        "- Use shell_action only when the user clearly asks for terminal, command, script, build, test, git, or file-system work.\n"
        "- Use text_only for normal questions that do not need the screen or tools.\n"
        "- Use clarification_needed when the request is ambiguous.\n"
        "- Use ignore for background speech or non-command fragments.\n"
        "- For desktop_action, set target to the UI target when present.\n"
        "- For typing, set typedText to the exact text to type.\n"
        "- For key presses, set key to the requested key or hotkey.\n"
        "- statusText must be a short phrase suitable for speech.\n"
        f"Screen available: {screen_available}\n"
        f"Active window: {active_window}\n"
        f"Transcript: {transcript}\n"
        f"User request: {prompt}"
    )


def _build_always_on_prompt(request: AlwaysOnClassifyRequest) -> str:
    return (
        "Return JSON with these keys: intent, cleanedCommand, confidence, statusText.\n"
        "Rules:\n"
        "- Wake word is winclicky. Treat 'win clicky' as the same wake word.\n"
        "- If transcript starts with the wake word and includes a command, intent=command and remove the wake word from cleanedCommand.\n"
        "- If transcript is only the wake word, intent=wake.\n"
        "- If wakeWindowActive=true and transcript is actionable, intent=command.\n"
        "- If agentRunning=true and transcript asks to stop/cancel/never mind/hold on, intent=cancel.\n"
        "- Use ignore for background speech, dictation fragments, uncertain text, or commands not directed at WinClicky.\n"
        "- statusText must be a short toolbar phrase.\n"
        f"agentRunning: {request.agent_running}\n"
        f"wakeWindowActive: {request.wake_window_active}\n"
        f"activeTaskSummary: {request.active_task_summary}\n"
        f"recentAssistantResponse: {request.recent_assistant_response}\n"
        f"transcript: {request.transcript.strip()}"
    )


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
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def _normalize_response(
    data: dict[str, object],
    request: SmallModelRouteRequest,
    raw_text: str,
) -> SmallModelRouteResponse:
    intent = _string(data.get("intent")).lower()
    if intent not in ALLOWED_INTENTS:
        intent = "clarification_needed"

    deterministic_intent = _deterministic_intent(request.user_prompt)
    if deterministic_intent:
        intent = deterministic_intent

    cleaned_request = _string(data.get("cleanedUserRequest")) or request.user_prompt.strip()
    confidence = _float(data.get("confidence"))
    confidence = max(0.0, min(confidence, 1.0))

    target = _clean_target_value(_string(data.get("target")))
    typed_text = _string(data.get("typedText"))
    key = _string(data.get("key"))
    needs_screen = _bool(data.get("needsScreen"))
    needs_locate = _bool(data.get("needsLocate"))
    needs_uia = _bool(data.get("needsUia"))
    needs_vision = _bool(data.get("needsVision"))
    status_text = _string(data.get("statusText"))

    normalized_prompt = _normalize_text(request.user_prompt)
    normalized_target = _normalize_text(target)

    if intent == "desktop_action":
        if _looks_like_type_request(request.user_prompt) and not typed_text:
            typed_text = _extract_type_text(request.user_prompt)

        if not _looks_like_type_request(request.user_prompt):
            typed_text = ""
        elif _normalize_text(typed_text) in {normalized_prompt, normalized_target}:
            typed_text = ""

        if not _looks_like_key_request(request.user_prompt):
            key = ""
        elif _normalize_text(key) in {normalized_prompt, normalized_target}:
            key = ""

        if target and _looks_like_visual_target_action(request.user_prompt):
            needs_screen = True
            needs_locate = True

        if _looks_like_type_request(request.user_prompt) and target:
            needs_screen = True
            needs_uia = True
            needs_locate = True

        if _looks_like_key_request(request.user_prompt) and not _looks_like_visual_target_action(request.user_prompt):
            needs_screen = False
            needs_locate = False
            needs_uia = False
            needs_vision = False
            target = ""

        if _looks_like_wait_request(request.user_prompt):
            needs_screen = False
            needs_locate = False
            needs_uia = False
            needs_vision = False
            target = ""

    elif intent == "screen_question":
        needs_screen = True
        needs_locate = False
        needs_uia = False
        needs_vision = True
        target = ""
        typed_text = ""
        key = ""
    elif intent in {"text_only", "shell_action", "ignore", "clarification_needed"}:
        needs_locate = False
        needs_uia = False
        needs_vision = False
        target = ""
        if intent != "clarification_needed":
            needs_screen = False
        if intent != "desktop_action":
            typed_text = ""
            key = ""

    if _is_bad_status_text(status_text):
        status_text = _default_status_text(intent, target)
    if intent == "desktop_action" and _looks_like_wait_request(request.user_prompt):
        status_text = "I am waiting."

    return SmallModelRouteResponse(
        intent=intent,
        cleanedUserRequest=cleaned_request,
        needsScreen=needs_screen,
        needsLocate=needs_locate,
        needsUia=needs_uia,
        needsVision=needs_vision,
        target=target,
        typedText=typed_text,
        key=key,
        confidence=confidence,
        statusText=status_text,
        rawModelText=raw_text,
    )


def _normalize_always_on_response(
    data: dict[str, object],
    request: AlwaysOnClassifyRequest,
    raw_text: str,
    fallback: AlwaysOnClassifyResponse,
) -> AlwaysOnClassifyResponse:
    intent = _string(data.get("intent")).lower()
    if intent not in ALLOWED_ALWAYS_ON_INTENTS:
        return fallback

    cleaned_command = _strip_wake_word(_string(data.get("cleanedCommand")) or request.transcript)
    confidence = max(0.0, min(_float(data.get("confidence")), 1.0))
    status_text = _string(data.get("statusText"))

    deterministic = _deterministic_always_on(request)
    if deterministic.intent in {"wake", "cancel"}:
        return deterministic
    if deterministic.intent == "command" and deterministic.confidence >= 0.85:
        return deterministic
    if intent == "wake" and not (_is_wake_only(_normalize_text(request.transcript)) or _starts_with_wake(_normalize_text(request.transcript))):
        return fallback
    if intent in {"command", "continuation"} and not _cleaned_command_is_grounded(cleaned_command, request.transcript):
        return fallback
    if intent == "command" and confidence < 0.72 and not request.wake_window_active:
        return fallback
    if intent == "continuation" and (
        confidence < 0.65 or (not request.agent_running and not request.active_task_summary)
    ):
        return fallback

    return AlwaysOnClassifyResponse(
        intent=intent,
        cleanedCommand=cleaned_command,
        confidence=confidence or fallback.confidence,
        statusText=status_text or _default_always_on_status(intent),
        rawModelText=raw_text,
    )


def _deterministic_always_on(request: AlwaysOnClassifyRequest) -> AlwaysOnClassifyResponse:
    transcript = request.transcript.strip()
    normalized = _normalize_text(transcript)
    without_wake = _strip_wake_word(transcript)

    if not normalized or len(normalized) < 2:
        return _always_on_response("ignore", "", 0.0, "")

    if _is_clicky_interrupt_phrase(normalized):
        return _always_on_response("cancel", "", 0.96, "Listening.")

    if _is_cancel_phrase(normalized):
        return _always_on_response("cancel", "", 0.95, "Canceling.")

    if _is_wake_only(normalized):
        return _always_on_response("wake", "", 0.98, "Awake.")

    if _is_self_echo(normalized, request.recent_assistant_response):
        return _always_on_response("ignore", "", 0.92, "")

    if _starts_with_wake(normalized):
        command = without_wake or transcript
        if _looks_like_actionable_command(command):
            return _always_on_response("command", command, 0.92, "Command heard.")
        return _always_on_response("wake", "", 0.9, "Awake.")

    if request.wake_window_active and _looks_like_actionable_command(transcript):
        return _always_on_response("command", transcript, 0.86, "Command heard.")

    if request.agent_running and _looks_like_continuation(transcript):
        return _always_on_response("continuation", transcript, 0.78, "Continuing.")

    if _looks_like_explicit_command(normalized):
        return _always_on_response("command", transcript, 0.82, "Command heard.")

    return _always_on_response("ignore", "", 0.45, "")


def _always_on_response(
    intent: str,
    cleaned_command: str,
    confidence: float,
    status_text: str,
) -> AlwaysOnClassifyResponse:
    return AlwaysOnClassifyResponse(
        intent=intent,
        cleanedCommand=cleaned_command.strip(),
        confidence=confidence,
        statusText=status_text,
        rawModelText="",
    )


def _is_wake_only(normalized: str) -> bool:
    return normalized in {"winclicky", "win clicky", "win clickie", "win click"}


def _starts_with_wake(normalized: str) -> bool:
    return normalized.startswith("winclicky ") or normalized.startswith("win clicky ") or normalized.startswith("win clickie ")


def _strip_wake_word(text: str) -> str:
    return re.sub(r"^\s*(?:winclicky|win\s+clicky|win\s+clickie)\b[\s,.:;-]*", "", text, flags=re.IGNORECASE).strip()


def _is_clicky_interrupt_phrase(normalized: str) -> bool:
    return bool(re.search(r"^(?:hey|hi|okay|ok)\s+click(?:y|ie)?\b", normalized))


def _is_cancel_phrase(normalized: str) -> bool:
    return bool(re.search(r"^(stop|cancel|cancel that|never mind|nevermind|hold on|pause|abort|forget it)\b", normalized))


def _is_self_echo(normalized_transcript: str, recent_assistant_response: str) -> bool:
    recent = _normalize_text(recent_assistant_response)
    if not normalized_transcript or not recent:
        return False
    if normalized_transcript == recent or (len(normalized_transcript) >= 6 and normalized_transcript in recent):
        return True
    if difflib.SequenceMatcher(None, normalized_transcript, recent).ratio() >= 0.72:
        return True
    t_words = {w for w in normalized_transcript.split() if len(w) > 2}
    r_words = {w for w in recent.split() if len(w) > 2}
    if not t_words or not r_words:
        return False
    matched = sum(
        1 for tw in t_words
        if tw in r_words or any(rw.startswith(tw) or tw.startswith(rw) for rw in r_words)
    )
    return (matched / len(t_words)) >= 0.75


def _looks_like_explicit_command(normalized: str) -> bool:
    if re.search(
        r"^(click|type|press|hit|scroll|open|close|quit|exit|select|drag|move|ask|find|search|look|"
        r"what is|what s|whats|tell me|describe|delete|clear|erase|backspace|"
        r"new tab|reopen|next tab|previous tab|refresh|reload|go back|go forward|"
        r"copy|paste|cut|undo|redo|save|maximize|minimize|switch window)\b",
        normalized,
    ):
        return True
    if re.search(
        r"^(?:go to|navigate to)\s+(?:www\s+)?[a-z0-9][a-z0-9-]*(?:\s+[a-z0-9][a-z0-9-]*){0,4}\s+(?:com|net|org|io|ai|dev|app|co|edu|gov|tv|me)\b",
        normalized,
    ):
        return True
    if re.search(r"^(?:url|u r l|d u r l|address|location)\s+bar\b", normalized):
        return True
    return bool(re.search(r"\btype\b.+\b(?:url|address|location)\s+bar\b", normalized))


def _looks_like_actionable_command(text: str) -> bool:
    return _looks_like_explicit_command(_normalize_text(text))


def _looks_like_continuation(text: str) -> bool:
    return bool(re.search(r"\b(yes|no|that one|continue|do it|try again|go ahead|next|back|stop|cancel)\b", text, re.IGNORECASE))


def _default_always_on_status(intent: str) -> str:
    if intent == "wake":
        return "Awake."
    if intent in {"command", "continuation"}:
        return "Command heard."
    if intent == "cancel":
        return "Canceling."
    return ""


def _cleaned_command_is_grounded(cleaned_command: str, transcript: str) -> bool:
    cleaned = _normalize_text(_strip_wake_word(cleaned_command))
    source = _normalize_text(_strip_wake_word(transcript))
    if not cleaned:
        return False
    if cleaned == source or cleaned in source or source in cleaned:
        return True

    cleaned_words = {word for word in cleaned.split() if len(word) > 2}
    source_words = {word for word in source.split() if len(word) > 2}
    if not cleaned_words:
        return False
    overlap = len(cleaned_words & source_words) / len(cleaned_words)
    return overlap >= 0.65


def _string(value: object) -> str:
    return str(value).strip() if value is not None else ""


def _bool(value: object) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "y"}
    return bool(value)


def _float(value: object) -> float:
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"high", "true", "yes"}:
            return 0.9
        if normalized == "medium":
            return 0.6
        if normalized in {"low", "false", "no"}:
            return 0.2
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _looks_like_type_request(text: str) -> bool:
    return bool(re.search(r"\b(type|write|enter|search for)\b", text, re.IGNORECASE))


def _looks_like_key_request(text: str) -> bool:
    return bool(re.search(r"\b(press|hotkey|ctrl|shift|alt|tab|enter|escape|esc)\b", text, re.IGNORECASE))


def _looks_like_wait_request(text: str) -> bool:
    return bool(re.search(r"^\s*(wait|pause)\b", text, re.IGNORECASE))


def _looks_like_visual_target_action(text: str) -> bool:
    return bool(re.search(r"\b(click|double[- ]?click|open|select|move|hover|drag|scroll)\b", text, re.IGNORECASE))


def _normalize_text(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9]+", " ", text.lower())).strip()


def _default_status_text(intent: str, target: str) -> str:
    if intent == "desktop_action":
        return f"I am finding {target}." if target else "I am checking the screen."
    if intent == "screen_question":
        return "I am checking the screen."
    if intent == "shell_action":
        return "I am checking the command."
    if intent == "text_only":
        return "I am thinking."
    if intent == "ignore":
        return ""
    return "I need a little more detail."


def _clean_target_value(value: str) -> str:
    cleaned = re.sub(r"\s+", " ", value.replace("_", " ")).strip()
    if _normalize_text(cleaned) in {"ui target", "target", "control", "element"}:
        return ""
    return cleaned


def _is_bad_status_text(value: str) -> bool:
    normalized = value.strip().lower()
    if normalized in {"", "processing", "working", "ok", "information available"}:
        return True
    if "ui target" in normalized:
        return True
    if normalized.startswith("system "):
        return True
    return bool(re.search(r"\b(screen available|active window|user request|transcript)\s*:", normalized))


def _deterministic_intent(text: str) -> str | None:
    if re.search(r"\b(run|execute)\s+[\w.-]+|\b(dotnet|npm|python|git|cargo|uv|pip)\b", text, re.IGNORECASE):
        return "shell_action"
    if re.search(
        r"\b(click|double[- ]?click|type|write|enter|press|hit|hotkey|scroll|move|hover|drag|open|close|quit|exit|select|delete|clear|erase|backspace)\b",
        text,
        re.IGNORECASE,
    ):
        return "desktop_action"
    if re.search(
        r"\b(what am i looking at|what is on|what's on|screen|visible|window|error|dialog)\b",
        text,
        re.IGNORECASE,
    ):
        return "screen_question"
    if re.search(r"^\s*(what|why|how|which|who|when)\b", text, re.IGNORECASE):
        return "text_only"
    return None


def _extract_type_text(text: str) -> str:
    match = re.search(
        r"\b(?:type|write|enter|search for)\s+(?:the\s+text\s+)?[\"']?([^\"'\n]+?)[\"']?(?:\s+(?:into|in|then|and|press|hit)\b|$)",
        text,
        re.IGNORECASE,
    )
    return match.group(1).strip() if match else ""
