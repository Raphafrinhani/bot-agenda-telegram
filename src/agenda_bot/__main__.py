"""Diagnóstico offline: python -m agenda_bot."""

import argparse

from pydantic import ValidationError

from agenda_bot.config import Settings


def main(run_bot: bool = False, google_auth: bool = False) -> int:
    try:
        settings = Settings()
    except ValidationError as exc:
        # Não imprimir o erro completo: ele pode conter valores privados.
        fields = sorted({str(error["loc"][0]) for error in exc.errors()})
        print("Configuração inválida. Revise: " + ", ".join(fields))
        return 1
    if google_auth:
        from agenda_bot.google_calendar import CalendarError, authorize_google
        try:
            authorize_google(settings)
        except CalendarError as exc:
            print(str(exc))
            return 1
        print("Autorização Google salva localmente. Ligue o bot e teste /agenda.")
        return 0
    if run_bot:
        from agenda_bot.telegram_bot import run
        return run(settings)
    print("Configuração válida; diagnóstico offline, nenhuma conexão externa iniciada.")
    print(f"Fuso: {settings.timezone}")
    print(f"Duração padrão: {settings.default_duration_minutes} minutos")
    print("Telegram: " + ("configurado" if settings.telegram_bot_token and settings.telegram_user_id else "pendente (etapa 2)"))
    ready = settings.google_calendar_id and settings.google_token_path.is_file()
    print("Google Agenda: " + ("configuração presente (acesso ainda precisa ser testado)" if ready else "pendente; veja docs/setup.md"))
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Assistente pessoal de agenda")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--run", action="store_true", help="Iniciar bot Telegram")
    modes.add_argument("--google-auth", action="store_true", help="Autorizar Google no navegador local")
    args = parser.parse_args()
    raise SystemExit(main(run_bot=args.run, google_auth=args.google_auth))
