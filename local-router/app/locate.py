import httpx
from fastapi import APIRouter, HTTPException

from . import http_client
from .config import settings
from .schemas import LocateRequest, LocateResult

router = APIRouter()


@router.post("/locate", response_model=LocateResult)
async def locate(request: LocateRequest) -> LocateResult:
    payload = request.model_dump()
    payload["max_new_tokens"] = payload["max_new_tokens"] or settings.locate_default_max_tokens
    payload["generation_mode"] = payload["generation_mode"] or settings.locate_default_generation_mode
    payload["temperature"] = (
        payload["temperature"]
        if payload["temperature"] is not None
        else settings.locate_default_temperature
    )

    try:
        response = await http_client.get_client().post(
            f"{settings.locate_server_url.rstrip('/')}/locate",
            json=payload,
            timeout=180.0,
        )
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"Locate3b request failed: {exc}") from exc

    return LocateResult.model_validate(response.json())
