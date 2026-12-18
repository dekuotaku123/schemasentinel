"""Administrator switch for model traffic.

When the switch is OFF, SchemaSentinel sends no request of any kind to the LLM: not the availability probe (`llm_status`), not a
generation call.  Live-mode runs then stop with LLM_UNAVAILABLE (or, if switched off mid-run, finish as LIVE (DEGRADED) with the
fallbacks listed), exactly as if the model were unreachable.  Deterministic mode never uses the model and is unaffected.

The state lives in this process (checked on every call, so it takes effect immediately) and is persisted by the admin API in the
`app_settings` table so it survives restarts.  Run the API as a single process (the default): a second worker process would not see
a change made through the first until it restarts.
"""

from __future__ import annotations

import threading
from datetime import UTC, datetime

DISABLED_DETAIL = "LLM requests are switched off by the administrator. Deterministic mode still works."
SETTING_KEY = "llm_enabled"


class LLMSwitch:
    def __init__(self, enabled: bool = True):
        self._lock = threading.Lock()
        self._enabled = enabled
        self._changed_at: datetime | None = None
        self._source = "default"  # default (SS_LLM_ENABLED) | stored (set by an administrator)

    @property
    def enabled(self) -> bool:
        return self._enabled

    def configure_default(self, enabled: bool) -> None:
        """Initial state from configuration, before any stored administrator choice is applied."""
        with self._lock:
            self._enabled, self._changed_at, self._source = enabled, None, "default"

    def apply_stored(self, enabled: bool, changed_at: datetime | None) -> None:
        with self._lock:
            self._enabled, self._changed_at, self._source = enabled, changed_at, "stored"

    def set(self, enabled: bool) -> datetime:
        now = datetime.now(UTC)
        with self._lock:
            self._enabled, self._changed_at, self._source = enabled, now, "stored"
        return now

    def state(self) -> dict:
        with self._lock:
            return {"enabled": self._enabled, "changed_at": self._changed_at.isoformat(timespec="seconds") if self._changed_at else None,
                    "source": self._source}


switch = LLMSwitch()


def llm_enabled() -> bool:
    return switch.enabled
