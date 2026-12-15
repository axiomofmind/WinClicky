import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from . import actions, agent, chat, http_client, locate, small_model, transcribe, tts, vision
from .config import settings


@asynccontextmanager
async def _lifespan(_app: FastAPI) -> AsyncIterator[None]:
    http_client.get_client()
    try:
        yield
    finally:
        await http_client.close_client()


app = FastAPI(title="WinLocalClicky Local Router", lifespan=_lifespan)
app.include_router(chat.router)
app.include_router(locate.router)
app.include_router(transcribe.router)
app.include_router(tts.router)
app.include_router(vision.router)
app.include_router(actions.router)
app.include_router(small_model.router)
app.include_router(agent.router)


@app.get("/health")
async def health() -> dict[str, object]:
    checks = await asyncio.gather(
        _status(f"{settings.llama_server_url.rstrip('/')}/health"),
        _status(f"{settings.decision_model_url.rstrip('/')}/health")
        if settings.decision_model_enabled
        else _disabled(),
        _status(f"{settings.small_llm_server_url.rstrip('/')}/health")
        if settings.small_llm_enabled
        else _disabled(),
        _status(f"{settings.whisper_server_url.rstrip('/')}/"),
        _status(settings.kokoro_tts_url.replace("/tts", "/health")),
        _status(f"{settings.locate_server_url.rstrip('/')}/health"),
        _status(f"{settings.vision_server_url.rstrip('/')}/health")
        if settings.vision_enabled
        else _disabled(),
        _status(f"{settings.desktop_action_url.rstrip('/')}/health"),
        _status(f"{settings.shell_action_url.rstrip('/')}/health"),
    )
    (
        llama_status,
        d1_status,
        small_llm_status,
        whisper_status,
        kokoro_status,
        locate_status,
        vision_status,
        desktop_status,
        shell_status,
    ) = checks

    return {
        "router": "ok",
        "llama_server_url": settings.llama_server_url,
        "llama_model": settings.llama_model,
        "llama_server": llama_status,
        "decision_model_enabled": settings.decision_model_enabled,
        "decision_model_url": settings.decision_model_url,
        "decision_model": d1_status,
        "small_llm_enabled": settings.small_llm_enabled,
        "small_llm_server_url": settings.small_llm_server_url,
        "small_llm_model": settings.small_llm_model,
        "small_llm": small_llm_status,
        "whisper_server_url": settings.whisper_server_url,
        "whisper": whisper_status,
        "tts_provider": settings.tts_provider,
        "kokoro_tts_url": settings.kokoro_tts_url,
        "kokoro": kokoro_status,
        "locate_server_url": settings.locate_server_url,
        "locate3b": locate_status,
        "vision_enabled": settings.vision_enabled,
        "vision_server_url": settings.vision_server_url,
        "vision_model": settings.vision_model,
        "vision": vision_status,
        "desktop_action_url": settings.desktop_action_url,
        "desktop_action": desktop_status,
        "shell_action_url": settings.shell_action_url,
        "shell_action": shell_status,
    }


async def _disabled() -> str:
    return "disabled"


async def _status(url: str) -> str:
    try:
        response = await http_client.get_client().get(url, timeout=1.0)
        return "ok" if response.status_code < 500 else f"error:{response.status_code}"
    except Exception:
        return "offline"
