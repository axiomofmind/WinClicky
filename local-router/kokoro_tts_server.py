import argparse
import os
import threading
import io
import json
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import soundfile as sf


class KokoroRuntime:
    def __init__(self, kokoro_root: Path) -> None:
        sys.path.insert(0, str(kokoro_root))
        from run_kokoro import MODEL_PATH, NvidiaKokoro, prepare_voices, rt

        available = rt.get_available_providers()
        providers = (
            ["CUDAExecutionProvider", "CPUExecutionProvider"]
            if "CUDAExecutionProvider" in available
            else ["CPUExecutionProvider"]
        )
        session = rt.InferenceSession(str(MODEL_PATH), providers=providers)
        self.kokoro = NvidiaKokoro.from_session(session, str(prepare_voices()))
        self.providers = session.get_providers()
        self._lock = threading.Lock()

    def synthesize_wav(
        self,
        text: str,
        voice: str = "af_sarah",
        speed: float = 1.0,
        lang: str = "en-us",
    ) -> bytes:
        with self._lock:
            samples, sample_rate = self.kokoro.create(
                text,
                voice=voice,
                speed=speed,
                lang=lang,
            )
        buffer = io.BytesIO()
        sf.write(buffer, samples, sample_rate, format="WAV")
        return buffer.getvalue()


def make_handler(runtime: KokoroRuntime):
    class KokoroHandler(BaseHTTPRequestHandler):
        server_version = "WinClickyKokoro/1.0"

        def do_GET(self) -> None:
            if self.path != "/health":
                self.send_error(HTTPStatus.NOT_FOUND)
                return

            self._send_json(
                {
                    "tts": "ok",
                    "provider": "kokoro",
                    "onnx_providers": runtime.providers,
                }
            )

        def do_POST(self) -> None:
            if self.path != "/tts":
                self.send_error(HTTPStatus.NOT_FOUND)
                return

            try:
                length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                text = str(payload.get("text", "")).strip()
                if not text:
                    self.send_error(HTTPStatus.BAD_REQUEST, "Missing text")
                    return

                wav = runtime.synthesize_wav(
                    text=text,
                    voice=str(payload.get("voice", "af_sarah")),
                    speed=float(payload.get("speed", 1.0)),
                    lang=str(payload.get("lang", "en-us")),
                )
            except Exception as exc:
                self.send_error(HTTPStatus.INTERNAL_SERVER_ERROR, str(exc))
                return

            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "audio/wav")
            self.send_header("Content-Length", str(len(wav)))
            self.end_headers()
            self.wfile.write(wav)

        def log_message(self, format: str, *args: object) -> None:
            print(f"{self.address_string()} - {format % args}", flush=True)

        def _send_json(self, payload: dict) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return KokoroHandler


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8788)
    parser.add_argument("--kokoro-root", default=os.environ.get("WINCLICKY_KOKORO_ROOT", ""))
    args = parser.parse_args()
    if not args.kokoro_root:
        raise SystemExit("Pass --kokoro-root or set WINCLICKY_KOKORO_ROOT to your Kokoro checkout.")

    kokoro_root = Path(args.kokoro_root)
    runtime = KokoroRuntime(kokoro_root)
    threading.Thread(
        target=lambda: _warmup_kokoro(runtime),
        daemon=True,
    ).start()
    server = ThreadingHTTPServer((args.host, args.port), make_handler(runtime))
    print(
        f"Kokoro TTS server listening on http://{args.host}:{args.port} "
        f"with providers {runtime.providers}",
        flush=True,
    )
    server.serve_forever()


def _warmup_kokoro(runtime: KokoroRuntime) -> None:
    try:
        runtime.synthesize_wav("Ready.", voice="af_sarah", speed=1.0, lang="en-us")
        print("Kokoro warmup complete.", flush=True)
    except Exception as exc:
        print(f"Kokoro warmup skipped: {exc}", flush=True)


if __name__ == "__main__":
    main()
