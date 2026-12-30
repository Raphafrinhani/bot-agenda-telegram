import asyncio
import json
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
from googleapiclient.errors import HttpError

from agenda_bot.config import Settings
from agenda_bot import google_calendar as calendar
from agenda_bot import telegram_bot


@pytest.fixture
def settings(tmp_path):
    return Settings(_env_file=None, google_calendar_id="test-calendar",
                    database_path=tmp_path / "agenda.sqlite3",
                    google_token_path=tmp_path / "token.json",
                    google_credentials_path=tmp_path / "credentials.json")


def test_missing_token_requires_explicit_authorization(settings):
    with pytest.raises(calendar.CalendarError, match="--google-auth"):
        calendar.load_credentials(settings)


def test_wrong_scope_requires_new_consent(settings):
    settings.google_token_path.write_text(json.dumps({"scopes": []}), encoding="utf-8")
    with pytest.raises(calendar.CalendarError, match="Permissão"):
        calendar.load_credentials(settings)


def test_expired_token_refresh_is_saved(settings, monkeypatch):
    settings.google_token_path.write_text(json.dumps({"scopes": calendar.SCOPES}), encoding="utf-8")
    credentials = Mock(valid=False, refresh_token="fake-refresh")
    credentials.to_json.return_value = '{"token": "fake-token"}'
    monkeypatch.setattr(calendar.Credentials, "from_authorized_user_info", Mock(return_value=credentials))
    monkeypatch.setattr(calendar, "Request", Mock())
    assert calendar.load_credentials(settings) is credentials
    credentials.refresh.assert_called_once()
    assert json.loads(settings.google_token_path.read_text())["token"] == "fake-token"


def test_refresh_failure_hides_secrets(settings, monkeypatch):
    settings.google_token_path.write_text(json.dumps({"scopes": calendar.SCOPES}), encoding="utf-8")
    credentials = Mock(valid=False, refresh_token="fake-refresh")
    credentials.refresh.side_effect = RuntimeError("private-secret")
    monkeypatch.setattr(calendar.Credentials, "from_authorized_user_info", Mock(return_value=credentials))
    with pytest.raises(calendar.CalendarError) as exc:
        calendar.load_credentials(settings)
    assert "private-secret" not in str(exc.value)


@pytest.mark.parametrize("calendar_id", [None, "primary"])
def test_test_calendar_required(settings, calendar_id):
    settings.google_calendar_id = calendar_id
    with pytest.raises(calendar.CalendarError, match="agenda de teste"):
        calendar.list_upcoming(settings)


def test_query_uses_configured_calendar_utc_and_limits(settings, monkeypatch):
    monkeypatch.setattr(calendar, "load_credentials", Mock(return_value=Mock()))
    service = Mock()
    service.events.return_value.list.return_value.execute.return_value = {"items": []}
    monkeypatch.setattr(calendar, "build", Mock(return_value=service))
    now = datetime(2026, 10, 6, 23, tzinfo=timezone.utc)
    assert calendar.list_upcoming(settings, now=now) == []
    args = service.events.return_value.list.call_args.kwargs
    assert args["calendarId"] == "test-calendar"
    assert args["timeMin"] == "2026-10-06T23:00:00+00:00"
    assert args["timeMax"] == "2026-10-13T23:00:00+00:00"
    assert args["singleEvents"] and args["maxResults"] == 10
    service.close.assert_called_once()


def test_http_failure_is_sanitized(settings, monkeypatch):
    monkeypatch.setattr(calendar, "load_credentials", Mock(return_value=Mock()))
    service = Mock()
    service.events.return_value.list.return_value.execute.side_effect = HttpError(
        SimpleNamespace(status=403, reason="private-reason"), b'{"secret":"private-token"}',
    )
    monkeypatch.setattr(calendar, "build", Mock(return_value=service))
    with pytest.raises(calendar.CalendarError) as exc:
        calendar.list_upcoming(settings)
    assert "private" not in str(exc.value)
    service.close.assert_called_once()


def test_timed_event_converts_to_sao_paulo():
    events = [{"summary": "Teste", "start": {"dateTime": "2026-10-07T01:00:00Z"},
               "end": {"dateTime": "2026-10-07T02:00:00Z"}}]
    output = calendar.format_events(events, "America/Sao_Paulo")
    assert "06/10/2026 22:00" in output
    assert "06/10/2026 23:00" in output


def test_all_day_end_is_exclusive():
    events = [{"start": {"date": "2026-10-07"}, "end": {"date": "2026-10-09"}}]
    output = calendar.format_events(events, "America/Sao_Paulo")
    assert "07/10/2026 a 08/10/2026" in output
    assert "dia inteiro" in output and "Sem título" in output


def test_empty_agenda():
    assert "Nenhum evento" in calendar.format_events([], "America/Sao_Paulo")


def test_agenda_handler_returns_safe_setup_error(settings, monkeypatch):
    item = SimpleNamespace(message=SimpleNamespace(reply_text=AsyncMock()))
    context = SimpleNamespace(bot_data={"settings": settings})
    monkeypatch.setattr(telegram_bot, "list_upcoming", Mock(side_effect=calendar.CalendarError("Autorize no computador")))
    asyncio.run(telegram_bot.agenda(item, context))
    item.message.reply_text.assert_awaited_once_with("Autorize no computador")


def test_missing_oauth_file_has_safe_message(settings):
    with pytest.raises(calendar.CalendarError, match="JSON OAuth Desktop"):
        calendar.authorize_google(settings)
