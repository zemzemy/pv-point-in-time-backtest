"""One HTTP client factory so both fetchers share TLS and identification settings."""

from __future__ import annotations

import ssl

import httpx

USER_AGENT = "pv-point-in-time-backtest/0.1 (personal non-commercial research)"


def client(timeout: float = 60.0) -> httpx.Client:
    # The OS trust store rather than certifi: on networks that inspect TLS the inspecting CA is
    # only installed in the OS store, and switching verification off is not an option.
    return httpx.Client(
        timeout=timeout,
        headers={"User-Agent": USER_AGENT},
        verify=ssl.create_default_context(),
        follow_redirects=True,
    )
