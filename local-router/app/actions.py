import json
from collections.abc import AsyncIterator

import httpx
from fastapi import APIRouter, HTTPException

from . import http_client
from .config import settings
from .schemas import ActionPlan, RunActionRequest, RunActionResponse

router = APIRouter()

ALLOWED_ACTION_TYPES = {
    "move_mouse",
    "click",
    "double_click",
    "drag",
    "type_text",
    "press",
    "hotkey",
    "scroll",
    "move_relative",
    "wait",
    "wait_for",
    "activate_app",
    "launch_app",
}


@router.post("/run-action", response_model=RunActionResponse)
async def run_action(request: RunActionRequest) -> RunActionResponse:
    if not settings.enable_desktop_actions:
        raise HTTPException(status_code=403, detail="desktop actions are disabled")

    _validate_plan(request.plan)

    try:
        response = await http_client.get_client().post(
            f"{settings.desktop_action_url.rstrip('/')}/actions/run",
            json=request.model_dump(by_alias=True),
            timeout=60.0,
        )
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"desktop action service request failed: {exc}") from exc

    return RunActionResponse.model_validate(response.json())


async def stream_run_action(plan: ActionPlan) -> AsyncIterator[dict[str, object]]:
    if not settings.enable_desktop_actions:
        raise HTTPException(status_code=403, detail="desktop actions are disabled")

    _validate_plan(plan)
    payload = RunActionRequest(plan=plan).model_dump(by_alias=True)

    try:
        async with http_client.get_client().stream(
            "POST",
            f"{settings.desktop_action_url.rstrip('/')}/actions/stream",
            json=payload,
            timeout=60.0,
        ) as response:
                response.raise_for_status()
                data_lines: list[str] = []
                event_type = "message"
                async for line in response.aiter_lines():
                    if not line:
                        if data_lines:
                            data = "\n".join(data_lines)
                            data_lines.clear()
                            try:
                                value = json.loads(data)
                            except json.JSONDecodeError:
                                value = {"message": data}
                            if isinstance(value, dict):
                                value.setdefault("type", event_type)
                                yield value
                            event_type = "message"
                        continue

                    if line.lower().startswith("event:"):
                        event_type = line[len("event:") :].strip() or "message"
                        continue
                    if line.lower().startswith("data:"):
                        data_lines.append(line[len("data:") :].strip())
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"desktop action service stream failed: {exc}") from exc


def validate_plan(plan: ActionPlan) -> None:
    _validate_plan(plan)


def _validate_plan(plan: ActionPlan) -> None:
    if plan.refusal:
        raise HTTPException(status_code=400, detail=plan.refusal)
    if not plan.actions:
        raise HTTPException(status_code=400, detail="action plan has no actions")
    if len(plan.actions) > settings.action_max_steps:
        raise HTTPException(status_code=400, detail="action plan has too many steps")
    if plan.coordinate_space not in {"screenshot", "screen"}:
        raise HTTPException(status_code=400, detail="unsupported action coordinate space")

    for action in plan.actions:
        if action.type not in ALLOWED_ACTION_TYPES:
            raise HTTPException(status_code=400, detail=f"unsupported action type: {action.type}")
        if action.type in {"click", "double_click", "move_mouse"} and (action.x is None or action.y is None):
            raise HTTPException(status_code=400, detail=f"{action.type} requires x and y")
        if action.type == "drag" and (
            action.start_x is None or action.start_y is None or action.end_x is None or action.end_y is None
        ):
            raise HTTPException(status_code=400, detail="drag requires startX, startY, endX, and endY")
        if action.type == "move_relative" and action.delta_x is None and action.delta_y is None:
            raise HTTPException(status_code=400, detail="move_relative requires deltaX or deltaY")
        if action.type == "scroll" and action.amount is None:
            raise HTTPException(status_code=400, detail="scroll requires amount")
        if action.type == "type_text" and not action.text:
            raise HTTPException(status_code=400, detail="type_text requires text")
        if action.type == "press" and not action.key:
            raise HTTPException(status_code=400, detail="press requires key")
        if action.type == "hotkey" and not action.keys:
            raise HTTPException(status_code=400, detail="hotkey requires keys")
        if action.type == "wait_for" and not action.text:
            raise HTTPException(status_code=400, detail="wait_for requires text condition")
        if action.type == "activate_app" and not action.text:
            raise HTTPException(status_code=400, detail="activate_app requires app text")
        if action.type == "launch_app" and not action.text:
            raise HTTPException(status_code=400, detail="launch_app requires app name")
