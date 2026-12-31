# Configuração

Use uma **agenda de teste**, não a principal. O bot recusa o ID `primary`.

## Telegram

1. Crie um bot com o `@BotFather` e copie o token.
2. Descubra o seu ID numérico do Telegram.
3. Copie `.env.example` para `.env` e preencha `TELEGRAM_BOT_TOKEN` e `TELEGRAM_USER_ID`.

## Google Agenda

1. Crie uma agenda nova e copie o ID dela para `GOOGLE_CALENDAR_ID`.
2. No Google Cloud Console, crie um projeto e ative a **Google Calendar API**.
3. Configure o consentimento OAuth em modo de teste, com o seu e-mail como usuário de teste e o escopo `https://www.googleapis.com/auth/calendar.events.owned`.
4. Crie um cliente OAuth do tipo **Desktop** e salve o JSON em `private/credentials.json`.

## Autorizar e ligar

```powershell
.\.venv\Scripts\python.exe -m agenda_bot --google-auth
.\.venv\Scripts\python.exe -m agenda_bot --run
```

Com o app em modo de teste, a autorização do Google vence em 7 dias; repita `--google-auth`. O processo precisa ficar aberto para enviar lembretes.

## Linguagem natural (opcional)

1. Instale o [Ollama](https://ollama.com) e baixe o modelo: `ollama pull qwen3.5:4b`.
2. No `.env`, use `AI_PROVIDER=ollama`.

As mensagens vão para o endereço em `OLLAMA_URL`. O padrão é o próprio computador.

`.env`, `private/` e `data/` estão no `.gitignore`. Nunca os publique.
