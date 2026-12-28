from __future__ import annotations

from animation_factory.core.events import AppEvent, EventBus


def test_subscribe_emit_and_unsubscribe() -> None:
    bus = EventBus()
    received: list[object] = []

    unsubscribe = bus.subscribe(AppEvent.PROJECT_OPENED, received.append)
    bus.emit(AppEvent.PROJECT_OPENED, "project-a")
    assert received == ["project-a"]

    # Events are scoped by name.
    bus.emit(AppEvent.PROJECT_SAVED, "ignored")
    assert received == ["project-a"]

    unsubscribe()
    bus.emit(AppEvent.PROJECT_OPENED, "project-b")
    assert received == ["project-a"]
    assert bus.subscriber_count(AppEvent.PROJECT_OPENED) == 0


def test_failing_subscriber_does_not_block_others() -> None:
    bus = EventBus()
    received: list[object] = []

    def broken(payload: object) -> None:
        raise RuntimeError("boom")

    bus.subscribe(AppEvent.RECENTS_CHANGED, broken)
    bus.subscribe(AppEvent.RECENTS_CHANGED, received.append)

    bus.emit(AppEvent.RECENTS_CHANGED, 42)

    assert received == [42]
    assert bus.subscriber_count(AppEvent.RECENTS_CHANGED) == 2


def test_unsubscribe_unknown_handler_is_noop() -> None:
    bus = EventBus()
    bus.unsubscribe(AppEvent.SETTINGS_CHANGED, lambda payload: None)
    assert bus.subscriber_count(AppEvent.SETTINGS_CHANGED) == 0
