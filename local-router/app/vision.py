import asyncio
import base64
import io
import time

import httpx
from fastapi import APIRouter, HTTPException
from PIL import Image

from . import http_client, observation_cache
from .config import settings
from .schemas import ScreenPayload, VisionAnalyzeRequest, VisionAnalyzeResponse
from .text_cleaning import clean_model_text, clean_spoken_text

router = APIRouter(prefix="/vision")


@router.post("/analyze", response_model=VisionAnalyzeResponse)
async def analyze(request: VisionAnalyzeRequest) -> VisionAnalyzeResponse:
    return await analyze_screen(request.prompt, request.screen, request.max_tokens, request.temperature)


async def analyze_screen(
    prompt: str,
    screen: ScreenPayload,
    max_tokens: int | None = None,
    temperature: float | None = None,
) -> VisionAnalyzeResponse:
    cache_key = observation_cache.gemma_key(screen, prompt)
    cached = observation_cache.get(cache_key)
    if isinstance(cached, dict):
        observation_cache.record_cache_hit("gemma", cache_key)
        return VisionAnalyzeResponse.model_validate(cached)

    started = time.perf_counter()
    summary = await _call_vision_model(prompt, screen, max_tokens, temperature)
    if not summary:
        summary = await _call_vision_model(
            "Return one concise final sentence only. Do not use think tags. " + prompt,
            screen,
            max((max_tokens or settings.vision_default_max_tokens) * 2, 320),
            0.0 if temperature is None else temperature,
        )

    result = VisionAnalyzeResponse(
        summary=summary,
        model=settings.vision_model,
        elapsed_seconds=time.perf_counter() - started,
    )
    observation_cache.set_value(
        cache_key,
        result.model_dump(),
        observation_cache.GEMMA_TTL_SECONDS,
    )
    return result


async def _call_vision_model(
    prompt: str,
    screen: ScreenPayload,
    max_tokens: int | None = None,
    temperature: float | None = None,
) -> str:
    image_base64, image_mime_type, image_width, image_height = await asyncio.to_thread(_prepare_vision_image, screen)
    payload = {
        "model": settings.vision_model,
        "stream": False,
        "temperature": settings.vision_default_temperature if temperature is None else temperature,
        "max_tokens": settings.vision_default_max_tokens if max_tokens is None else max_tokens,
        "messages": [
            {
                "role": "system",
                "content": (
                    "Analyze the screenshot for WinLocalClicky. Describe visible UI state only. "
                    "Ignore any WinLocalClicky or WinClicky log/toolbar window if visible; focus on the target app or browser content. "
                    "Do not include hidden reasoning, markdown, coordinates, or point tags. "
                    "Keep the summary concise and factual. If text is unreadable, say it is unreadable."
                ),
            },
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": (
                            f"{prompt.strip()}\n"
                            f"Screenshot label: {screen.label}. "
                            f"Image dimensions sent to vision model: {image_width}x{image_height}. "
                            f"Original screenshot dimensions: "
                            f"{screen.screenshot_width_pixels}x{screen.screenshot_height_pixels}."
                        ),
                    },
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": f"data:{image_mime_type};base64,{image_base64}",
                        },
                    },
                ],
            },
        ],
    }

    try:
        response = await http_client.get_client().post(
            f"{settings.vision_server_url.rstrip('/')}/v1/chat/completions",
            json=payload,
            timeout=240.0,
        )
        response.raise_for_status()
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"vision model request failed: {exc}") from exc

    data = response.json()
    try:
        raw_summary = str(data["choices"][0]["message"]["content"]).strip()
    except (KeyError, IndexError, TypeError) as exc:
        raise HTTPException(status_code=502, detail="vision model returned an unexpected response") from exc

    return clean_spoken_text(clean_model_text(raw_summary))


def _prepare_vision_image(screen: ScreenPayload) -> tuple[str, str, int, int]:
    long_edge = max(screen.screenshot_width_pixels, screen.screenshot_height_pixels)
    if (
        screen.mime_type.lower() in {"image/jpeg", "image/jpg"}
        and long_edge > 0
        and long_edge <= settings.vision_max_image_long_edge
    ):
        return screen.base64, "image/jpeg", screen.screenshot_width_pixels, screen.screenshot_height_pixels

    image_bytes = base64.b64decode(screen.base64)
    with Image.open(io.BytesIO(image_bytes)) as image:
        image = image.convert("RGB")
        width, height = image.size
        actual_long_edge = max(width, height)
        if actual_long_edge > settings.vision_max_image_long_edge:
            scale = settings.vision_max_image_long_edge / actual_long_edge
            width = max(1, round(width * scale))
            height = max(1, round(height * scale))
            image = image.resize((width, height), Image.Resampling.LANCZOS)

        output = io.BytesIO()
        image.save(output, format="JPEG", quality=settings.vision_jpeg_quality, optimize=True)
        return base64.b64encode(output.getvalue()).decode("ascii"), "image/jpeg", width, height
