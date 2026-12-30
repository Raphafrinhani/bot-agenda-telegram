from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock, AsyncMock
from zoneinfo import ZoneInfo
import asyncio

import pytest

from agenda_bot.config import Settings
from agenda_bot.commands import parse_draft
from agenda_bot.google_calendar import CalendarError
from agenda_bot.storage import Store
from agenda_bot import mutations as mutations
from agenda_bot.telegram_bot import authorize, operation_callback, operation_view
from telegram.ext import ApplicationHandlerStop
from googleapiclient.errors import HttpError


@pytest.fixture
def setup(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, google_calendar_id="test", database_path=tmp_path / "db.sqlite3")
    store = Store(settings.database_path)
    service = Mock()
    monkeypatch.setattr(mutations, "load_credentials", Mock(return_value=Mock()))
    monkeypatch.setattr(mutations, "build", Mock(return_value=service))
    monkeypatch.setattr(mutations, "get_event", Mock(return_value=None))
    monkeypatch.setattr(mutations, "conflicts", Mock(return_value=[]))
    return settings, store, service


def draft(settings):
    return parse_draft("Teste | 07/10/2099 | 15:00", settings)


def operation(settings, store, kind="create", **extras):
    payload = draft(settings).model_dump(mode="json")
    payload.update(conflicts=[], **extras)
    return store.prepare("chat:1", 123, "test", kind, payload)


@pytest.mark.parametrize("text", ["Teste amanhã às 15h", "Teste | 31/02/2099 | 15:00",
    "Teste | 07/10/2099 | 25:00", "Teste | 07/10/2099 | 15:00 | 0",
    "Teste | 07/10/2020 | 15:00"])
def test_invalid_explicit_command_rejected(setup, text):
    with pytest.raises(ValueError):
        parse_draft(text, setup[0])


def test_default_duration_and_midnight(setup):
    item = parse_draft("Teste | 07/10/2099 | 23:30", setup[0])
    assert item.default_duration
    assert item.end.day == 8 and item.end.hour == 0


def test_reference_persists_and_is_calendar_scoped(setup):
    settings, store, _ = setup
    ref = store.reference("test", "google-id")
    reopened = Store(settings.database_path)
    assert reopened.event_id("test", ref) == "google-id"
    with pytest.raises(ValueError):
        reopened.event_id("other", ref)


def test_duplicate_message_and_semantic_command_reuse_operation(setup):
    settings, store, _ = setup
    first = operation(settings, store)
    payload = first["payload"]
    payload["conflicts"] = [{"id": "new", "title": "new"}]
    second = store.prepare("chat:2", 123, "test", "create", payload)
    assert second["id"] == first["id"]
    assert Store(settings.database_path).get(first["id"])["status"] == "pending"


def test_prepare_is_read_only(setup):
    settings, store, service = setup
    item = mutations.prepare(settings, store, "chat:1", 123, "create", draft(settings))
    assert item["status"] == "pending"
    service.events.return_value.insert.assert_not_called()


def test_repeated_source_skips_google(setup):
    settings, store, service = setup
    first = operation(settings, store)
    service.reset_mock()
    assert mutations.prepare(settings, store, "chat:1", 123, "create", draft(settings))["id"] == first["id"]
    service.events.assert_not_called()


def test_create_once_with_fixed_id_and_done_replay(setup):
    settings, store, service = setup
    item = operation(settings, store)
    response = {"id": item["id"], "extendedProperties": {"private": {"agenda_operation": item["id"]}}}
    service.events.return_value.insert.return_value.execute.return_value = response
    result = mutations.confirm(settings, store, item["id"], 123)
    assert "criado" in result
    assert mutations.confirm(settings, store, item["id"], 123) == result
    service.events.return_value.insert.assert_called_once()
    assert service.events.return_value.insert.call_args.kwargs["body"]["id"] == item["id"]


def test_lost_insert_response_recovers_after_restart(setup, monkeypatch):
    settings, store, service = setup
    item = operation(settings, store)
    service.events.return_value.insert.return_value.execute.side_effect = TimeoutError("secret")
    with pytest.raises(CalendarError):
        mutations.confirm(settings, store, item["id"], 123)
    assert store.get(item["id"])["status"] == "executing"
    monkeypatch.setattr(mutations, "get_event", Mock(return_value={
        "id": item["id"], "extendedProperties": {"private": {"agenda_operation": item["id"]}},
    }))
    assert "criado" in mutations.confirm(settings, Store(settings.database_path), item["id"], 123)
    service.events.return_value.insert.assert_called_once()


def test_confirm_wrong_owner_cannot_write(setup):
    settings, store, service = setup
    item = operation(settings, store)
    with pytest.raises(CalendarError):
        mutations.confirm(settings, store, item["id"], 456)
    service.events.return_value.insert.assert_not_called()


def test_changed_conflicts_require_second_review(setup, monkeypatch):
    settings, store, service = setup
    item = operation(settings, store)
    monkeypatch.setattr(mutations, "conflicts", Mock(return_value=[{"id": "busy", "etag": "v1", "title": "Ocupado"}]))
    with pytest.raises(mutations.ReviewAgain):
        mutations.confirm(settings, store, item["id"], 123)
    service.events.return_value.insert.assert_not_called()
    text, keyboard = operation_view(store.get(item["id"]), settings.timezone)
    assert "conflito" in text and "Confirmar mesmo assim" == keyboard.inline_keyboard[0][0].text


def test_expired_confirmation_does_not_write(setup, monkeypatch):
    settings, store, service = setup
    item = operation(settings, store)
    monkeypatch.setattr(mutations.time, "time", lambda: item["created"] + 901)
    with pytest.raises(CalendarError, match="expirou"):
        mutations.confirm(settings, store, item["id"], 123)
    assert store.get(item["id"])["status"] == "expired"
    service.events.return_value.insert.assert_not_called()


def test_external_edit_blocks_reschedule(setup, monkeypatch):
    settings, store, service = setup
    item = operation(settings, store, "move", event_id="event1", etag="old")
    monkeypatch.setattr(mutations, "get_event", Mock(return_value={"id": "event1", "etag": "new"}))
    with pytest.raises(mutations.StaleOperation):
        mutations.confirm(settings, store, item["id"], 123)
    service.events.return_value.patch.assert_not_called()


def test_reschedule_preserves_metadata_and_uses_etag(setup, monkeypatch):
    settings, store, service = setup
    item = operation(settings, store, "move", event_id="event1", etag="v1")
    current = {"id": "event1", "etag": "v1", "extendedProperties": {"private": {"other": "keep"}}}
    monkeypatch.setattr(mutations, "get_event", Mock(return_value=current))
    response = {"id": "event1", "extendedProperties": {"private": {"agenda_operation": item["id"]}}}
    request = SimpleNamespace(headers={}, execute=Mock(return_value=response))
    service.events.return_value.patch.return_value = request
    assert "reagendado" in mutations.confirm(settings, store, item["id"], 123)
    body = service.events.return_value.patch.call_args.kwargs["body"]
    assert "reminders" not in body and "summary" not in body
    assert body["extendedProperties"]["private"]["other"] == "keep"
    assert request.headers["If-Match"] == "v1"


def test_lost_delete_response_reconciles_absence(setup, monkeypatch):
    settings, store, service = setup
    item = operation(settings, store, "delete", event_id="event1", etag="v1")
    monkeypatch.setattr(mutations, "get_event", Mock(return_value={"id": "event1", "etag": "v1"}))
    request = SimpleNamespace(headers={}, execute=Mock(side_effect=TimeoutError()))
    service.events.return_value.delete.return_value = request
    with pytest.raises(CalendarError):
        mutations.confirm(settings, store, item["id"], 123)
    monkeypatch.setattr(mutations, "get_event", Mock(return_value=None))
    assert "cancelado" in mutations.confirm(settings, store, item["id"], 123)
    request.execute.assert_called_once()


def test_unauthorized_callback_is_stopped():
    item = SimpleNamespace(effective_user=SimpleNamespace(id=456),
                           effective_chat=SimpleNamespace(type="private"), callback_query=Mock())
    with pytest.raises(ApplicationHandlerStop):
        asyncio.run(authorize(item, SimpleNamespace(bot_data={"owner_id": 123})))


def test_discard_confirmation_does_not_call_google(setup):
    settings, store, service = setup
    item = operation(settings, store)
    query = SimpleNamespace(data="no:" + item["id"], answer=AsyncMock(), edit_message_text=AsyncMock())
    update = SimpleNamespace(callback_query=query, effective_user=SimpleNamespace(id=123))
    asyncio.run(operation_callback(update, SimpleNamespace(bot_data={"settings": settings})))
    assert store.get(item["id"])["status"] == "discarded"
    service.events.return_value.insert.assert_not_called()


def test_lost_patch_response_does_not_patch_twice(setup, monkeypatch):
    settings, store, service = setup
    item = operation(settings, store, "move", event_id="event1", etag="v1")
    monkeypatch.setattr(mutations, "get_event", Mock(return_value={"id": "event1", "etag": "v1"}))
    request = SimpleNamespace(headers={}, execute=Mock(side_effect=TimeoutError()))
    service.events.return_value.patch.return_value = request
    with pytest.raises(CalendarError):
        mutations.confirm(settings, store, item["id"], 123)
    monkeypatch.setattr(mutations, "get_event", Mock(return_value={
        "id": "event1", "etag": "v2", "extendedProperties": {"private": {"agenda_operation": item["id"]}},
    }))
    assert "reagendado" in mutations.confirm(settings, store, item["id"], 123)
    request.execute.assert_called_once()


def test_insert_conflict_only_recovers_matching_operation(setup, monkeypatch):
    settings, store, service = setup
    item = operation(settings, store)
    monkeypatch.setattr(mutations, "get_event", Mock(side_effect=[None, {
        "id": item["id"], "extendedProperties": {"private": {"agenda_operation": item["id"]}},
    }]))
    service.events.return_value.insert.return_value.execute.side_effect = HttpError(
        SimpleNamespace(status=409, reason="Conflict"), b'{}',
    )
    assert "criado" in mutations.confirm(settings, store, item["id"], 123)
    service.events.return_value.insert.assert_called_once()


def test_etag_race_returns_stale_error(setup, monkeypatch):
    settings, store, service = setup
    item = operation(settings, store, "delete", event_id="event1", etag="v1")
    monkeypatch.setattr(mutations, "get_event", Mock(return_value={"id": "event1", "etag": "v1"}))
    request = SimpleNamespace(headers={}, execute=Mock(side_effect=HttpError(
        SimpleNamespace(status=412, reason="Precondition Failed"), b'{}',
    )))
    service.events.return_value.delete.return_value = request
    with pytest.raises(mutations.StaleOperation):
        mutations.confirm(settings, store, item["id"], 123)
    assert store.get(item["id"])["status"] != "done"


@pytest.mark.parametrize("event", [
    {"recurrence": ["RRULE:FREQ=DAILY"]}, {"recurringEventId": "series"},
    {"attendees": [{"email": "test@example.com"}]}, {"start": {"date": "2099-10-07"}},
])
def test_unsupported_events_are_not_modified(event):
    with pytest.raises(CalendarError):
        mutations.editable(event)


def test_discarded_operation_has_no_confirm_button(setup):
    settings, store, _ = setup
    item = operation(settings, store)
    store.set_state(item["id"], "discarded")
    _, keyboard = operation_view(store.get(item["id"]), settings.timezone)
    assert keyboard is None


def test_repeated_done_callback_returns_success_without_edit_or_google(setup):
    settings, store, service = setup
    item = operation(settings, store)
    store.set_state(item["id"], "done", result="Google confirmou: criado.")
    query = SimpleNamespace(data="ok:" + item["id"], answer=AsyncMock(),
                            edit_message_text=AsyncMock(), message=SimpleNamespace(reply_text=AsyncMock()))
    update = SimpleNamespace(callback_query=query, effective_user=SimpleNamespace(id=123))
    asyncio.run(operation_callback(update, SimpleNamespace(bot_data={"settings": settings})))
    query.edit_message_text.assert_not_awaited()
    query.message.reply_text.assert_awaited_once_with("Google confirmou: criado.")
    service.events.return_value.insert.assert_not_called()


def test_telegram_edit_failure_does_not_report_google_uncertainty(setup, monkeypatch):
    settings, store, _ = setup
    item = operation(settings, store)
    monkeypatch.setattr(mutations, "confirm", Mock(return_value="Google confirmou: criado."))
    query = SimpleNamespace(data="ok:" + item["id"], answer=AsyncMock(),
                            edit_message_text=AsyncMock(side_effect=RuntimeError("message not modified")),
                            message=SimpleNamespace(reply_text=AsyncMock()))
    update = SimpleNamespace(callback_query=query, effective_user=SimpleNamespace(id=123))
    asyncio.run(operation_callback(update, SimpleNamespace(bot_data={"settings": settings})))
    query.message.reply_text.assert_awaited_once_with("Google confirmou: criado.")
