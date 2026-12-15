import json
import re
import time
import uuid
from collections.abc import AsyncIterator

import httpx
from fastapi import APIRouter
from fastapi.responses import StreamingResponse

from .actions import stream_run_action
from .config import settings
from . import http_client, observation_cache
from .chat import chat, try_build_fast_action_plan
from .llm_planner import plan_with_llm
from .planner import executable_action_plan, plan_task, should_fallback
from .schemas import ActionPlan, AgentEvent, ChatRequest, ChatResponse, Point, ScreenPayload, SmallModelRouteRequest
from .small_model import classify_request
from .vision import analyze_screen

router = APIRouter(prefix="/agent")


@router.post("/run")
async def run_agent(request: ChatRequest) -> StreamingResponse:
    session_id = uuid.uuid4().hex

    async def stream() -> AsyncIterator[str]:
        started = time.perf_counter()
        yield _sse(
            AgentEvent(
                type="session_started",
                sessionId=session_id,
                message="Agent session started.",
                data={"elapsedMs": _elapsed_ms(started)},
            )
        )
        yield _sse(
            AgentEvent(
                type="heard_command",
                sessionId=session_id,
                message=request.user_prompt,
                data={"elapsedMs": _elapsed_ms(started)},
            )
        )
        yield _sse(
            AgentEvent(
                type="captured_screen" if request.screens else "skipped_screen_capture",
                sessionId=session_id,
                message="Screen capture is available." if request.screens else "Screen capture skipped before routing.",
                data={"screenCount": len(request.screens), "elapsedMs": _elapsed_ms(started)},
            )
        )

        fast_plan = try_build_fast_action_plan(request)
        if fast_plan and not request.screens:
            async for event in _run_immediate_action_plan(session_id, request, fast_plan, started):
                yield event
            return

        yield _sse(
            AgentEvent(
                type="status",
                sessionId=session_id,
                message="Classifying request.",
                data={"elapsedMs": _elapsed_ms(started)},
            )
        )

        route = request.route
        if route is not None:
            yield _sse(
                AgentEvent(
                    type="classified_intent",
                    sessionId=session_id,
                    message=route.status_text,
                    data={**route.model_dump(by_alias=True), "reusedRoute": True, "elapsedMs": _elapsed_ms(started)},
                )
            )
        else:
            try:
                route = await classify_request(
                    SmallModelRouteRequest(
                        userPrompt=request.user_prompt,
                        screenAvailable=bool(request.screens),
                    )
                )
                yield _sse(
                    AgentEvent(
                        type="classified_intent",
                        sessionId=session_id,
                        message=route.status_text,
                        data={**route.model_dump(by_alias=True), "elapsedMs": _elapsed_ms(started)},
                    )
                )
            except Exception as exc:
                yield _sse(
                    AgentEvent(
                        type="status",
                        sessionId=session_id,
                        message=f"Small model routing skipped: {exc}",
                    )
                )

        if route and route.intent == "ignore":
            yield _sse(
                AgentEvent(
                    type="done",
                    sessionId=session_id,
                    message="Ignored non-command input.",
                    data={"elapsedMs": _elapsed_ms(started)},
                )
            )
            return

        if route and route.intent == "clarification_needed":
            heard = request.user_prompt.strip()
            clarification = (
                f"I didn't catch a clear command from \"{heard}\". Please repeat what you want me to do."
                if heard
                else "I didn't catch a clear command. Please repeat what you want me to do."
            )
            clarification_response = ChatResponse(
                text=f"{clarification} [POINT:none]",
                spoken_text=clarification,
            )
            yield _sse(
                AgentEvent(
                    type="speech_ready",
                    sessionId=session_id,
                    message=clarification,
                    data={"text": clarification, "elapsedMs": _elapsed_ms(started)},
                )
            )
            yield _sse(
                AgentEvent(
                    type="final_response",
                    sessionId=session_id,
                    message=clarification,
                    data=clarification_response.model_dump(by_alias=True),
                )
            )
            yield _sse(
                AgentEvent(
                    type="done",
                    sessionId=session_id,
                    message="Clarification requested.",
                    data={"elapsedMs": _elapsed_ms(started)},
                )
            )
            return

        for screen in request.screens:
            _cache_screen_metadata(screen)
        for event in _cache_event_sse(session_id):
            yield event

        should_query_uia = route is None or route.needs_uia or route.intent == "desktop_action"
        desktop_context: dict[str, object] = {}
        if should_query_uia:
            yield _sse(
                AgentEvent(
                    type="querying_uia",
                    sessionId=session_id,
                    message="Querying UIA context.",
                    data={"elapsedMs": _elapsed_ms(started)},
                )
            )
            desktop_context = await _get_desktop_context()
            for event in _cache_event_sse(session_id):
                yield event
        yield _sse(
            AgentEvent(
                type="observation_ready",
                sessionId=session_id,
                message="Initial observation is ready.",
                data={
                    "screenCount": len(request.screens),
                    "hasScreen": bool(request.screens),
                    "useLocate": request.use_locate,
                    "routeIntent": route.intent if route else "",
                    "desktopContext": desktop_context,
                    "elapsedMs": _elapsed_ms(started),
                },
            )
        )

        yield _sse(
            AgentEvent(
                type="status",
                sessionId=session_id,
                message=(route.status_text if route and route.status_text else "Planning response."),
            )
        )

        task_plan = plan_task(request, desktop_context)
        is_multi_step = bool(re.search(r"\b(and|then)\b|,", request.user_prompt, re.IGNORECASE))
        is_single_visual_click = (
            not is_multi_step
            and bool(re.search(r"^\s*(?:click|double[- ]?click|select|hover|move|drag)\b", request.user_prompt, re.IGNORECASE))
        )
        if (
            should_fallback(task_plan)
            and route
            and route.intent == "desktop_action"
            and not is_single_visual_click
        ):
            task_plan = await plan_with_llm(request, desktop_context)
        if not should_fallback(task_plan):
            async for event in _run_task_plan(session_id, request, task_plan):
                yield event
            return

        max_steps = max(1, min(request.agent_max_steps, 5))
        final_response = None
        executed_any = False
        for step_index in range(1, max_steps + 1):
            try:
                response = await chat(request)
                for event in _cache_event_sse(session_id):
                    yield event
            except Exception as exc:
                yield _sse(
                    AgentEvent(
                        type="error",
                        sessionId=session_id,
                        message=str(exc),
                    )
                )
                yield _sse(
                    AgentEvent(
                        type="done",
                        sessionId=session_id,
                        message="Agent session failed.",
                    )
                )
                return

            final_response = response
            plan = response.action_plan
            if plan and plan.actions:
                yield _sse(
                    AgentEvent(
                        type="plan_ready",
                        sessionId=session_id,
                        message=plan.summary,
                        data={
                            **plan.model_dump(by_alias=True),
                            "stepIndex": step_index,
                            "autoExecute": request.agent_auto_execute_actions,
                        },
                    )
                )

            if response.spoken_text:
                yield _sse(
                    AgentEvent(
                        type="speech_ready",
                        sessionId=session_id,
                        message=response.spoken_text,
                        data={"text": response.spoken_text, "stepIndex": step_index},
                    )
                )

            if not plan or not plan.actions:
                break

            if not request.agent_auto_execute_actions:
                break
            if plan.requires_confirmation:
                yield _sse(
                    AgentEvent(
                        type="status",
                        sessionId=session_id,
                        message="Plan requires confirmation before execution.",
                    )
                )
                break

            executable_plan = _router_executable_plan(plan)
            if executable_plan is None:
                yield _sse(
                    AgentEvent(
                        type="status",
                        sessionId=session_id,
                        message="Plan needs app-side coordinate conversion before execution.",
                    )
                )
                break

            yield _sse(
                AgentEvent(
                    type="status",
                    sessionId=session_id,
                    message=f"Running step {step_index}.",
                )
            )

            executed_count = 0
            try:
                async for action_event in stream_run_action(executable_plan):
                    event_type = str(action_event.get("type") or "action_event")
                    if event_type == "action_finished":
                        executed_count = int(action_event.get("executedActions") or executed_count)
                    yield _sse(
                        AgentEvent(
                            type=event_type,
                            sessionId=session_id,
                            message=str(action_event.get("message") or event_type),
                            data={**action_event, "stepIndex": step_index},
                        )
                    )
            except Exception as exc:
                yield _sse(
                    AgentEvent(
                        type="error",
                        sessionId=session_id,
                        message=str(exc),
                    )
                )
                break

            executed_any = True
            observation_cache.invalidate_after_actions(executable_plan.actions)
            for event in _cache_event_sse(session_id):
                yield event
            desktop_context = await _get_desktop_context()
            for event in _cache_event_sse(session_id):
                yield event
            yield _sse(
                AgentEvent(
                    type="observation_ready",
                    sessionId=session_id,
                    message="Post-action observation is ready.",
                    data={
                        "stepIndex": step_index,
                        "executedActions": executed_count,
                        "desktopContext": desktop_context,
                    },
                )
            )

            final_response = response.model_copy(update={"action_plan": None})
            yield _sse(
                AgentEvent(
                    type="status",
                    sessionId=session_id,
                    message="Action complete.",
                    data={"stepIndex": step_index},
                )
            )

            # Do not plan against a stale screenshot. A future capture event can continue the loop.
            yield _sse(
                AgentEvent(
                    type="status",
                    sessionId=session_id,
                    message="Stopping after this action until a fresh screenshot is available.",
                )
            )
            break

        if final_response is None:
            yield _sse(
                AgentEvent(
                    type="error",
                    sessionId=session_id,
                    message="Agent session ended without a response.",
                )
            )
            return

        if executed_any:
            final_response = final_response.model_copy(update={"action_plan": None})

        yield _sse(
            AgentEvent(
                type="final_response",
                sessionId=session_id,
                message=final_response.spoken_text,
                data=final_response.model_dump(by_alias=True),
            )
        )
        yield _sse(
            AgentEvent(
                type="done",
                sessionId=session_id,
                message="Agent session complete.",
            )
        )

    return StreamingResponse(stream(), media_type="text/event-stream")


def _sse(event: AgentEvent) -> str:
    payload = event.model_dump(by_alias=True)
    return f"event: {event.type}\ndata: {json.dumps(payload, separators=(',', ':'))}\n\n"


def _elapsed_ms(started: float) -> int:
    return int((time.perf_counter() - started) * 1000)


async def _run_immediate_action_plan(
    session_id: str,
    request: ChatRequest,
    action_plan: ActionPlan,
    started: float,
) -> AsyncIterator[str]:
    yield _sse(
        AgentEvent(
            type="plan_ready",
            sessionId=session_id,
            message=action_plan.summary,
            data={
                **action_plan.model_dump(by_alias=True),
                "stepIndex": 1,
                "autoExecute": request.agent_auto_execute_actions,
                "elapsedMs": _elapsed_ms(started),
            },
        )
    )

    if not request.agent_auto_execute_actions or action_plan.requires_confirmation:
        response = ChatResponse(
            text=f"{action_plan.summary} [POINT:none]",
            spoken_text=action_plan.summary,
            actionPlan=action_plan,
        )
        yield _sse(
            AgentEvent(
                type="final_response",
                sessionId=session_id,
                message=response.spoken_text,
                data=response.model_dump(by_alias=True),
            )
        )
        yield _sse(AgentEvent(type="done", sessionId=session_id, message="Agent session complete."))
        return

    yield _sse(
        AgentEvent(
            type="executing_action",
            sessionId=session_id,
            message="Executing deterministic action.",
            data={"elapsedMs": _elapsed_ms(started)},
        )
    )

    executed_count = 0
    try:
        async for action_event in stream_run_action(action_plan):
            event_type = str(action_event.get("type") or "action_event")
            if event_type == "action_finished":
                executed_count = int(action_event.get("executedActions") or executed_count)
            yield _sse(
                AgentEvent(
                    type=event_type,
                    sessionId=session_id,
                    message=str(action_event.get("message") or event_type),
                    data={**action_event, "stepIndex": 1, "elapsedMs": _elapsed_ms(started)},
                )
            )
            if event_type == "action_failed":
                response = ChatResponse(
                    text="I could not complete that action. [POINT:none]",
                    spoken_text="I could not complete that action.",
                    actionPlan=None,
                )
                yield _sse(
                    AgentEvent(
                        type="final_response",
                        sessionId=session_id,
                        message=response.spoken_text,
                        data=response.model_dump(by_alias=True),
                    )
                )
                yield _sse(AgentEvent(type="done", sessionId=session_id, message="Agent session failed."))
                return
    except Exception as exc:
        yield _sse(AgentEvent(type="error", sessionId=session_id, message=str(exc)))
        yield _sse(AgentEvent(type="done", sessionId=session_id, message="Agent session failed."))
        return

    observation_cache.invalidate_after_actions(action_plan.actions)
    for event in _cache_event_sse(session_id):
        yield event

    response = ChatResponse(
        text="Done. [POINT:none]",
        spoken_text="Done.",
        actionPlan=None,
    )
    yield _sse(
        AgentEvent(
            type="observing_result",
            sessionId=session_id,
            message="Deterministic action finished.",
            data={"executedActions": executed_count, "elapsedMs": _elapsed_ms(started)},
        )
    )
    yield _sse(
        AgentEvent(
            type="final_response",
            sessionId=session_id,
            message=response.spoken_text,
            data=response.model_dump(by_alias=True),
        )
    )
    yield _sse(AgentEvent(type="done", sessionId=session_id, message="Agent session complete."))


async def _run_task_plan(session_id: str, request: ChatRequest, task_plan) -> AsyncIterator[str]:
    yield _sse(
        AgentEvent(
            type="task_plan_ready",
            sessionId=session_id,
            message=task_plan.goal,
            data=task_plan.model_dump(by_alias=True),
        )
    )

    action_plan = executable_action_plan(task_plan)
    if action_plan and action_plan.actions:
        yield _sse(
            AgentEvent(
                type="plan_ready",
                sessionId=session_id,
                message=action_plan.summary,
                data={
                    **action_plan.model_dump(by_alias=True),
                    "stepIndex": 1,
                    "autoExecute": request.agent_auto_execute_actions,
                },
            )
        )

    if task_plan.status_text:
        yield _sse(
            AgentEvent(
                type="status",
                sessionId=session_id,
                message=task_plan.status_text,
                data={"stepIndex": 1},
            )
        )

    if not action_plan or not action_plan.actions or not request.agent_auto_execute_actions:
        response = ChatResponse(
            text=f"{task_plan.status_text or 'I can run that plan.'} [POINT:none]",
            spoken_text=task_plan.status_text or "I can run that plan.",
            actionPlan=action_plan,
        )
        yield _sse(
            AgentEvent(
                type="final_response",
                sessionId=session_id,
                message=response.spoken_text,
                data=response.model_dump(by_alias=True),
            )
        )
        yield _sse(AgentEvent(type="done", sessionId=session_id, message="Agent session complete."))
        return

    executable_plan = _router_executable_plan(action_plan)
    if executable_plan is None:
        first_point: Point | None = None
        for step in action_plan.actions:
            if step.x is not None and step.y is not None:
                first_point = Point(x=step.x, y=step.y, label=step.label or "target")
                break
        spoken = "Done."
        yield _sse(
            AgentEvent(
                type="status",
                sessionId=session_id,
                message="Plan needs app-side coordinate conversion before execution.",
            )
        )
        response = ChatResponse(
            text=f"{spoken} [POINT:{round(first_point.x)},{round(first_point.y)}:{first_point.label}]"
            if first_point
            else f"{spoken} [POINT:none]",
            spoken_text=spoken,
            point=first_point,
            actionPlan=action_plan,
        )
        yield _sse(
            AgentEvent(
                type="final_response",
                sessionId=session_id,
                message=response.spoken_text,
                data=response.model_dump(by_alias=True),
            )
        )
        yield _sse(AgentEvent(type="done", sessionId=session_id, message="Agent session complete."))
        return

    yield _sse(AgentEvent(type="status", sessionId=session_id, message="Running task recipe."))
    executed_count = 0
    try:
        async for action_event in stream_run_action(executable_plan):
            event_type = str(action_event.get("type") or "action_event")
            if event_type == "action_finished":
                executed_count = int(action_event.get("executedActions") or executed_count)
            yield _sse(
                AgentEvent(
                    type=event_type,
                    sessionId=session_id,
                    message=str(action_event.get("message") or event_type),
                    data={**action_event, "stepIndex": 1},
                )
            )
            if event_type == "action_failed":
                message = str(action_event.get("message") or "The task action failed.")
                response = ChatResponse(
                    text=f"I could not complete that task: {message} [POINT:none]",
                    spoken_text="I could not complete that task.",
                    actionPlan=None,
                )
                yield _sse(
                    AgentEvent(
                        type="final_response",
                        sessionId=session_id,
                        message=response.spoken_text,
                        data=response.model_dump(by_alias=True),
                    )
                )
                yield _sse(AgentEvent(type="done", sessionId=session_id, message="Agent session failed."))
                return
    except Exception as exc:
        yield _sse(AgentEvent(type="error", sessionId=session_id, message=str(exc)))
        yield _sse(AgentEvent(type="done", sessionId=session_id, message="Agent session failed."))
        return

    observation_cache.invalidate_after_actions(action_plan.actions)
    for event in _cache_event_sse(session_id):
        yield event

    needs_result_readout = (
        task_plan.intent == "web_search"
        and bool(re.search(r"\b(what|who|when|where|how|why|weather|price|score|time|check)\b", request.user_prompt, re.IGNORECASE))
    )
    if task_plan.intent in {"web_navigation", "app_launch", "app_close", "llm_multi_step", "context_shortcut"} or not needs_result_readout:
        if task_plan.intent == "context_shortcut":
            spoken = task_plan.goal or "Done."
        elif task_plan.intent == "llm_multi_step":
            spoken = "Done."
        elif task_plan.intent == "web_search":
            spoken = f"Searched for {_task_query(task_plan)}."
        else:
            target = _task_app(task_plan) if task_plan.intent in {"app_launch", "app_close"} else _task_query(task_plan)
            spoken = f"Closed {target}." if task_plan.intent == "app_close" else f"Opened {target}."
        response = ChatResponse(
            text=f"{spoken} [POINT:none]",
            spoken_text=spoken,
            actionPlan=None,
        )
        yield _sse(AgentEvent(type="status", sessionId=session_id, message="Task recipe complete."))
        yield _sse(
            AgentEvent(
                type="speech_ready",
                sessionId=session_id,
                message=response.spoken_text,
                data={"text": response.spoken_text, "stepIndex": 1},
            )
        )
        yield _sse(
            AgentEvent(
                type="final_response",
                sessionId=session_id,
                message=response.spoken_text,
                data=response.model_dump(by_alias=True),
            )
        )
        yield _sse(AgentEvent(type="done", sessionId=session_id, message="Agent session complete."))
        return

    fresh_screen = await _capture_desktop_screen()
    if fresh_screen is None:
        response = ChatResponse(
            text="I submitted the search, but I could not capture the result page yet. [POINT:none]",
            spoken_text="I submitted the search, but I could not capture the result page yet.",
            actionPlan=None,
        )
    else:
        _cache_screen_metadata(fresh_screen)
        for event in _cache_event_sse(session_id):
            yield event
        yield _sse(
            AgentEvent(
                type="observation_ready",
                sessionId=session_id,
                message="Fresh result-page screenshot is ready.",
                data={
                    "stepIndex": 1,
                    "executedActions": executed_count,
                    "screenCount": 1,
                    "hasScreen": True,
                },
            )
        )

        query = _task_query(task_plan)
        try:
            vision = await analyze_screen(
                prompt=(
                    f"Read the visible search result page for this query: {query}. "
                    "Return the direct answer if visible; otherwise summarize the top visible result."
                ),
                screen=fresh_screen,
                max_tokens=220,
                temperature=0.0,
            )
            for event in _cache_event_sse(session_id):
                yield event
            spoken = vision.summary.strip().rstrip(".")
            if spoken:
                spoken += "."
            else:
                spoken = f"I searched for {query}, but I could not read a useful answer from the visible page."
            response = ChatResponse(
                text=f"{spoken} [POINT:none]",
                spoken_text=spoken,
                vision=vision,
                actionPlan=None,
            )
        except Exception as exc:
            response = ChatResponse(
                text=f"I submitted the search, but screen reading failed: {exc} [POINT:none]",
                spoken_text="I submitted the search, but screen reading failed.",
                actionPlan=None,
            )

    yield _sse(AgentEvent(type="status", sessionId=session_id, message="Task recipe complete."))
    if response.spoken_text:
        yield _sse(
            AgentEvent(
                type="speech_ready",
                sessionId=session_id,
                message=response.spoken_text,
                data={"text": response.spoken_text, "stepIndex": 1},
            )
        )
    yield _sse(
        AgentEvent(
            type="final_response",
            sessionId=session_id,
            message=response.spoken_text,
            data=response.model_dump(by_alias=True),
        )
    )
    yield _sse(AgentEvent(type="done", sessionId=session_id, message="Agent session complete."))


def _task_query(task_plan) -> str:
    for step in task_plan.steps:
        if step.query:
            return step.query
    return task_plan.goal


def _task_app(task_plan) -> str:
    for step in task_plan.steps:
        if step.app:
            return step.app
    return task_plan.goal


async def _capture_desktop_screen() -> ScreenPayload | None:
    try:
        response = await http_client.get_client().get(
            f"{settings.desktop_action_url.rstrip('/')}/screenshot",
            timeout=8.0,
        )
        response.raise_for_status()
        return ScreenPayload.model_validate(response.json())
    except Exception:
        return None


async def _get_desktop_context() -> dict[str, object]:
    try:
        response = await http_client.get_client().get(
            f"{settings.desktop_action_url.rstrip('/')}/context",
            timeout=1.5,
        )
        response.raise_for_status()
        data = response.json()
        if isinstance(data, dict):
            key = observation_cache.uia_key(observation_cache.active_window_identity(data))
            cached = observation_cache.get(key)
            if isinstance(cached, dict):
                observation_cache.record_cache_hit("uia", key)
                return cached
            observation_cache.set_value(key, data, observation_cache.UIA_TTL_SECONDS)
            return data
        return {}
    except Exception:
        return {}


def _cache_screen_metadata(screen: ScreenPayload) -> None:
    key = observation_cache.screen_metadata_key(screen)
    cached = observation_cache.get(key)
    if isinstance(cached, dict):
        observation_cache.record_cache_hit("screenshot_metadata", key)
        return
    observation_cache.set_value(
        key,
        {
            "label": screen.label,
            "screenNumber": screen.screen_number,
            "width": screen.screenshot_width_pixels,
            "height": screen.screenshot_height_pixels,
        },
        observation_cache.SCREENSHOT_TTL_SECONDS,
    )


def _cache_event_sse(session_id: str) -> list[str]:
    events: list[str] = []
    for event in observation_cache.take_events():
        kind = str(event.get("kind") or "")
        event_type = "using_cached_observation" if kind != "cache_invalidated" else "cache_invalidated"
        message = (
            f"Using cached {kind} observation."
            if event_type == "using_cached_observation"
            else f"Observation cache invalidated: {event.get('key') or ''}."
        )
        events.append(
            _sse(
                AgentEvent(
                    type=event_type,
                    sessionId=session_id,
                    message=message,
                    data=event,
                )
            )
        )
    return events


def _router_executable_plan(plan: ActionPlan) -> ActionPlan | None:
    if plan.coordinate_space == "screen":
        return plan

    if plan.coordinate_space != "screenshot":
        return None

    if any(_action_has_absolute_coordinates(action.model_dump(by_alias=True)) for action in plan.actions):
        return None

    return plan.model_copy(update={"coordinate_space": "screen"})


def _action_has_absolute_coordinates(action: dict[str, object]) -> bool:
    coordinate_keys = ("x", "y", "startX", "startY", "endX", "endY")
    return any(action.get(key) is not None for key in coordinate_keys)
