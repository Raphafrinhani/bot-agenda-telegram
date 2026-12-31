"""Encontra na agenda o evento citado em uma frase e prepara a mudança."""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from agenda_bot import mutations
from agenda_bot.commands import parse_draft
from agenda_bot.config import Settings
from agenda_bot.google_calendar import CalendarError, list_upcoming
from agenda_bot.interpreter import Interpretation
from agenda_bot.portuguese_time import with_digits
from agenda_bot.storage import Store

SEARCH_DAYS = 60
SEARCH_LIMIT = 100
FILLER = {"o", "a", "os", "as", "um", "uma", "1", "de", "da", "do", "das", "dos", "com", "no", "na",
          "ao", "meu", "minha", "evento", "compromisso"}


def significant(text: str) -> set[str]:
    return set(with_digits(text).split()) - FILLER


def local_start(event: dict, zone: ZoneInfo) -> datetime | None:
    value = event.get("start", {}).get("dateTime")
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(zone) if value else None


def find_event(events: list[dict], request: Interpretation, settings: Settings, store: Store) -> dict:
    zone = ZoneInfo(settings.timezone)
    wanted = significant(request.title)
    found = [event for event in events if wanted and wanted <= significant(str(event.get("summary") or ""))]
    if request.kind == "cancel" and request.day:
        found = [event for event in found if (start := local_start(event, zone)) and start.date() == request.day]
    if not found:
        when = f" em {request.day:%d/%m}" if request.kind == "cancel" and request.day else ""
        raise CalendarError(f"Não encontrei \"{request.title}\"{when} nos próximos {SEARCH_DAYS} dias. Confira em /agenda.")
    if len(found) == 1:
        return found[0]
    lines = [f"Encontrei {len(found)} compromissos com esse nome. Use o ID do certo:"]
    command = "/cancelar {ref}" if request.kind == "cancel" else "/reagendar {ref} | DD/MM/AAAA | HH:MM"
    for event in found[:5]:
        start = local_start(event, zone)
        when = f"{start:%d/%m/%Y %H:%M}" if start else "dia inteiro"
        title = " ".join(str(event.get("summary")).split())[:80]
        lines.append(f"• {when} — {title}\n  " + command.format(ref=store.reference(settings.google_calendar_id, event["id"])))
    raise CalendarError("\n".join(lines))


def prepare_change(settings: Settings, store: Store, source: str, owner: int, request: Interpretation) -> dict:
    """Só prepara: a gravação continua dependendo do botão Confirmar."""
    events = list_upcoming(settings, days=SEARCH_DAYS, limit=SEARCH_LIMIT)
    event = find_event(events, request, settings, store)
    reference = store.reference(settings.google_calendar_id, event["id"])
    if request.kind == "cancel":
        return mutations.prepare(settings, store, source, owner, "delete", None, reference)
    zone = ZoneInfo(settings.timezone)
    start = local_start(event, zone)
    if start is None:
        raise CalendarError("Esse evento é de dia inteiro. Altere direto no Google Agenda.")
    end = datetime.fromisoformat(event["end"]["dateTime"].replace("Z", "+00:00"))
    minutes = request.minutes or int((end - start.astimezone(timezone.utc)).total_seconds() / 60)
    day = request.day or start.date()
    hours, mins = request.time or (start.hour, start.minute)
    try:
        draft = parse_draft(f"{day:%d/%m/%Y} | {hours:02d}:{mins:02d} | {minutes}", settings, title="Evento")
    except ValueError as exc:
        raise CalendarError(str(exc)) from None
    return mutations.prepare(settings, store, source, owner, "move", draft, reference)
