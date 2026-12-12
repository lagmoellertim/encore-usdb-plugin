"""The current readiness and readiness/changed notifications (doc-33 part 1 & 7)."""

from __future__ import annotations

from typing import Any, Callable

from usdb_plugin.protocol import PluginReadiness

_current_readiness: PluginReadiness = {
    "ready": False,
    "message": "Starting",
}

_notification_sender: Callable[[str, Any], None] | None = None


def get_readiness() -> PluginReadiness:
    """Return a copy of the current readiness dict."""
    return dict(_current_readiness)  # type: ignore[return-value]


def set_readiness(readiness: PluginReadiness, notify: bool = True) -> None:
    """Update readiness and emit a readiness/changed notification if changed and notify=True."""
    global _current_readiness
    if _current_readiness != readiness:
        _current_readiness = readiness
        if notify and _notification_sender is not None:
            _notification_sender("readiness/changed", dict(_current_readiness))


def send_notification(method: str, params: Any) -> None:
    """Send a JSON-RPC notification to the host if sender is configured."""
    if _notification_sender is not None:
        _notification_sender(method, params)


def set_notification_sender(sender: Callable[[str, Any], None] | None) -> None:
    """Configure the callback used to send notifications to the host."""
    global _notification_sender
    _notification_sender = sender
