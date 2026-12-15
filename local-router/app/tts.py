import asyncio
import subprocess
import uuid
from pathlib import Path

import httpx
from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

from . import http_client
from .config import settings
from .schemas import TtsRequest
from .text_cleaning import clean_spoken_text

router = APIRouter()


@router.post("/tts")
async def text_to_speech(request: TtsRequest) -> Response:
    text = clean_spoken_text(request.text)
    if not text:
        raise HTTPException(status_code=400, detail="Missing text")

    if settings.tts_provider.lower() == "kokoro":
        try:
            return await _kokoro_tts(request, text)
        except httpx.HTTPError as exc:
            if not _piper_available():
                raise HTTPException(status_code=502, detail=f"Kokoro TTS failed: {exc}") from exc

    return await asyncio.to_thread(_piper_tts, request, text)


async def _kokoro_tts(request: TtsRequest, text: str) -> Response:
    payload = {
        "text": text,
        "voice": request.voice or settings.kokoro_voice,
        "speed": request.speed if request.speed is not None else settings.kokoro_speed,
        "lang": request.lang,
    }
    response = await http_client.get_client().post(settings.kokoro_tts_url, json=payload, timeout=120.0)
    response.raise_for_status()
    return Response(content=response.content, media_type="audio/wav")


def _piper_available() -> bool:
    return Path(settings.piper_exe).exists() and Path(settings.piper_model).exists()


def _piper_tts(request: TtsRequest, text: str) -> Response:
    if not _piper_available():
        raise HTTPException(status_code=503, detail="No TTS provider is available")

    tmp = Path(settings.router_tmp)
    tmp.mkdir(parents=True, exist_ok=True)
    output = tmp / f"piper-{uuid.uuid4().hex}.wav"
    command = [
        settings.piper_exe,
        "--model",
        settings.piper_model,
        "--output_file",
        str(output),
        "--quiet",
    ]
    if settings.piper_config:
        command.extend(["--config", settings.piper_config])

    try:
        subprocess.run(
            command,
            input=text,
            text=True,
            capture_output=True,
            check=True,
            timeout=120,
        )
        audio = output.read_bytes()
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.strip() or exc.stdout.strip() or str(exc)
        raise HTTPException(status_code=502, detail=f"Piper TTS failed: {detail}") from exc
    finally:
        output.unlink(missing_ok=True)

    return Response(content=audio, media_type="audio/wav")
