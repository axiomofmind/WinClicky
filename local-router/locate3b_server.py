import argparse
import base64
import io
import json
import os
import sys
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PIL import Image


MAX_LOCATE_LONG_EDGE = int(os.environ.get("WINCLICKY_LOCATE_MAX_EDGE", "1920"))


class LocateRuntime:
    def __init__(self, locate_root: Path) -> None:
        sys.path.insert(0, str(locate_root))
        import torch
        from locateanything_worker import LocateAnythingWorker

        self._torch = torch
        self._lock = threading.Lock()
        self.worker_cls = LocateAnythingWorker
        self.worker = LocateAnythingWorker()
        self.device = str(next(self.worker.model.parameters()).device)
        self.dtype = str(next(self.worker.model.parameters()).dtype)

    def warmup(self) -> None:
        try:
            tiny = Image.new("RGB", (256, 144), color=(16, 24, 32))
            buf = io.BytesIO()
            tiny.save(buf, format="JPEG", quality=70)
            self.locate(
                image_base64=base64.b64encode(buf.getvalue()).decode("ascii"),
                target="center",
                mode="gui_point",
                generation_mode="hybrid",
                max_new_tokens=32,
                temperature=0.0,
            )
            print("Locate3b warmup complete.", flush=True)
        except Exception as exc:
            print(f"Locate3b warmup skipped: {exc}", flush=True)

    def locate(
        self,
        image_base64: str,
        target: str,
        mode: str,
        generation_mode: str,
        max_new_tokens: int,
        temperature: float,
    ) -> dict:
        image_bytes = base64.b64decode(image_base64)
        image = Image.open(io.BytesIO(image_bytes)).convert("RGB")
        orig_width, orig_height = image.size

        long_edge = max(orig_width, orig_height)
        if MAX_LOCATE_LONG_EDGE > 0 and long_edge > MAX_LOCATE_LONG_EDGE:
            scale = MAX_LOCATE_LONG_EDGE / long_edge
            resized_w = max(1, round(orig_width * scale))
            resized_h = max(1, round(orig_height * scale))
            infer_image = image.resize((resized_w, resized_h), Image.Resampling.LANCZOS)
        else:
            infer_image = image

        started = time.perf_counter()
        kwargs = {
            "generation_mode": generation_mode,
            "max_new_tokens": max_new_tokens,
            "temperature": temperature,
            "verbose": False,
        }

        with self._lock:
            try:
                with self._torch.inference_mode():
                    if mode in {"gui_point", "point"}:
                        result = self.worker.point(infer_image, target, **kwargs)
                    elif mode in {"gui_box", "box"}:
                        result = self.worker.ground_gui(infer_image, target, output_type="box", **kwargs)
                    elif mode == "text":
                        result = self.worker.ground_text(infer_image, target, **kwargs)
                    elif mode == "detect_text":
                        result = self.worker.detect_text(infer_image, **kwargs)
                    else:
                        result = self.worker.ground_single(infer_image, target, **kwargs)
            finally:
                if self._torch.cuda.is_available():
                    self._torch.cuda.empty_cache()

        elapsed = time.perf_counter() - started
        answer = str(result.get("answer", ""))
        boxes = self.worker_cls.parse_boxes(answer, orig_width, orig_height)
        points = self.worker_cls.parse_points(answer, orig_width, orig_height)

        return {
            "target": target,
            "mode": mode,
            "points": points,
            "boxes": boxes,
            "raw_answer": answer,
            "elapsed_seconds": round(elapsed, 3),
            "device": self.device,
            "dtype": self.dtype,
        }


def make_handler(runtime: LocateRuntime):
    class LocateHandler(BaseHTTPRequestHandler):
        server_version = "WinClickyLocate3b/1.0"

        def do_GET(self) -> None:
            if self.path != "/health":
                self.send_error(HTTPStatus.NOT_FOUND)
                return

            self._send_json(
                {
                    "locate": "ok",
                    "provider": "LocateAnything-3B",
                    "device": runtime.device,
                    "dtype": runtime.dtype,
                }
            )

        def do_POST(self) -> None:
            if self.path != "/locate":
                self.send_error(HTTPStatus.NOT_FOUND)
                return

            try:
                length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                target = str(payload.get("target", "")).strip()
                image_base64 = str(payload.get("image_base64", "")).strip()
                if not target:
                    self.send_error(HTTPStatus.BAD_REQUEST, "Missing target")
                    return
                if not image_base64:
                    self.send_error(HTTPStatus.BAD_REQUEST, "Missing image_base64")
                    return

                result = runtime.locate(
                    image_base64=image_base64,
                    target=target,
                    mode=str(payload.get("mode", "gui_point")),
                    generation_mode=str(payload.get("generation_mode", "hybrid")),
                    max_new_tokens=int(payload.get("max_new_tokens", 256)),
                    temperature=float(payload.get("temperature", 0.1)),
                )
            except Exception as exc:
                self.send_error(HTTPStatus.INTERNAL_SERVER_ERROR, str(exc))
                return

            self._send_json(result)

        def log_message(self, format: str, *args: object) -> None:
            print(f"{self.address_string()} - {format % args}", flush=True)

        def _send_json(self, payload: dict) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return LocateHandler


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8789)
    parser.add_argument("--locate-root", default=os.environ.get("WINCLICKY_LOCATE_ROOT", ""))
    args = parser.parse_args()
    if not args.locate_root:
        raise SystemExit("Pass --locate-root or set WINCLICKY_LOCATE_ROOT to your Locate3b checkout.")

    runtime = LocateRuntime(Path(args.locate_root))
    threading.Thread(target=runtime.warmup, daemon=True).start()
    server = ThreadingHTTPServer((args.host, args.port), make_handler(runtime))
    print(
        f"Locate3b server listening on http://{args.host}:{args.port} "
        f"with device={runtime.device} dtype={runtime.dtype}",
        flush=True,
    )
    server.serve_forever()


if __name__ == "__main__":
    main()
