from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    whisper_server_url: str = "http://127.0.0.1:2022"
    whisper_model: str = str(REPO_ROOT / "models" / "whisper" / "ggml-small.en.bin")
    tts_provider: str = "kokoro"
    kokoro_tts_url: str = "http://127.0.0.1:8788/tts"
    kokoro_voice: str = "af_sarah"
    kokoro_speed: float = 1.0
    locate_server_url: str = "http://127.0.0.1:8789"
    locate_default_mode: str = "gui_point"
    locate_default_generation_mode: str = "slow"
    locate_default_max_tokens: int = 2048
    locate_default_temperature: float = 0.1
    piper_exe: str = str(REPO_ROOT / "tools" / "piper" / "piper.exe")
    piper_model: str = str(REPO_ROOT / "models" / "piper" / "en_US-hfc_female-medium.onnx")
    piper_config: str = str(REPO_ROOT / "models" / "piper" / "en_US-hfc_female-medium.onnx.json")
    router_tmp: str = str(REPO_ROOT / "local-router" / "tmp")
    llama_server_exe: str = "llama-server"
    llama_server_url: str = "http://127.0.0.1:8080"
    llama_model: str = "local-main"
    llama_model_path: str = ""
    llama_mmproj_path: str = ""
    llama_default_max_tokens: int = 700
    llama_default_temperature: float = 0.2
    decision_model_enabled: bool = True
    decision_model_url: str = "http://127.0.0.1:8092"
    decision_model_timeout_seconds: float = 10.0
    small_llm_enabled: bool = True
    small_llm_server_url: str = "http://127.0.0.1:8082"
    small_llm_model: str = "local-router-small"
    small_llm_model_path: str = ""
    small_llm_default_max_tokens: int = 160
    small_llm_default_temperature: float = 0.0
    vision_enabled: bool = True
    vision_server_url: str = "http://127.0.0.1:8080"
    vision_model: str = "local-main"
    vision_default_max_tokens: int = 256
    vision_default_temperature: float = 0.1
    vision_max_image_long_edge: int = 1024
    vision_jpeg_quality: int = 80
    desktop_action_url: str = "http://127.0.0.1:8790"
    shell_action_url: str = "http://127.0.0.1:8791"
    enable_desktop_actions: bool = True
    action_require_confirmation: bool = False
    action_max_steps: int = 10

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")


settings = Settings()
