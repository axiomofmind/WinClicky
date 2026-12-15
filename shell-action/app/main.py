import json
import os
import re
import subprocess
import tempfile
from collections.abc import Iterator
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

app = FastAPI(title="WinClicky Shell Action Service")

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_allowed_roots() -> list[Path]:
    raw = os.environ.get("WINCLICKY_ALLOWED_ROOTS", "").strip()
    if raw:
        return [Path(item.strip()) for item in raw.split(";") if item.strip()]
    return [
        REPO_ROOT,
        Path.home(),
        Path(tempfile.gettempdir()),
    ]


ALLOWED_ROOTS = _load_allowed_roots()

DESTRUCTIVE_PATTERNS = [
    r"\brm\b",
    r"\bdel\b",
    r"\berase\b",
    r"\brmdir\b",
    r"\bremove-item\b",
    r"\bmove-item\b",
    r"\bmv\b",
    r"\bgit\s+reset\b",
    r"\bgit\s+clean\b",
    r"\bstop-process\b",
    r"\bkill\b",
    r"\bformat\b",
]

WRITE_OR_INSTALL_PATTERNS = [
    r">\s*",
    r">>\s*",
    r"\bset-content\b",
    r"\badd-content\b",
    r"\bnew-item\b",
    r"\bcopy-item\b",
    r"\bnpm\s+install\b",
    r"\bpip\s+install\b",
    r"\bdotnet\s+add\b",
    r"\bwinget\b",
    r"\bchoco\b",
]


class ShellRequest(BaseModel):
    command: str
    cwd: str = str(REPO_ROOT)
    timeout_ms: int = Field(default=60000, alias="timeoutMs")
    requires_confirmation: bool = Field(default=True, alias="requiresConfirmation")
    risk_level: str = Field(default="medium", alias="riskLevel")


class ShellPreviewResponse(BaseModel):
    allowed: bool
    command: str
    cwd: str
    requiresConfirmation: bool = True
    riskLevel: str = "medium"
    reason: str = ""


class ShellRunResponse(BaseModel):
    status: str
    exitCode: int | None = None
    stdout: str = ""
    stderr: str = ""
    message: str = ""


@app.get("/health")
def health() -> dict[str, str]:
    return {"shell_action": "ok"}


@app.post("/shell/preview", response_model=ShellPreviewResponse)
def preview_shell(request: ShellRequest) -> ShellPreviewResponse:
    return _preview(request)


@app.post("/shell/run", response_model=ShellRunResponse)
def run_shell(request: ShellRequest) -> ShellRunResponse:
    preview = _preview(request)
    if not preview.allowed:
        raise HTTPException(status_code=400, detail=preview.reason)
    if preview.requiresConfirmation:
        raise HTTPException(status_code=403, detail="shell command requires confirmation")

    completed = subprocess.run(
        request.command,
        cwd=preview.cwd,
        shell=True,
        text=True,
        capture_output=True,
        timeout=max(1, request.timeout_ms / 1000),
    )
    return ShellRunResponse(
        status="ok" if completed.returncode == 0 else "error",
        exitCode=completed.returncode,
        stdout=completed.stdout[-12000:],
        stderr=completed.stderr[-12000:],
    )


@app.post("/shell/stream")
def stream_shell(request: ShellRequest) -> StreamingResponse:
    preview = _preview(request)
    if not preview.allowed:
        raise HTTPException(status_code=400, detail=preview.reason)
    if preview.requiresConfirmation:
        raise HTTPException(status_code=403, detail="shell command requires confirmation")

    def generate() -> Iterator[str]:
        yield _sse("shell_started", {"command": request.command, "cwd": preview.cwd})
        process = subprocess.Popen(
            request.command,
            cwd=preview.cwd,
            shell=True,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

        try:
            stdout, stderr = process.communicate(timeout=max(1, request.timeout_ms / 1000))
        except subprocess.TimeoutExpired:
            process.kill()
            stdout, stderr = process.communicate()
            yield _sse("shell_failed", {"message": "command timed out", "stdout": stdout[-4000:], "stderr": stderr[-4000:]})
            return

        if stdout:
            yield _sse("stdout", {"text": stdout[-12000:]})
        if stderr:
            yield _sse("stderr", {"text": stderr[-12000:]})
        yield _sse(
            "shell_finished",
            {
                "status": "ok" if process.returncode == 0 else "error",
                "exitCode": process.returncode,
            },
        )

    return StreamingResponse(generate(), media_type="text/event-stream")


def _preview(request: ShellRequest) -> ShellPreviewResponse:
    command = request.command.strip()
    if not command:
        return _blocked(request, "missing command")

    cwd = _resolve_cwd(request.cwd)
    lowered = command.lower()

    if any(re.search(pattern, lowered, re.IGNORECASE) for pattern in DESTRUCTIVE_PATTERNS):
        return _blocked(request, "destructive command is blocked by default", cwd)

    requires_confirmation = request.requires_confirmation
    risk_level = request.risk_level
    if any(re.search(pattern, lowered, re.IGNORECASE) for pattern in WRITE_OR_INSTALL_PATTERNS):
        requires_confirmation = True
        risk_level = "high"

    return ShellPreviewResponse(
        allowed=True,
        command=command,
        cwd=str(cwd),
        requiresConfirmation=requires_confirmation,
        riskLevel=risk_level,
    )


def _resolve_cwd(cwd: str) -> Path:
    resolved = Path(cwd).resolve()
    for root in ALLOWED_ROOTS:
        root_resolved = root.resolve()
        if resolved == root_resolved or root_resolved in resolved.parents:
            return resolved
    raise HTTPException(status_code=400, detail=f"cwd is outside allowed roots: {resolved}")


def _blocked(request: ShellRequest, reason: str, cwd: Path | None = None) -> ShellPreviewResponse:
    return ShellPreviewResponse(
        allowed=False,
        command=request.command,
        cwd=str(cwd or request.cwd),
        requiresConfirmation=True,
        riskLevel="blocked",
        reason=reason,
    )


def _sse(event_type: str, data: dict[str, object]) -> str:
    return f"event: {event_type}\ndata: {json.dumps(data, separators=(',', ':'))}\n\n"
