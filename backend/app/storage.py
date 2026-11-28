import os
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def writable_dir(name: str) -> Path:
    """A folder we can write to.

    Next to the code when that works (local dev), otherwise in the temp folder,
    because serverless hosts such as Vercel mount the code read-only. Creating
    a folder at import time on a read-only disk crashed the whole API before.
    """
    base = os.getenv("CACHE_ROOT")
    candidates = [Path(base)] if base else [ROOT, Path(tempfile.gettempdir()) / "study-route"]
    for c in candidates:
        d = c / name
        try:
            d.mkdir(parents=True, exist_ok=True)
            probe = d / ".write-test"
            probe.write_text("ok")
            probe.unlink()
            return d
        except OSError:
            continue
    raise OSError(f"No writable folder for {name}")
