from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent.parent


@dataclass
class Settings:
    gemini_api_key: str = field(default_factory=lambda: os.getenv("GEMINI_API_KEY", "").strip())
    gemini_model: str = field(default_factory=lambda: os.getenv("GEMINI_MODEL", "gemini-3.5-flash-lite").strip())
    fallback_models: list[str] = field(
        default_factory=lambda: [
            m.strip()
            for m in os.getenv(
                "GEMINI_FALLBACK_MODELS",
                "gemini-3.5-flash-lite,gemini-3.1-flash-lite,gemini-3.5-flash,gemini-3.6-flash",
            ).split(",")
            if m.strip()
        ]
    )

    access_token: str = field(default_factory=lambda: os.getenv("ACCESS_TOKEN", "").strip())
    ocr_engine: str = field(default_factory=lambda: os.getenv("OCR_ENGINE", "rapidocr").strip().lower())
    default_mode: str = field(default_factory=lambda: os.getenv("DEFAULT_MODE", "manga").strip().lower())
    default_lang: str = field(default_factory=lambda: os.getenv("DEFAULT_LANG", "ja").strip().lower())
    output_format: str = field(default_factory=lambda: os.getenv("OUTPUT_FORMAT", "split").strip().lower())
    context_window: int = field(default_factory=lambda: int(os.getenv("CONTEXT_WINDOW", "5")))
    cache_size: int = field(default_factory=lambda: int(os.getenv("CACHE_SIZE", "30")))
    glossary_path: Path = field(default_factory=lambda: Path(os.getenv("GLOSSARY_PATH", str(BASE_DIR / "glossary.json"))))


def load_glossary(path: Path) -> tuple[dict[str, str], list[str]]:
    if not path.exists():
        return {}, []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        terms = {str(k): str(v) for k, v in data.get("terms", {}).items()}
        notes = [str(n) for n in data.get("style_notes", [])]
        return terms, notes
    except Exception:
        return {}, []


settings = Settings()
