from __future__ import annotations

import hashlib
import os
from pathlib import Path


def compute_cache_id(api_key: str) -> str:
    """First 8 hex characters of SHA-256 over the full API key."""
    digest = hashlib.sha256(api_key.encode("utf-8")).hexdigest()
    return digest[:8]


def resolve_cache_directory(configured: str | None = None) -> Path:
    if configured and configured.strip():
        return Path(configured.strip())

    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        return Path(local_app_data) / "soasap" / "cache"

    home = Path.home()
    if str(home) and str(home) != "~":
        return home / ".local" / "share" / "soasap" / "cache"

    return Path.cwd() / "soasap" / "cache"


def build_cache_file_path(api_key: str, cache_directory: str | None = None) -> Path:
    cache_id = compute_cache_id(api_key)
    directory = resolve_cache_directory(cache_directory)
    return directory / f"soasap_cache_{cache_id}.json"


class FileCacheService:
    """Persists the latest flat JSON flags payload to a single file per API key."""

    def __init__(self, api_key: str, cache_directory: str | None = None) -> None:
        self.cache_file_path = build_cache_file_path(api_key, cache_directory)

    def try_load(self) -> str | None:
        """Read the cache file if it exists. Never raises."""
        try:
            if not self.cache_file_path.exists():
                return None
            json_text = self.cache_file_path.read_text(encoding="utf-8")
            return json_text if json_text.strip() else None
        except OSError:
            return None

    def save(self, json_text: str) -> None:
        """Atomically write JSON via a temporary file."""
        directory = self.cache_file_path.parent
        directory.mkdir(parents=True, exist_ok=True)

        temp_path = self.cache_file_path.with_suffix(".json.tmp")
        temp_path.write_text(json_text, encoding="utf-8")
        temp_path.replace(self.cache_file_path)
