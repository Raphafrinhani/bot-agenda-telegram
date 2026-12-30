"""Operações confirmadas, com recuperação após resposta Google perdida."""

from contextlib import contextmanager
from datetime import datetime
import time

from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from google_auth_httplib2 import AuthorizedHttp
from httplib2 import Http

from agenda_bot.config import Settings
from agenda_bot.google_calendar import CalendarError, load_credentials
from agenda_bot.storage import Store


class StaleOperation(CalendarError):
    pass


class ReviewAgain(CalendarError):
    pass


@contextmanager
def client(settings: Settings):
    if not settings.google_calendar_id or settings.google_calendar_id == "primary":
        raise CalendarError("Configure o ID de uma agenda de teste separada no .env.")
    service = build("calendar", "v3", http=AuthorizedHttp(load_credentials(settings), http=Http(timeout=20)), cache_discovery=False)
    try:
        yield service
    except HttpError as exc:
        if exc.resp.status == 412:
            raise StaleOperation("O evento mudou no Google. Consulte /agenda e faça um novo pedido.") from None
        if exc.resp.status in (401, 403):
            raise CalendarError("Google recusou o acesso. Renove a autorização com --google-auth.") from None
        raise CalendarError("Não consegui confirmar a operação no Google. Use o mesmo botão para tentar novamente.") from None
    except CalendarError:
        raise
    except Exception:
        raise CalendarError("Resposta Google não confirmada. Use o mesmo botão ou /pendentes; não refaça o pedido.") from None
    finally:
        service.close()


def get_event(service, calendar_id: str, event_id: str):
    try:
        event = service.events().get(calendarId=calendar_id, eventId=event_id).execute(num_retries=2)
        return None if event.get("status") == "cancelled" else event
    except HttpError as exc:
        if exc.resp.status in (404, 410):
            return None
        raise


def editable(event: dict) -> None:
    if (event.get("recurrence") or event.get("recurringEventId") or event.get("attendees")
            or event.get("eventType", "default") != "default" or "dateTime" not in event.get("start", {})):
        raise CalendarError("Nesta etapa, altere apenas eventos comuns com horário, sem convidados ou recorrência.")
    if not event.get("etag"):
        raise CalendarError("Google não retornou a versão do evento. Tente consultar novamente.")


def conflicts(service, calendar_id: str, payload: dict, excluded: str):
    found = []
    page = None
    while True:
        response = service.events().list(
            calendarId=calendar_id, timeMin=payload["start"], timeMax=payload["end"],
            singleEvents=True, showDeleted=False, maxResults=2500, pageToken=page,
        ).execute(num_retries=2)
        for event in response.get("items", []):
            if event["id"] != excluded and event.get("transparency") != "transparent":
                found.append({"id": event["id"], "etag": event.get("etag"),
                              "title": str(event.get("summary", "Sem título"))[:100]})
        page = response.get("nextPageToken")
        if not page:
            return sorted(found, key=lambda event: event["id"])


def prepare(settings: Settings, store: Store, source: str, owner: int, kind: str, draft=None, ref=None, reminder_minutes=None):
    calendar_id = settings.google_calendar_id
    previous = store.by_source(source, owner, calendar_id)
    if previous:
        return previous
    payload = draft.model_dump(mode="json") if draft else {}
    with client(settings) as service:
        if kind != "create":
            event_id = store.event_id(calendar_id, ref)
            event = get_event(service, calendar_id, event_id)
            if not event:
                raise CalendarError("Evento não encontrado no Google. Consulte /agenda novamente.")
            editable(event)
            payload.update(event_id=event_id, etag=event["etag"], original=event)
            payload["title"] = str(event.get("summary") or "Sem título")[:160]
            saved_reminder = store.reminder(owner, calendar_id, event_id)
            if kind == "move" and payload.get("reminder_minutes") is None and saved_reminder and saved_reminder["status"] != "cancelled":
                payload["reminder_minutes"] = saved_reminder["minutes"]
            if kind in ("delete", "reminder"):
                payload.update(title=event.get("summary", "Sem título"),
                               start=event["start"]["dateTime"], end=event["end"]["dateTime"])
            if kind == "reminder":
                if reminder_minutes is None or not 1 <= reminder_minutes <= 40320:
                    raise CalendarError("Use antecedência de 1 a 40320 minutos.")
                payload["reminder_minutes"] = reminder_minutes
        if payload.get("reminder_minutes") is not None and kind != "delete":
            if datetime.fromisoformat(payload["start"]).timestamp() - payload["reminder_minutes"]*60 <= time.time():
                raise CalendarError("O horário do lembrete já passou. Escolha menor antecedência ou outro horário.")
        payload["conflicts"] = [] if kind in ("delete", "reminder") else conflicts(
            service, calendar_id, payload, payload.get("event_id", ""))
    return store.prepare(source, owner, calendar_id, kind, payload)


def confirm(settings: Settings, store: Store, operation_id: str, owner: int) -> str:
    operation = store.get(operation_id)
    if not operation or operation["owner"] != owner or operation["calendar_id"] != settings.google_calendar_id:
        raise CalendarError("Operação não encontrada para esta conta e agenda.")
    if operation["status"] == "done":
        return operation["result"]
    if operation["status"] not in ("pending", "executing"):
        raise CalendarError("Pedido descartado ou expirado. Faça um novo pedido.")
    if operation["status"] == "pending" and time.time() - operation["created"] > 900:
        store.set_state(operation_id, "expired")
        raise CalendarError("Confirmação expirou após 15 minutos. Faça um novo pedido.")
    payload, kind = operation["payload"], operation["kind"]
    calendar_id = operation["calendar_id"]
    event_id = payload.get("event_id", operation_id)
    with client(settings) as service:
        current = get_event(service, calendar_id, event_id)
        marker = (current or {}).get("extendedProperties", {}).get("private", {}).get("agenda_operation")
        recovered = current is not None and marker == operation_id
        deleted = kind == "delete" and current is None and operation["status"] == "executing"
        if not recovered and not deleted:
            if kind == "create" and current:
                raise StaleOperation("O ID do evento já existe com outra operação; pedido não executado.")
            if kind != "create" and (not current or current.get("etag") != payload["etag"]):
                store.set_state(operation_id, "discarded")
                raise StaleOperation("O evento mudou no Google. Consulte /agenda e faça um novo pedido.")
            if kind not in ("delete", "reminder"):
                begin = datetime.fromisoformat(payload["start"])
                if begin.timestamp() <= time.time():
                    raise CalendarError("O horário passou. Descarte esse pedido e escolha outro horário.")
                new_conflicts = conflicts(service, calendar_id, payload, event_id)
                if new_conflicts != payload["conflicts"]:
                    payload["conflicts"] = new_conflicts
                    store.set_state(operation_id, "pending", payload=payload)
                    raise ReviewAgain("Os conflitos mudaram. Revise o resumo e confirme novamente.")
            store.set_state(operation_id, "executing")
            if kind == "reminder":
                if datetime.fromisoformat(payload["start"]).timestamp() - payload["reminder_minutes"]*60 <= time.time():
                    store.set_state(operation_id, "pending")
                    raise CalendarError("O horário do lembrete passou antes da confirmação. Faça um novo pedido.")
            elif kind == "delete":
                request = service.events().delete(calendarId=calendar_id, eventId=event_id, sendUpdates="none")
                request.headers["If-Match"] = payload["etag"]
                request.execute(num_retries=0)
            else:
                body = {"start": {"dateTime": payload["start"], "timeZone": settings.timezone},
                        "end": {"dateTime": payload["end"], "timeZone": settings.timezone}}
                private = dict((current or {}).get("extendedProperties", {}).get("private", {}))
                private["agenda_operation"] = operation_id
                body["extendedProperties"] = {"private": private}
                if kind == "create":
                    body.update(id=event_id, summary=payload["title"], reminders={"useDefault": False})
                    request = service.events().insert(calendarId=calendar_id, body=body, sendUpdates="none")
                else:
                    request = service.events().patch(calendarId=calendar_id, eventId=event_id, body=body, sendUpdates="none")
                    request.headers["If-Match"] = payload["etag"]
                try:
                    response = request.execute(num_retries=0)
                except HttpError as exc:
                    if kind != "create" or exc.resp.status != 409:
                        raise
                    response = get_event(service, calendar_id, event_id)
                if (not response or response.get("id") != event_id
                        or response.get("extendedProperties", {}).get("private", {}).get("agenda_operation") != operation_id):
                    raise CalendarError("Resultado Google ainda não reconciliado. Confirme pelo mesmo botão novamente.")
        ref = store.reference(calendar_id, event_id)
        verb = {"create": "criado", "move": "reagendado", "delete": "cancelado", "reminder": "consultado"}[kind]
        result = f"Google confirmou: compromisso {verb}. ID: {ref}."
        if kind == "delete":
            result += "\nLembrete Telegram cancelado, se existente."
        elif payload.get("reminder_minutes") is not None:
            result += f"\nLembrete Telegram: {payload['reminder_minutes']} min antes. Mantenha o bot ligado."
        else:
            result += "\nSem lembrete Telegram. Use /lembrar ID | minutos para configurar."
        store.complete_operation(operation, event_id, result)
        return result
