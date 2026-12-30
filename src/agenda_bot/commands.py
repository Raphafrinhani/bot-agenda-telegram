"""Comandos explícitos: nenhum horário é inferido por IA."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from pydantic import BaseModel, Field, model_validator

from agenda_bot.config import Settings


class EventDraft(BaseModel):
    title: str = Field(min_length=1, max_length=160)
    start: datetime
    end: datetime
    default_duration: bool = False
    reminder_minutes: int | None = Field(default=None, ge=1, le=40320)

    @model_validator(mode="after")
    def valid_times(self):
        if self.start.tzinfo is None or self.end.tzinfo is None or self.end <= self.start:
            raise ValueError("Início/fim devem ter fuso e duração positiva.")
        return self


def parse_draft(text: str, settings: Settings, *, title: str | None = None,
                now: datetime | None = None) -> EventDraft:
    pieces = [part.strip() for part in text.split("|")]
    if title is None:
        if len(pieces) not in (3, 4, 5):
            raise ValueError("Use /criar Título | DD/MM/AAAA | HH:MM | duração | antecedência do lembrete (últimos opcionais).")
        title, *pieces = pieces
    elif len(pieces) not in (2, 3, 4):
        raise ValueError("Use /reagendar ID | DD/MM/AAAA | HH:MM | duração em minutos (opcional).")
    zone = ZoneInfo(settings.timezone)
    try:
        begin = datetime.strptime(pieces[0] + " " + pieces[1], "%d/%m/%Y %H:%M").replace(tzinfo=zone)
        duration = int(pieces[2]) if len(pieces) >= 3 else settings.default_duration_minutes
        reminder = int(pieces[3]) if len(pieces) == 4 else None
        if duration <= 0 or duration > 10080:
            raise ValueError
    except (ValueError, OverflowError):
        raise ValueError("Informe data válida DD/MM/AAAA, horário HH:MM e duração de 1 a 10080 minutos.") from None
    if begin <= (now or datetime.now(zone)):
        raise ValueError("Escolha uma data e um horário no futuro.")
    # Rejeitar horários locais inexistentes/ambíguos em fusos com mudança de offset.
    from datetime import timezone
    if begin.astimezone(timezone.utc).astimezone(zone).replace(tzinfo=None) != begin.replace(tzinfo=None):
        raise ValueError("Esse horário não existe no fuso configurado. Escolha outro horário.")
    if begin.utcoffset() != begin.replace(fold=1).utcoffset():
        raise ValueError("Esse horário é ambíguo no fuso configurado. Escolha outro horário.")
    return EventDraft(title=title, start=begin, end=begin + timedelta(minutes=duration),
                      default_duration=len(pieces) == 2, reminder_minutes=reminder)
