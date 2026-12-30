import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from telegram import Update
from telegram.ext import ApplicationHandlerStop

from agenda_bot.config import Settings
from agenda_bot.telegram_bot import authorize, build_application, help_command, start, report_error
from agenda_bot import telegram_bot


def update(user_id=123, chat_type="private"):
    return SimpleNamespace(
        effective_user=SimpleNamespace(id=user_id),
        effective_chat=SimpleNamespace(type=chat_type),
        message=SimpleNamespace(reply_text=AsyncMock()),
    )


@pytest.mark.parametrize("item", [update(456), update(chat_type="group"),
    SimpleNamespace(effective_user=None, effective_chat=None)])
def test_unauthorized_updates_stop_before_commands(item):
    context = SimpleNamespace(bot_data={"owner_id": 123})
    with pytest.raises(ApplicationHandlerStop):
        asyncio.run(authorize(item, context))


def test_owner_can_pass_guard():
    asyncio.run(authorize(update(), SimpleNamespace(bot_data={"owner_id": 123})))


@pytest.mark.parametrize("handler", [start, help_command])
def test_commands_reply(handler):
    item = update()
    asyncio.run(handler(item, None))
    item.message.reply_text.assert_awaited_once()


def test_missing_credentials_block_startup():
    settings = Settings(_env_file=None, telegram_bot_token=None, telegram_user_id=None)
    with pytest.raises(ValueError):
        build_application(settings)


def test_guard_is_registered_before_command_handlers():
    settings = Settings(_env_file=None, telegram_bot_token="123:fake-token", telegram_user_id=123)
    app = build_application(settings)
    assert app.handlers[-1][0].callback is authorize
    assert len(app.handlers[0]) == 8


def test_errors_do_not_reveal_exception(capsys):
    asyncio.run(report_error(None, SimpleNamespace(error=RuntimeError("secret-token"))))
    assert "secret-token" not in capsys.readouterr().out


@pytest.mark.parametrize("text", [
    "/reagendar abc | 07/10/2099 | 18:00 | 60",
    "  /reagendar abc | 07/10/2099 | 18:00 | 60  ",
    "/reagendar", "/CRIAR Teste | 07/10/2099 | 18:00",
])
def test_pasted_commands_without_entities_are_dispatched(monkeypatch, text):
    handler = AsyncMock()
    monkeypatch.setattr(telegram_bot, "explicit_command", handler)
    item = update()
    item.message.text = text
    asyncio.run(telegram_bot.fallback(item, None))
    handler.assert_awaited_once_with(item, None)
    item.message.reply_text.assert_not_awaited()


@pytest.mark.parametrize("command,handler_name", [
    ("/agenda", "agenda"), ("/start", "start"),
    ("/help", "help_command"), ("/pendentes", "pending_commands"),
])
def test_other_pasted_commands_are_dispatched(monkeypatch, command, handler_name):
    handler = AsyncMock()
    monkeypatch.setattr(telegram_bot, handler_name, handler)
    item = update()
    item.message.text = "  " + command + "  "
    asyncio.run(telegram_bot.fallback(item, None))
    handler.assert_awaited_once_with(item, None)
    item.message.reply_text.assert_not_awaited()
