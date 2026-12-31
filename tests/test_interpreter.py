import asyncio
from datetime import date, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from zoneinfo import ZoneInfo

import httpx
import pytest

from agenda_bot import interpreter, telegram_bot
from agenda_bot.config import Settings
from agenda_bot.interpreter import Extraction, Interpretation, InterpreterError, interpret
from agenda_bot.portuguese_time import Unclear, resolve_date, resolve_minutes, resolve_time

TODAY = date(2027, 3, 10)  # quarta-feira
NOW = datetime(2027, 3, 10, 9, 0, tzinfo=ZoneInfo("America/Sao_Paulo"))
SETTINGS = Settings(_env_file=None, ai_provider="ollama")


def fake(monkeypatch, **fields):
    data = dict(intencao="criar", titulo="dentista", dia="quinta", hora="17h", duracao="", lembrete="")
    monkeypatch.setattr(interpreter, "extract", Mock(return_value=Extraction(**(data | fields))))


@pytest.mark.parametrize("text,expected", [
    ("hoje", (2027, 3, 10)), ("amanhã", (2027, 3, 11)), ("depois de amanhã", (2027, 3, 12)),
    ("quinta", (2027, 3, 11)), ("terça-feira", (2027, 3, 16)), ("quarta que vem", (2027, 3, 17)),
    ("sexta da semana que vem", (2027, 3, 19)), ("daqui a 3 dias", (2027, 3, 13)),
    ("daqui a duas semanas", (2027, 3, 24)), ("dia 15", (2027, 3, 15)), ("dia 5", (2027, 4, 5)),
    ("20/04", (2027, 4, 20)), ("01/02", (2028, 2, 1)), ("20/04/2027", (2027, 4, 20)),
    ("3 de maio", (2027, 5, 3)),
])
def test_dates(text, expected):
    assert resolve_date(text, TODAY) == date(*expected)


@pytest.mark.parametrize("text", ["quarta", "31/02", "qualquer dia", ""])
def test_unclear_dates(text):
    with pytest.raises(Unclear):
        resolve_date(text, TODAY)


def test_day_rolls_over_year():
    assert resolve_date("dia 5", date(2027, 12, 20)) == date(2028, 1, 5)


@pytest.mark.parametrize("text,expected", [
    ("17h", (17, 0)), ("às 17:45", (17, 45)), ("15h30", (15, 30)), ("5 da tarde", (17, 0)),
    ("cinco e meia da tarde", (17, 30)), ("9 da manhã", (9, 0)), ("8 da noite", (20, 0)),
    ("meio-dia", (12, 0)), ("meio-dia e meia", (12, 30)), ("9h", (9, 0)), ("às 14", (14, 0)),
])
def test_times(text, expected):
    assert resolve_time(text) == expected


@pytest.mark.parametrize("text", ["às 5", "25h", "meia-noite", "cedo"])
def test_unclear_times(text):
    with pytest.raises(Unclear):
        resolve_time(text)


@pytest.mark.parametrize("text,expected", [
    ("1 hora", 60), ("meia hora", 30), ("1h30", 90), ("uma hora e meia", 90), ("45 min", 45),
    ("duas horas", 120), ("1 dia antes", 1440), ("1 hora e 15 minutos", 75),
])
def test_minutes(text, expected):
    assert resolve_minutes(text) == expected


def test_complete_request(monkeypatch):
    fake(monkeypatch, duracao="30 minutos", lembrete="1 hora antes")
    result = interpret("dentista quinta 17h por 30 minutos, avisa 1 hora antes", SETTINGS, now=NOW)
    assert result.draft.title == "Dentista"
    assert result.draft.start.isoformat() == "2027-03-11T17:00:00-03:00"
    assert (result.draft.end - result.draft.start).seconds == 1800
    assert result.draft.reminder_minutes == 60 and not result.draft.default_duration


def test_default_duration_is_visible(monkeypatch):
    fake(monkeypatch)
    assert interpret("dentista quinta 17h", SETTINGS, now=NOW).draft.default_duration


def test_invented_time_is_discarded(monkeypatch):
    fake(monkeypatch, hora="17h")
    result = interpret("dentista quinta", SETTINGS, now=NOW)
    assert result.kind == "reply" and "o horário" in result.text


def test_invented_period_becomes_question(monkeypatch):
    # Caso real no Telegram: "às 5" voltou do modelo como "5 da tarde".
    fake(monkeypatch, titulo="médico", dia="amanhã", hora="5 da tarde")
    result = interpret("médico amanhã às 5", SETTINGS, now=NOW)
    assert result.kind == "reply" and "manhã ou da tarde" in result.text


def test_number_words_are_grounded(monkeypatch):
    fake(monkeypatch, dia="amanhã", hora="7 da manhã")
    assert interpret("dentista amanhã sete da manhã", SETTINGS, now=NOW).draft.start.hour == 7


def test_bare_day_number_needs_the_word_day(monkeypatch):
    fake(monkeypatch, dia="22")
    assert interpret("dentista dia 22 às 17h", SETTINGS, now=NOW).draft.start.day == 22
    assert interpret("dentista 22 às 17h", SETTINGS, now=NOW).kind == "reply"


def test_past_time_is_refused(monkeypatch):
    fake(monkeypatch, dia="hoje", hora="8h")
    result = interpret("dentista hoje 8h", SETTINGS, now=NOW)
    assert result.kind == "reply" and "futuro" in result.text


@pytest.mark.parametrize("intent,kind", [("consultar", "list"), ("cancelar", "cancel"),
                                         ("reagendar", "reply"), ("outro", "reply")])
def test_other_intents_never_create(monkeypatch, intent, kind):
    fake(monkeypatch, intencao=intent)
    result = interpret("dentista quinta 17h", SETTINGS, now=NOW)
    assert result.kind == kind and result.draft is None


def test_long_message_does_not_reach_model(monkeypatch):
    fake(monkeypatch)
    assert interpret("a" * 501, SETTINGS, now=NOW).kind == "reply"
    interpreter.extract.assert_not_called()


@pytest.mark.parametrize("post", [
    Mock(side_effect=httpx.ConnectError("private")),
    Mock(return_value=httpx.Response(200, json={"message": {"content": "não é json"}},
                                     request=httpx.Request("POST", "http://x"))),
    Mock(return_value=httpx.Response(500, request=httpx.Request("POST", "http://x"))),
])
def test_model_failure_is_safe(monkeypatch, post):
    monkeypatch.setattr(interpreter.httpx, "post", post)
    with pytest.raises(InterpreterError) as exc:
        interpreter.extract("dentista", SETTINGS)
    assert "private" not in str(exc.value)


def message(text):
    return SimpleNamespace(effective_user=SimpleNamespace(id=123), effective_chat=SimpleNamespace(id=1),
                           message=SimpleNamespace(text=text, message_id=9, reply_text=AsyncMock()))


def bot_context(tmp_path, provider="ollama"):
    settings = Settings(_env_file=None, ai_provider=provider, google_calendar_id="test",
                        database_path=tmp_path / "db.sqlite3")
    return SimpleNamespace(bot_data={"settings": settings})


def test_natural_message_only_prepares(monkeypatch, tmp_path):
    draft = interpreter.parse_draft("07/10/2099 | 15:00", SETTINGS, title="Dentista")
    monkeypatch.setattr(telegram_bot, "interpret", Mock(return_value=Interpretation("draft", draft=draft)))
    payload = draft.model_dump(mode="json") | {"conflicts": []}
    prepare = Mock(return_value={"id": "a" * 32, "status": "pending", "kind": "create", "payload": payload})
    confirm = Mock()
    monkeypatch.setattr(telegram_bot.mutations, "prepare", prepare)
    monkeypatch.setattr(telegram_bot.mutations, "confirm", confirm)
    item = message("dentista dia 7")
    asyncio.run(telegram_bot.fallback(item, bot_context(tmp_path)))
    prepare.assert_called_once()
    confirm.assert_not_called()
    assert "Só executarei o pedido após sua confirmação" in item.message.reply_text.await_args.args[0]
    assert item.message.reply_text.await_args.kwargs["reply_markup"] is not None


def test_ai_disabled_does_not_call_model(monkeypatch, tmp_path):
    called = Mock()
    monkeypatch.setattr(telegram_bot, "interpret", called)
    asyncio.run(telegram_bot.fallback(message("dentista quinta"), bot_context(tmp_path, "disabled")))
    called.assert_not_called()


def test_natural_message_model_offline(monkeypatch, tmp_path):
    monkeypatch.setattr(telegram_bot, "interpret", Mock(side_effect=InterpreterError("Use /criar")))
    item = message("dentista quinta")
    asyncio.run(telegram_bot.fallback(item, bot_context(tmp_path)))
    assert item.message.reply_text.await_args.args[0] == "Use /criar"
