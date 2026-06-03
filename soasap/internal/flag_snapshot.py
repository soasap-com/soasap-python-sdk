from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

INVALID_PAYLOAD_ERROR = ValueError("Invalid flags payload: root must be a JSON object.")


@dataclass(frozen=True)
class FlagSnapshot:
    """Immutable in-memory view of all flags for one environment."""

    flags: dict[str, Any]


def get_invalid_payload_error() -> ValueError:
    return INVALID_PAYLOAD_ERROR


def parse_flag_snapshot(json_text: str) -> FlagSnapshot | None:
    """Parse JSON whose root must be a plain object (``{}``)."""
    if not json_text or not json_text.strip():
        return None

    try:
        root = json.loads(json_text)
    except json.JSONDecodeError:
        return None

    if root is None or not isinstance(root, dict):
        return None

    return FlagSnapshot(flags=dict(root))
