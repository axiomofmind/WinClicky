# WinClicky

Local-first Windows voice and desktop assistant built with a dark WPF floating toolbar, FastAPI local router, Windows UI Automation (UIA) desktop-action service, and local LiquidAI / Whisper / Locate3b models.

## Architecture

- **`src/WinLocalClicky.App`**: WPF desktop client & 1-click launcher with a floating dark glass toolbar, Debug Dashboard (with live prompt bar, screenshot preview, and timeline log), push-to-talk (`F8`) / always-on (`F9`) microphone capture, TTS barge-in interruption, and click-target overlay.
- **`local-router/`**: FastAPI coordinator (`:8787`) handling STT, deterministic fast-path routing, single-pass `d1` classification, UIA-first planning, structured LLM multi-step fallback, optional Locate3b visual grounding, vision Q&A, and TTS.
- **`desktop-action/`**: Windows UIA & input execution service (`:8790`).
- **`shell-action/`**: Guarded local shell execution service (`:8791`).
- **`scripts/windows/`**: Setup, startup, stop, and automated test suite scripts.

## Optimized Low-Latency Flow

1. **Deterministic fast path (`<1 ms`, 0 GPU):** Common commands (`stop`, `cancel`, `press <key>`, `hotkey`, `scroll`, `wait`, `open <app>`, `go to <url>`, `search ...`, focused `type <text>`) execute without any model calls or screenshots.
2. **Single-pass decision model (`LiquidAI/d1-2B-GGUF` on `:8092`, ~50 ms):** Uses `llama-server`'s `/v1/systemone` endpoint with prompt caching (`--cache-ram 1024`) to classify intent and `needsScreen` in one forward pass with zero generated tokens.
3. **UIA-first + optional Locate3b visual grounding:** Resolves standard Windows controls via UI Automation first, falling back to Locate3b for custom-rendered / visual-only UIs (e.g., canvas apps, video editors).
4. **Unified Main + Vision model (`LiquidAI/LFM3-Omni-2B-GGUF` on `:8080`):** Handles screen Q&A (`"what's on my screen?"`), chat, and structured multi-step fallback in a single lightweight model.

---

## Models & VRAM Tiers

| Role | Model | Download / Link | Approx. VRAM | Required? |
|---|---|---|---|---|
| **Decision Router** | `LiquidAI/d1-2B-GGUF` (`Q4_K_M`) | [Hugging Face](https://huggingface.co/LiquidAI/d1-2B-GGUF) *(auto-pulled by `llama-server -hf`)* | ~2.0–2.5 GB | Yes |
| **Main + Vision LLM** | `LiquidAI/LFM3-Omni-2B-GGUF` (`Q4_K_M`) | [Hugging Face](https://huggingface.co/LiquidAI/LFM3-Omni-2B-GGUF) *(auto-pulled by `llama-server -hf`)* | ~2.5–3.0 GB | Yes |
| **Speech-to-Text (STT)** | `whisper.cpp` `ggml-small.en.bin` (or `ggml-base.en.bin`) | [Hugging Face](https://huggingface.co/ggerganov/whisper.cpp/tree/main) | ~0.8–1.1 GB | Yes |
| **Text-to-Speech (TTS)** | Kokoro ONNX (`nvidia/kokoro-82M-onnx-opt`) or Piper CPU | [Kokoro HF](https://huggingface.co/nvidia/kokoro-82M-onnx-opt) / [Piper](https://github.com/rhasspy/piper) | ~1.0 GB (Kokoro) / 0 GB (Piper) | Optional |
| **Visual Click Grounding** | `nvidia/LocateAnything-3B` (Locate3b) | [Hugging Face](https://huggingface.co/nvidia/LocateAnything-3B) | ~8.0 GB | Optional |

- **Lightweight Mode (no Locate3b, 8–12 GB GPU):** **~7–8 GB VRAM** — supports all voice/text commands, app & browser recipes, UIA clicking/typing, and screen Q&A.
- **Full Mode (with Locate3b, 24 GB GPU recommended):** **~15.5 GB idle VRAM** (with headroom for native 1080p Locate3b `"slow"` reasoning passes) — adds pixel-accurate visual clicking in custom-rendered apps (CapCut, Paint, Blender, etc.).
- **16 GB GPU Note (with Locate3b):** Running Full Mode on a **16 GB GPU** is possible by lowering `WINCLICKY_MAIN_CTX=8192`, `WINCLICKY_LOCATE_MAX_EDGE=1280`, and using Piper CPU TTS (`-SkipKokoro`), though downscaling screenshots to `1280px` can make Locate3b less reliable/accurate on small UI text, tabs, and bookmarks.
- **Multi-Step Planning Note (32 GB+ GPUs):** The default `LFM3-Omni-2B` (~2.2B) is tuned for low VRAM, fast screen Q&A, and single/built-in recipes, but small 2B models can drop step 2 or 3 on complex, unseen multi-command sentences (e.g., *"copy this, open notepad, and paste it"*). For reliable 3+ step unseen plans, set `WINCLICKY_MAIN_MODEL` in `local-router\.env` to a larger vision-capable MoE model (such as `unsloth/Qwen4-35B-A3B-GGUF`)—you still keep `<100 ms` fast-path + `d1` routing while gaining much stronger fallback planning.
- **Context & Resolution Tuning:** Defaults are `-c 16384` (`WINCLICKY_MAIN_CTX`) for the Main + Vision LLM, `-c 4096` (`WINCLICKY_D1_CTX`) for `d1`, and `WINCLICKY_LOCATE_MAX_EDGE=1920` (native 1080p) + `"slow"` reasoning mode for Locate3b. You can bump `WINCLICKY_MAIN_CTX=32768` on 32 GB+ GPUs, or lower `WINCLICKY_LOCATE_MAX_EDGE=1280` if you need tighter VRAM headroom.

---

## Quick Start (Windows)

### 1. Install Prerequisites
- [.NET 10 SDK](https://dotnet.microsoft.com/download) (`dotnet` on `PATH`)
- [Python 3.11+](https://www.python.org/downloads/) (`python` on `PATH`)
- [`llama-server`](https://github.com/ggml-org/llama.cpp/releases) (recent `llama.cpp` build supporting `/v1/systemone` for `d1`; on `PATH` or set `WINCLICKY_LLAMA_SERVER` in `.env`)
- [`whisper-server.exe`](https://github.com/ggml-org/whisper.cpp/releases) + `ggml-small.en.bin` (place in `tools/whisper.cpp/` and `models/whisper/`, or set `WINCLICKY_WHISPER_DIR` and `WINCLICKY_WHISPER_MODEL` in `.env`)
- *(Optional)* Kokoro TTS checkout (`WINCLICKY_KOKORO_ROOT`) and Locate3b checkout (`WINCLICKY_LOCATE_ROOT`)

### 2. One-Time Setup
```powershell
.\scripts\windows\setup.ps1
```
This creates `local-router\.venv` and `desktop-action\.venv`, installs Python dependencies, and copies `local-router\.env.example` → `local-router\.env`.

Edit `local-router\.env` with any custom paths (`HF_HOME`, `WINCLICKY_LLAMA_SERVER`, `WINCLICKY_WHISPER_DIR`, `WINCLICKY_KOKORO_ROOT`, `WINCLICKY_LOCATE_ROOT`).

### 3. Launch (1-Click Auto-Start)
```powershell
.\scripts\windows\start-wpf-app.ps1
```
`WinLocalClicky.App.exe` automatically checks if the local router is running and launches `scripts/windows/start-all.ps1` (which auto-loads `local-router\.env`) in the background if needed. You can also publish `src/WinLocalClicky.App` and pin `WinLocalClicky.App.exe` directly to your Taskbar.

To stop all services and the app:
```powershell
.\scripts\windows\stop-all.ps1 -IncludeApp
```

---

## User Guide

### Floating Control Bar

WinClicky runs as a compact, always-on-top vertical dock. Drag the handle at the top to move it anywhere on screen.

- **Status Dot:** **Slate** = ready · **Red** = recording (`F8`) · **Green** = always-on listening · **Cyan** = thinking / running an action · **Amber** = muted, stopped, or error.

| Control | Hotkey | What it does |
|---|---|---|
| **Push-to-Talk** | Hold **`F8`** | Hold to speak a command, release to execute. |
| **`PTT` / `AO`** | **`F9`** | Toggle between Push-to-Talk and **Always-On** hands-free listening (highlights blue when active). |
| **`M` / `Unm`** | — | Hard-mute or unmute the microphone (highlights red when muted). |
| **`Ask`** | — | Re-run the last spoken or typed prompt. |
| **`Stop`** | — | Cancel the current run and stop TTS playback. |
| **`Ask` (checkbox)** | — | Require manual confirmation before executing desktop actions. When checked, a blue **`Run`** button appears to approve pending actions. |
| **`Log`** | — | Open the **Debug Dashboard** to type commands directly (press `Enter` to send), view the last captured screenshot, inspect the live timeline, or click **Health** / **Restart** / **Kill Services**. |
| **`✕`** | — | Close WinClicky and cleanly stop all background services. |
| **`!`** | — | Emergency stop: immediately kill all background services while keeping the UI open. |

**Interrupting (Barge-In):** While WinClicky is speaking, hold **`F8`**, type a new prompt in **`Log`**, or say *"stop"*, *"cancel"*, or *"hey clicky, \<new command\>"* in Always-On mode to immediately cut off TTS and switch tasks.

### What Commands Work

- **Apps, URLs & Web Search**
  - *"Open Firefox"*, *"Open Notepad"*, *"Close Calculator"*
  - *"Go to github.com"*, *"Open Firefox to google.com"*, or just *"youtube.com"*
  - *"Search funny cat images"*, *"Go to youtube.com and search lofi beats"*
- **Context-Aware Browser & Window Shortcuts**
  - Tabs & browsing: *"Open new tab"*, *"Close tab"*, *"Reopen tab"*, *"Next tab"*, *"Previous tab"*, *"Refresh"*, *"Go back"*, *"Go forward"*, *"Open new private window"* *(adapts automatically to Firefox vs. Chrome/Edge)*
  - Windows & editing: *"New window"*, *"Close window"*, *"Switch window"*, *"Maximize"*, *"Minimize"*, *"Copy"*, *"Paste"*, *"Cut"*, *"Undo"*, *"Redo"*, *"Select all"*, *"Save"*, *"Find"*
- **Instant Keyboard & Navigation (`<1 ms`)**
  - *"Press Enter"*, *"Press Escape"*, *"Hotkey ctrl+l"*, *"Scroll down"*, *"Scroll up"*, *"Type hello world"*, *"Wait 2 seconds"*
- **Clicking On-Screen Elements (UIA + Locate3b)**
  - *"Click notifications"*, *"Click the Post button"*, *"Click the Export button"*
  - Uses Windows UI Automation first and automatically hands off to Locate3b for custom-rendered UIs or ambiguous duplicate buttons. Adding a spatial hint (e.g., *"click the Post button below the text box"*) improves accuracy on dense pages.
- **Screen Q&A & General Chat**
  - *"What's on my screen right now?"*, *"What error is showing in this window?"*, or general voice/text questions.
- **Multi-Step & Natural Commands**
  - *"Open Notepad and type hello world"*, *"Copy this and paste it into Notepad"* *(handled by the structured JSON planner; for complex 3+ step unseen requests, see the Multi-Step Planning Note above)*.

---

## Testing & Repository Hygiene

```powershell
# Automated unit + live read-only latency test suite
.\scripts\windows\test-suite.ps1

# Verify no personal paths, .env files, logs, or model weights are present
.\scripts\Test-RepositoryHygiene.ps1
```
