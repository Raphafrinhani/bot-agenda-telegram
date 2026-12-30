"""Trabalhador persistente de lembretes, no mesmo processo do bot."""

import asyncio
from contextlib import suppress
from datetime import datetime, timedelta
import time
from zoneinfo import ZoneInfo

from telegram.error import BadRequest, Forbidden, RetryAfter

from agenda_bot import mutations
from agenda_bot.storage import Store

MAX_ATTEMPTS = 3
LATE_GRACE_SECONDS = 15 * 60


def current_event(settings, event_id):
    with mutations.client(settings) as service:
        return mutations.get_event(service, settings.google_calendar_id, event_id)


async def process_due(bot, settings, store: Store, *, now: float | None = None):
    instant = time.time() if now is None else now
    for reminder in store.due_reminders(settings.telegram_user_id, settings.google_calendar_id, instant):
        if reminder["attempts"] >= MAX_ATTEMPTS:
            store.reminder_state(reminder, "failed")
            continue
        if not store.claim_reminder(reminder, instant):
            continue
        try:
            # Google é a fonte principal: verificar ausência/horário antes de enviar.
            event = await asyncio.to_thread(current_event, settings, reminder["event_id"])
            if not event or event.get("status") == "cancelled":
                store.reminder_state(reminder, "cancelled")
                continue
            if event.get("recurringEventId") or "dateTime" not in event.get("start", {}):
                store.reminder_state(reminder, "cancelled")
                continue
            start = datetime.fromisoformat(event["start"]["dateTime"].replace("Z", "+00:00"))
            if start.tzinfo is None:
                raise ValueError("Horário sem fuso")
            title = " ".join(str(event.get("summary") or "Sem título").split())[:160]
            if start.timestamp() != reminder["start"]:
                store.reschedule_reminder(reminder, title, start.timestamp())
                continue
            check_time = time.time() if now is None else now
            if check_time >= reminder["start"] or check_time - reminder["due"] > LATE_GRACE_SECONDS:
                store.reminder_state(reminder, "expired")
                continue
            local_start = start.astimezone(ZoneInfo(settings.timezone))
            message = f"⏰ Lembrete: {title}\nInício: {local_start:%d/%m/%Y %H:%M}\nFuso: {settings.timezone}"
            if check_time - reminder["due"] > 30:
                message += "\nEste aviso está atrasado."
            await bot.send_message(chat_id=reminder["owner"], text=message)
            store.reminder_state(reminder, "sent")
        except (Forbidden, BadRequest):
            store.reminder_state(reminder, "failed")
        except Exception as exc:
            attempts = reminder["attempts"] + 1
            delay = 30 * attempts
            if isinstance(exc, RetryAfter):
                retry_after = exc.retry_after
                delay = retry_after.total_seconds() if isinstance(retry_after, timedelta) else retry_after
            retry_time = (time.time() if now is None else now) + delay
            store.reminder_state(reminder, "failed" if attempts >= MAX_ATTEMPTS else "pending", retry_time)
            print("Falha na verificação ou envio de lembrete; estado salvo sem dados privados.")


async def worker(application):
    settings = application.bot_data["settings"]
    store = None
    while True:
        try:
            store = store or Store(settings.database_path)
            async with application.bot_data["reminder_lock"]:
                await process_due(application.bot, settings, store)
        except asyncio.CancelledError:
            raise
        except Exception:
            print("Falha no ciclo de lembretes; nova verificação em 10 segundos.")
        await asyncio.sleep(10)


async def start_worker(application):
    application.bot_data["reminder_task"] = asyncio.create_task(worker(application))


async def stop_worker(application):
    task = application.bot_data.get("reminder_task")
    if task:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
