from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Callable, Protocol, TypeVar

T = TypeVar("T")


class SoasapErrorSource(str, Enum):
    """Subsystem that reported a background SDK error."""

    NETWORK = "network"
    DISK = "disk"
    PARSER = "parser"


@dataclass(frozen=True)
class SoasapErrorContext:
    """Structured error passed to ``SoasapClientOptions.on_error``."""

    exception: BaseException
    source: SoasapErrorSource
    is_transient: bool
    timestamp: datetime


SoasapErrorHandler = Callable[[SoasapErrorContext], None]


@dataclass
class SoasapClientOptions:
    """Options for :func:`create_soasap_client`."""

    api_key: str
    base_url: str = "https://api.soasap.com"
    preload: bool = False
    cache_directory: str | None = None
    on_error: SoasapErrorHandler | None = None


class SoasapClient(Protocol):
    """Thread-safe client for reading feature flags from an in-memory snapshot."""

    def get_bool(self, flag_key: str, default_value: bool = False) -> bool: ...

    def get_number(self, flag_key: str, default_value: float = 0) -> float: ...

    def get_string(self, flag_key: str, default_value: str = "") -> str: ...

    def get_json(self, flag_key: str, default_value: T | None = None) -> T | None: ...

    def get_flag(self, flag_key: str, default_value: bool = False) -> bool: ...

    def close(self, timeout: float = 5.0) -> None: ...


def create_error_context(
    exception: BaseException,
    source: SoasapErrorSource,
    is_transient: bool,
) -> SoasapErrorContext:
    return SoasapErrorContext(
        exception=exception,
        source=source,
        is_transient=is_transient,
        timestamp=datetime.now(timezone.utc),
    )
