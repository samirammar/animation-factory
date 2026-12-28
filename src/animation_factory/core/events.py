"""Small synchronous event bus used to decouple core state changes from the UI."""

from __future__ import annotations

import logging
from collections.abc import Callable
from enum import StrEnum
from typing import Any

logger = logging.getLogger(__name__)

EventHandler = Callable[[Any], None]


class AppEvent(StrEnum):
    RECENTS_CHANGED = "recents_changed"
    SETTINGS_CHANGED = "settings_changed"
    PROJECT_OPENED = "project_opened"
    PROJECT_SAVED = "project_saved"
    PROJECT_CLOSED = "project_closed"


class EventBus:
    """Synchronous publish/subscribe hub with isolated subscriber failures."""

    def __init__(self) -> None:
        self._handlers: dict[AppEvent, list[EventHandler]] = {event: [] for event in AppEvent}

    def subscribe(self, event: AppEvent, handler: EventHandler) -> Callable[[], None]:
        """Register ``handler``; returns a callable that unsubscribes it."""
        handlers = self._handlers[event]
        handlers.append(handler)

        def unsubscribe() -> None:
            self.unsubscribe(event, handler)

        return unsubscribe

    def unsubscribe(self, event: AppEvent, handler: EventHandler) -> None:
        handlers = self._handlers[event]
        try:
            handlers.remove(handler)
        except ValueError:
            pass

    def emit(self, event: AppEvent, payload: Any = None) -> None:
        for handler in list(self._handlers[event]):
            try:
                handler(payload)
            except Exception:  # noqa: BLE001 - one faulty subscriber must not break others
                logger.exception("Event handler for %s failed", event)

    def subscriber_count(self, event: AppEvent) -> int:
        return len(self._handlers[event])
