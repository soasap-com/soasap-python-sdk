from __future__ import annotations

from soasap.client import SoasapClientImpl
from soasap.internal.sse_worker import HttpOpener
from soasap.types import SoasapClient, SoasapClientOptions, SoasapErrorHandler


def create_soasap_client(
    options: SoasapClientOptions | None = None,
    *,
    api_key: str | None = None,
    base_url: str = "https://api.soasap.com",
    preload: bool = False,
    cache_directory: str | None = None,
    on_error: SoasapErrorHandler | None = None,
    http_opener: HttpOpener | None = None,
) -> SoasapClient:
    """
    Create a singleton-ready SOASAP feature flags client.

    Example::

        flags = create_soasap_client(
            api_key=os.environ["SOASAP_API_KEY"],
            preload=True,
        )
    """
    if options is None:
        if api_key is None:
            raise TypeError("api_key is required.")
        options = SoasapClientOptions(
            api_key=api_key,
            base_url=base_url,
            preload=preload,
            cache_directory=cache_directory,
            on_error=on_error,
        )

    return SoasapClientImpl(options, http_opener=http_opener)
