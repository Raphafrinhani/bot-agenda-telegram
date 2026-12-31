"""OAuth local e consultas de leitura no Google Calendar."""

from datetime import date, datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
from zoneinfo import ZoneInfo
from threading import RLock

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError

from agenda_bot.config import Settings

SCOPES = ["https://www.googleapis.com/auth/calendar.events.owned"]
TOKEN_LOCK = RLock()


class CalendarError(Exception):
    """Mensagem segura para exibir ao usuário, sem detalhes da requisição."""


def save_credentials(path: Path, credentials: Credentials) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    try:
        temporary.write_text(credentials.to_json(), encoding="utf-8")
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def load_credentials(settings: Settings) -> Credentials:
    with TOKEN_LOCK:
        return _load_credentials(settings)


def _load_credentials(settings: Settings) -> Credentials:
    path = settings.google_token_path
    if not path.is_file():
        raise CalendarError("Google não autorizado. No computador, execute --google-auth.")
    try:
        # Verificar os escopos salvos antes de atribuir os escopos solicitados.
        data = json.loads(path.read_text(encoding="utf-8"))
        if not set(SCOPES).issubset(set(data.get("scopes", []))):
            raise CalendarError("Permissão Google mudou. Autorize novamente com --google-auth.")
        credentials = Credentials.from_authorized_user_info(data, SCOPES)
        if not credentials.valid:
            if not credentials.refresh_token:
                raise CalendarError("Autorize novamente o Google com --google-auth.")
            credentials.refresh(Request())
            save_credentials(path, credentials)
        return credentials
    except CalendarError:
        raise
    except Exception:
        raise CalendarError("Falha na autorização Google. Execute --google-auth novamente; verifique a internet.") from None


def authorize_google(settings: Settings) -> None:
    if not settings.google_calendar_id or settings.google_calendar_id == "primary":
        raise CalendarError("Configure GOOGLE_CALENDAR_ID com o ID de uma agenda de teste separada.")
    if not settings.google_credentials_path.is_file():
        raise CalendarError("Salve o JSON OAuth Desktop em private/credentials.json (ou no caminho configurado).")
    logging.disable(logging.CRITICAL)
    try:
        flow = InstalledAppFlow.from_client_secrets_file(
            str(settings.google_credentials_path), SCOPES,
        )
        credentials = flow.run_local_server(
            host="localhost", port=0, timeout_seconds=180,
            authorization_prompt_message="Abra o navegador para autorizar eventos nas suas agendas.",
            success_message="Autorização recebida. Pode fechar esta janela e voltar ao terminal.",
            access_type="offline", prompt="consent",
        )
        if not credentials or not credentials.has_scopes(SCOPES) or not credentials.refresh_token:
            raise CalendarError("Autorização incompleta. Execute --google-auth e permita acesso aos eventos.")
        save_credentials(settings.google_token_path, credentials)
    except CalendarError:
        raise
    except Exception:
        raise CalendarError("Não foi possível autorizar o Google. Verifique cliente Desktop, usuário de teste e internet.") from None


def list_upcoming(settings: Settings, *, now: datetime | None = None, days: int = 7, limit: int = 10) -> list[dict]:
    if not settings.google_calendar_id or settings.google_calendar_id == "primary":
        raise CalendarError("Configure GOOGLE_CALENDAR_ID com o ID da agenda de teste, sem usar primary.")
    credentials = load_credentials(settings)
    instant = now or datetime.now(timezone.utc)
    if instant.tzinfo is None:
        raise CalendarError("A consulta exige horário com fuso definido.")
    try:
        service = build("calendar", "v3", credentials=credentials, cache_discovery=False)
        try:
            result = service.events().list(
                calendarId=settings.google_calendar_id,
                timeMin=instant.isoformat(), timeMax=(instant + timedelta(days=days)).isoformat(),
                maxResults=limit, singleEvents=True, orderBy="startTime",
                showDeleted=False, timeZone=settings.timezone,
            ).execute(num_retries=2)
            return result.get("items", [])
        finally:
            service.close()
    except HttpError as exc:
        status = exc.resp.status
        if status in (403, 404):
            raise CalendarError("Não consegui acessar essa agenda. Verifique ID, propriedade da agenda e API habilitada.") from None
        if status == 401:
            raise CalendarError("Autorização Google recusada. Execute --google-auth novamente.") from None
        raise CalendarError("Google indisponível. Tente consultar novamente mais tarde.") from None
    except CalendarError:
        raise
    except Exception:
        raise CalendarError("Falha ao consultar o Google. Verifique a conexão e tente novamente.") from None


def format_events(events: list[dict], timezone_name: str) -> str:
    if not events:
        return "Nenhum evento nos próximos 7 dias na agenda configurada."
    zone = ZoneInfo(timezone_name)
    lines = [f"Próximos eventos (7 dias, até 10; fuso {timezone_name}):"]
    for event in events[:10]:
        title = " ".join(str(event.get("summary") or "Sem título").split())[:160]
        start, end = event.get("start", {}), event.get("end", {})
        if "date" in start:
            first = date.fromisoformat(start["date"])
            last = date.fromisoformat(end["date"]) - timedelta(days=1)
            when = first.strftime("%d/%m/%Y")
            if last != first:
                when += " a " + last.strftime("%d/%m/%Y")
            when += " — dia inteiro"
        else:
            begin = datetime.fromisoformat(start["dateTime"].replace("Z", "+00:00"))
            finish = datetime.fromisoformat(end["dateTime"].replace("Z", "+00:00"))
            if begin.tzinfo is None or finish.tzinfo is None:
                raise CalendarError("Google retornou horário sem fuso. Não foi possível mostrar a agenda.")
            when = begin.astimezone(zone).strftime("%d/%m/%Y %H:%M")
            when += " até " + finish.astimezone(zone).strftime("%d/%m/%Y %H:%M")
        lines.append(f"• {when}\n  {title}")
    return "\n\n".join(lines)
