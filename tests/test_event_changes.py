from datetime import date, datetime
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest

from agenda_bot import event_changes, interpreter
from agenda_bot.config import Settings
from agenda_bot.event_changes import find_event, prepare_change
from agenda_bot.google_calendar import CalendarError
from agenda_bot.interpreter import Extraction, Interpretation, interpret
from agenda_bot.storage import Store

NOW = datetime(2027, 3, 10, 9, 0, tzinfo=ZoneInfo("America/Sao_Paulo"))


def event(event_id, title, start="2099-10-07T17:00:00-03:00", end="2099-10-07T17:30:00-03:00"):
    return {"id": event_id, "summary": title, "start": {"dateTime": start}, "end": {"dateTime": end}}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    settings = Settings(_env_file=None, google_calendar_id="test", database_path=tmp_path / "db.sqlite3")
    prepare = Mock(return_value={"id": "operation"})
    monkeypatch.setattr(event_changes.mutations, "prepare", prepare)
    return settings, Store(settings.database_path), prepare


def calendar(monkeypatch, *events):
    monkeypatch.setattr(event_changes, "list_upcoming", Mock(return_value=list(events)))


def understand(monkeypatch, message, **fields):
    data = dict(intencao="reagendar", titulo="dentista", dia="", hora="", duracao="", lembrete="")
    monkeypatch.setattr(interpreter, "extract", Mock(return_value=Extraction(**(data | fields))))
    return interpret(message, Settings(_env_file=None), now=NOW)


def test_cancel_prepares_only_the_matching_event(setup, monkeypatch):
    settings, store, prepare = setup
    calendar(monkeypatch, event("a", "Academia"), event("b", "Dentista"))
    prepare_change(settings, store, "1:1", 123, Interpretation("cancel", title="o dentista"))
    args = prepare.call_args.args
    assert args[4] == "delete" and store.event_id("test", args[6]) == "b"


def test_match_ignores_accents_and_uses_every_word(setup):
    settings, store, _ = setup
    events = [event("a", "Reunião com Ana"), event("b", "Reunião com Bruno")]
    request = Interpretation("cancel", title="reuniao do Bruno")
    assert find_event(events, request, settings, store)["id"] == "b"


def test_ambiguous_title_lists_options_without_choosing(setup, monkeypatch):
    settings, store, prepare = setup
    calendar(monkeypatch, event("a", "Dentista"), event("b", "Dentista da Maria"))
    with pytest.raises(CalendarError) as exc:
        prepare_change(settings, store, "1:1", 123, Interpretation("cancel", title="dentista"))
    assert "Encontrei 2" in str(exc.value) and store.reference("test", "b") in str(exc.value)
    prepare.assert_not_called()


def test_day_separates_events_with_same_name(setup):
    settings, store, _ = setup
    events = [event("a", "Dentista"), event("b", "Dentista", "2099-10-09T17:00:00-03:00", "2099-10-09T18:00:00-03:00")]
    request = Interpretation("cancel", title="dentista", day=date(2099, 10, 9))
    assert find_event(events, request, settings, store)["id"] == "b"


@pytest.mark.parametrize("title", ["cardiologista", "compromisso", "o"])
def test_unknown_or_generic_title_changes_nothing(setup, monkeypatch, title):
    settings, store, prepare = setup
    calendar(monkeypatch, event("a", "Dentista"))
    with pytest.raises(CalendarError):
        prepare_change(settings, store, "1:1", 123, Interpretation("cancel", title=title))
    prepare.assert_not_called()


@pytest.mark.parametrize("fields,expected", [
    (dict(day=date(2099, 10, 12)), "2099-10-12T17:00:00-03:00"),
    (dict(time=(10, 0)), "2099-10-07T10:00:00-03:00"),
    (dict(day=date(2099, 10, 12), time=(10, 0)), "2099-10-12T10:00:00-03:00"),
])
def test_move_keeps_what_was_not_said(setup, monkeypatch, fields, expected):
    settings, store, prepare = setup
    calendar(monkeypatch, event("a", "Dentista"))
    prepare_change(settings, store, "1:1", 123, Interpretation("move", title="dentista", **fields))
    draft = prepare.call_args.args[5]
    assert draft.start.isoformat() == expected and (draft.end - draft.start).seconds == 1800


def test_all_day_event_is_not_moved(setup, monkeypatch):
    settings, store, prepare = setup
    calendar(monkeypatch, {"id": "a", "summary": "Dentista", "start": {"date": "2099-10-07"}, "end": {"date": "2099-10-08"}})
    with pytest.raises(CalendarError):
        prepare_change(settings, store, "1:1", 123, Interpretation("move", title="dentista", time=(10, 0)))
    prepare.assert_not_called()


def test_cancel_with_day(monkeypatch):
    result = understand(monkeypatch, "cancela o dentista de sexta", intencao="cancelar", dia="sexta")
    assert (result.kind, result.title, result.day) == ("cancel", "dentista", date(2027, 3, 12))


def test_move_uses_target_day(monkeypatch):
    result = understand(monkeypatch, "passa o dentista de quinta para sexta às 10h", dia="sexta", hora="10h")
    assert (result.kind, result.day, result.time) == ("move", date(2027, 3, 12), (10, 0))


@pytest.mark.parametrize("message,fields", [
    ("passa o dentista de quinta para sexta", dict(dia="quinta")),  # modelo confundiu origem e destino
    ("adia o dentista", {}),
    ("adia o dentista em uma semana", dict(dia="em uma semana")),
    ("passa o dentista para 1 hora mais tarde", dict(hora="1 hora mais tarde")),
])
def test_unclear_target_becomes_question(monkeypatch, message, fields):
    result = understand(monkeypatch, message, **fields)
    assert result.kind == "reply" and "Para quando" in result.text


def test_missing_title_becomes_question(monkeypatch):
    result = understand(monkeypatch, "cancela aí", intencao="cancelar", titulo="dentista")
    assert result.kind == "reply" and "Qual compromisso" in result.text
