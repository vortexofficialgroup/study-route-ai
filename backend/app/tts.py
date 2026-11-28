import hashlib
import os
from pathlib import Path

import httpx
from dotenv import load_dotenv

from app.storage import writable_dir

load_dotenv()


def speak(text: str) -> Path:
    """Return a WAV file for this text. Reuses a cached file if it exists."""
    voice = os.getenv("SMALLEST_VOICE", "magnus")
    name = hashlib.sha256(f"{voice}|{text}".encode()).hexdigest()[:24] + ".wav"
    path = writable_dir("audio_cache") / name
    if path.exists():
        return path

    key = os.getenv("SMALLEST_API_KEY", "").strip()
    if not key:
        raise RuntimeError("SMALLEST_API_KEY is not set")

    r = httpx.post(
        "https://api.smallest.ai/waves/v1/tts",
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "Accept": "audio/wav",
        },
        json={
            "text": text,
            "voice_id": voice,
            "sample_rate": 24000,
            "output_format": "wav",
        },
        timeout=60,
    )
    r.raise_for_status()
    path.write_bytes(r.content)
    return path