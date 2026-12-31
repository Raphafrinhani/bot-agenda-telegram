"""Datas, horas e durações em português, calculadas por código e não pela IA."""

from datetime import date, timedelta
import re
import unicodedata

WEEKDAYS = {"segunda": 0, "terca": 1, "quarta": 2, "quinta": 3, "sexta": 4, "sabado": 5, "domingo": 6}
MONTHS = {name: number for number, name in enumerate(
    ("janeiro", "fevereiro", "marco", "abril", "maio", "junho", "julho", "agosto",
     "setembro", "outubro", "novembro", "dezembro"), start=1)}
NUMBERS = {"um": 1, "uma": 1, "dois": 2, "duas": 2, "tres": 3, "quatro": 4, "cinco": 5, "seis": 6,
           "sete": 7, "oito": 8, "nove": 9, "dez": 10, "onze": 11, "doze": 12, "quinze": 15,
           "vinte": 20, "trinta": 30, "quarenta": 40, "cinquenta": 50}


class Unclear(ValueError):
    """Pergunta segura para devolver ao usuário."""


def normalize(text: str) -> str:
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return " ".join(re.sub(r"[^\w:/ ]", " ", plain).split())


def with_digits(text: str) -> str:
    return " ".join(str(NUMBERS.get(word, word)) for word in normalize(text).split())


def _date(year: int, month: int, day: int) -> date:
    try:
        return date(year, month, day)
    except ValueError:
        raise Unclear("Essa data não existe. Qual é o dia certo?") from None


def resolve_date(text: str, today: date) -> date:
    value = with_digits(text)
    if "depois de amanha" in value:
        return today + timedelta(days=2)
    if re.search(r"\bamanha\b", value):
        return today + timedelta(days=1)
    if re.search(r"\bhoje\b", value):
        return today
    if match := re.search(r"\b(?:daqui a|em) (\d+) (dias?|semanas?)\b", value):
        return today + timedelta(days=int(match[1]) * (7 if match[2].startswith("semana") else 1))
    if match := re.search(r"\b(\d{1,2})/(\d{1,2})(?:/(\d{4}|\d{2}))?\b", value):
        day, month = int(match[1]), int(match[2])
        if match[3]:
            year = int(match[3])
            return _date(year + 2000 if year < 100 else year, month, day)
        return _next_year_if_past(today, month, day)
    if match := re.search(r"\b(\d{1,2}) de (" + "|".join(MONTHS) + r")(?: de (\d{4}))?\b", value):
        if match[3]:
            return _date(int(match[3]), MONTHS[match[2]], int(match[1]))
        return _next_year_if_past(today, MONTHS[match[2]], int(match[1]))
    for name, weekday in WEEKDAYS.items():
        if re.search(rf"\b{name}\b", value):
            if "semana que vem" in value or "proxima semana" in value:
                return today + timedelta(days=7 - today.weekday() + weekday)
            distance = (weekday - today.weekday()) % 7
            if distance == 0 and not re.search(r"\b(que vem|proxim[ao])\b", value):
                raise Unclear("Hoje já é esse dia da semana. É para hoje ou para a semana que vem?")
            return today + timedelta(days=distance or 7)
    if match := re.search(r"\bdia (\d{1,2})\b", value):
        day = int(match[1])
        if day >= today.day:
            return _date(today.year, today.month, day)
        month = today.month % 12 + 1
        return _date(today.year + (month == 1), month, day)
    raise Unclear("Não entendi o dia. Pode dizer, por exemplo, \"amanhã\", \"quinta\" ou \"15/03\"?")


def _next_year_if_past(today: date, month: int, day: int) -> date:
    found = _date(today.year, month, day)
    return found if found >= today else _date(today.year + 1, month, day)


def resolve_time(text: str) -> tuple[int, int]:
    value = with_digits(text)
    half = 30 if re.search(r"\be meia\b", value) else 0
    if re.search(r"\bmeio dia\b", value):
        return 12, half
    if re.search(r"\bmeia noite\b", value):
        raise Unclear("Meia-noite de qual dia? Envie com data e horário, como 15/03 às 00:00.")
    match = re.search(r"\b(\d{1,2})(?:(?::|h| h | horas? e )(\d{2}))?(?=\D|$)", value)
    if not match:
        raise Unclear("Não entendi o horário. Pode dizer, por exemplo, \"17h\" ou \"9 da manhã\"?")
    hour, minute = int(match[1]), int(match[2] or half)
    if re.search(r"\b(tarde|noite)\b", value):
        hour += 12 if hour < 12 else 0
    elif re.search(r"\b(manha|madrugada)\b", value):
        hour = 0 if hour == 12 else hour
    elif hour < 12 and not re.search(r"\d ?(h|:)", value):
        raise Unclear(f"É às {hour} da manhã ou da tarde/noite?")
    if hour > 23 or minute > 59:
        raise Unclear("Esse horário não existe. Qual é o horário certo?")
    return hour, minute


def resolve_minutes(text: str) -> int:
    value = with_digits(text)
    if re.search(r"\bmeia hora\b", value):
        return 30
    if match := re.search(r"\b(\d+) ?h(\d{2})\b", value):
        return int(match[1]) * 60 + int(match[2])
    total = 0
    for amount, unit in re.findall(r"\b(\d+) ?(dias?|horas?|h|minutos?|min)\b", value):
        total += int(amount) * (1440 if unit.startswith("d") else 60 if unit.startswith("h") else 1)
    if total and re.search(r"\bhoras? e meia\b", value):
        total += 30
    if not total:
        raise Unclear("Não entendi a duração ou a antecedência. Pode dizer em minutos ou horas?")
    return total
