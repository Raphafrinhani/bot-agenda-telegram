import asyncio
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from telegram.error import NetworkError, Forbidden, RetryAfter

from agenda_bot.config import Settings
from agenda_bot.storage import Store
from agenda_bot.commands import parse_draft
from agenda_bot import reminders, mutations


@pytest.fixture
def setup(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, telegram_user_id=123, google_calendar_id="test",
                        database_path=tmp_path / "db.sqlite3")
    store = Store(settings.database_path)
    now = 2000000000.0
    start = now + 60
    with store.connect() as db:
        store.write_reminder(db, 123, "test", "event", "Teste", start, 1)
    event = {"id": "event", "summary": "Teste", "start": {"dateTime": datetime.fromtimestamp(start, timezone.utc).isoformat()}}
    monkeypatch.setattr(reminders, "current_event", Mock(return_value=event))
    bot = SimpleNamespace(send_message=AsyncMock())
    return settings, store, bot, now, event


def run_tick(setup, *, at=None):
    settings, store, bot, now, _ = setup
    asyncio.run(reminders.process_due(bot, settings, store, now=now if at is None else at))


def test_due_sends_once_and_survives_restart(setup):
    settings, store, bot, now, _ = setup
    setup = (settings, Store(settings.database_path), bot, now, setup[4])
    run_tick(setup)
    run_tick(setup)
    bot.send_message.assert_awaited_once()
    assert bot.send_message.call_args.kwargs["chat_id"] == 123
    assert store.reminder(123, "test", "event")["status"] == "sent"


def test_future_reminder_does_not_send(setup):
    run_tick(setup, at=setup[3]-1)
    setup[2].send_message.assert_not_awaited()


def test_deleted_google_event_cancels_notice(setup, monkeypatch):
    monkeypatch.setattr(reminders, "current_event", Mock(return_value=None))
    run_tick(setup)
    assert setup[1].reminder(123, "test", "event")["status"] == "cancelled"
    setup[2].send_message.assert_not_awaited()


def test_external_reschedule_recomputes_due_without_old_notice(setup):
    settings, store, bot, now, event = setup
    event["start"]["dateTime"] = datetime.fromtimestamp(now+600, timezone.utc).isoformat()
    run_tick(setup)
    assert store.reminder(123, "test", "event")["due"] == now+540
    bot.send_message.assert_not_awaited()


def test_started_event_is_expired(setup):
    run_tick(setup, at=setup[3]+60)
    assert setup[1].reminder(123, "test", "event")["status"] == "expired"
    setup[2].send_message.assert_not_awaited()


def test_more_than_fifteen_minutes_late_is_expired(setup, monkeypatch):
    settings, store, bot, now, event = setup
    with store.connect() as db:
        store.write_reminder(db, 123, "test", "event", "Teste", now+3600, 60)
    event["start"]["dateTime"] = datetime.fromtimestamp(now+3600, timezone.utc).isoformat()
    run_tick(setup, at=now+901)
    assert store.reminder(123, "test", "event")["status"] == "expired"
    bot.send_message.assert_not_awaited()


def test_late_notice_inside_grace_is_labeled(setup):
    settings, store, bot, now, event = setup
    with store.connect() as db:
        store.write_reminder(db, 123, "test", "event", "Teste", now+3600, 60)
    event["start"]["dateTime"] = datetime.fromtimestamp(now+3600, timezone.utc).isoformat()
    run_tick(setup, at=now+60)
    assert "atrasado" in bot.send_message.call_args.kwargs["text"]


def test_network_retry_is_persistent_and_limited(setup):
    settings, store, bot, now, event = setup
    with store.connect() as db:
        store.write_reminder(db, 123, "test", "event", "Teste", now+3600, 60)
    event["start"]["dateTime"] = datetime.fromtimestamp(now+3600, timezone.utc).isoformat()
    bot.send_message.side_effect = NetworkError("private-secret")
    run_tick(setup)
    assert store.reminder(123, "test", "event")["next_attempt"] == now+30
    run_tick(setup, at=now+29)
    assert bot.send_message.await_count == 1
    run_tick(setup, at=now+30)
    run_tick(setup, at=now+90)
    run_tick(setup, at=now+200)
    assert bot.send_message.await_count == 3
    assert store.reminder(123, "test", "event")["status"] == "failed"


def test_rate_limit_respects_retry_after(setup, monkeypatch):
    monkeypatch.setenv("PTB_TIMEDELTA", "1")
    setup[2].send_message.side_effect = RetryAfter(45)
    run_tick(setup)
    assert setup[1].reminder(123, "test", "event")["next_attempt"] == setup[3]+45


def test_blocked_bot_fails_without_retry(setup):
    setup[2].send_message.side_effect = Forbidden("blocked")
    run_tick(setup)
    assert setup[1].reminder(123, "test", "event")["status"] == "failed"


def test_lease_prevents_duplicate_claim_and_recovers_after_restart(setup):
    settings, store, bot, now, event = setup
    with store.connect() as db:
        store.write_reminder(db, 123, "test", "event", "Teste", now+3600, 60)
    event["start"]["dateTime"] = datetime.fromtimestamp(now+3600, timezone.utc).isoformat()
    item = store.reminder(123, "test", "event")
    assert store.claim_reminder(item, now)
    assert not store.claim_reminder(item, now)
    reopened = Store(settings.database_path)
    assert reopened.due_reminders(123, "test", now+119) == []
    asyncio.run(reminders.process_due(bot, settings, reopened, now=now+120))
    bot.send_message.assert_awaited_once()


def test_owner_and_calendar_isolation(setup):
    settings, store, bot, now, _ = setup
    settings.telegram_user_id = 456
    run_tick(setup)
    bot.send_message.assert_not_awaited()
    assert store.due_reminders(123, "other", now) == []


def test_revised_reminder_cannot_be_marked_sent_by_old_lease(setup):
    _, store, _, now, _ = setup
    old = store.reminder(123, "test", "event")
    store.reschedule_reminder(old, "Novo", now+600)
    store.reminder_state(old, "sent")
    assert store.reminder(123, "test", "event")["status"] == "pending"


def test_move_updates_notice_and_cancel_disables_it_atomically(setup):
    _, store, _, now, _ = setup
    start = datetime.fromtimestamp(now+600, timezone.utc).isoformat()
    payload = {"title": "Teste", "start": start, "reminder_minutes": 2}
    item = store.prepare("move", 123, "test", "move", payload)
    store.complete_operation(item, "event", "reagendado")
    reminder = store.reminder(123, "test", "event")
    assert reminder["due"] == now+480 and reminder["minutes"] == 2
    assert store.get(item["id"])["status"] == "done"
    deletion = store.prepare("delete", 123, "test", "delete", payload)
    store.complete_operation(deletion, "event", "cancelado")
    assert store.reminder(123, "test", "event")["status"] == "cancelled"


def test_draft_accepts_explicit_reminder(setup):
    parsed = parse_draft("Teste | 07/10/2099 | 15:00 | 60 | 30", setup[0])
    assert parsed.reminder_minutes == 30


@pytest.mark.parametrize("minutes", ["0", "-1", "40321", "abc"])
def test_invalid_reminder_is_rejected(setup, minutes):
    with pytest.raises(ValueError):
        parse_draft(f"Teste | 07/10/2099 | 15:00 | 60 | {minutes}", setup[0])


def test_confirm_creation_schedules_notice_only_after_google_success(setup, monkeypatch):
    settings, store, _, _, _ = setup
    parsed = parse_draft("Novo | 07/10/2099 | 15:00 | 60 | 30", settings)
    payload = parsed.model_dump(mode="json")
    payload["conflicts"] = []
    item = store.prepare("new", 123, "test", "create", payload)
    monkeypatch.setattr(mutations, "load_credentials", Mock(return_value=Mock()))
    service = Mock()
    monkeypatch.setattr(mutations, "build", Mock(return_value=service))
    monkeypatch.setattr(mutations, "get_event", Mock(return_value=None))
    monkeypatch.setattr(mutations, "conflicts", Mock(return_value=[]))
    service.events.return_value.insert.return_value.execute.side_effect = TimeoutError()
    with pytest.raises(mutations.CalendarError):
        mutations.confirm(settings, store, item["id"], 123)
    assert store.reminder(123, "test", item["id"]) is None
    service.events.return_value.insert.return_value.execute.side_effect = None
    service.events.return_value.insert.return_value.execute.return_value = {
        "id": item["id"], "extendedProperties": {"private": {"agenda_operation": item["id"]}},
    }
    mutations.confirm(settings, store, item["id"], 123)
    notice = store.reminder(123, "test", item["id"])
    assert notice["due"] == parsed.start.timestamp()-1800
    revision = notice["revision"]
    mutations.confirm(settings, store, item["id"], 123)
    assert store.reminder(123, "test", item["id"])["revision"] == revision


def test_move_preserves_existing_antecedence_in_preview(setup, monkeypatch):
    settings, store, _, _, _ = setup
    reference = store.reference("test", "event")
    monkeypatch.setattr(mutations, "load_credentials", Mock(return_value=Mock()))
    monkeypatch.setattr(mutations, "build", Mock(return_value=Mock()))
    monkeypatch.setattr(mutations, "get_event", Mock(return_value={
        "id": "event", "etag": "v1", "summary": "Teste", "start": {"dateTime": "2099-10-07T15:00:00-03:00"},
    }))
    monkeypatch.setattr(mutations, "conflicts", Mock(return_value=[]))
    item = mutations.prepare(settings, store, "move", 123, "move",
        parse_draft("08/10/2099 | 15:00", settings, title="Evento"), reference)
    assert item["payload"]["reminder_minutes"] == 1


def test_google_failure_never_sends_unverified_notice(setup, monkeypatch):
    monkeypatch.setattr(reminders, "current_event", Mock(side_effect=RuntimeError("private-api-error")))
    run_tick(setup)
    setup[2].send_message.assert_not_awaited()
    assert setup[1].reminder(123, "test", "event")["status"] == "pending"


def test_worker_lifecycle_cancels_task(setup):
    async def scenario():
        app = SimpleNamespace(bot_data={"settings": setup[0], "reminder_lock": asyncio.Lock()}, bot=setup[2])
        await reminders.start_worker(app)
        task = app.bot_data["reminder_task"]
        await reminders.stop_worker(app)
        assert task.cancelled()
    asyncio.run(scenario())
