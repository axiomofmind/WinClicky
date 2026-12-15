import httpx
from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from . import http_client
from .config import settings

router = APIRouter()


@router.post("/transcribe")
async def transcribe(
    file: UploadFile = File(...),
    language: str = Form("en"),
    prompt: str = Form(""),
) -> dict[str, str]:
    audio = await file.read()
    files = {
        "file": (
            file.filename or "speech.wav",
            audio,
            file.content_type or "audio/wav",
        )
    }
    data = {"language": language, "prompt": prompt}

    try:
        response = await http_client.get_client().post(
            f"{settings.whisper_server_url.rstrip('/')}/inference",
            files=files,
            data=data,
            timeout=180.0,
        )
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"Whisper request failed: {exc}") from exc

    try:
        payload = response.json()
    except ValueError:
        return {"text": response.text.strip()}

    text = (
        payload.get("text")
        or payload.get("transcription")
        or payload.get("result")
        or payload.get("output")
        or ""
    )
    return {"text": str(text).strip()}
