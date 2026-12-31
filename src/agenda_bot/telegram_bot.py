"""Telegram pessoal: autorização antes de qualquer handler."""

import logging
import asyncio

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ChatType
from telegram.error import Conflict, InvalidToken, NetworkError, TelegramError
from telegram.ext import (
    Application, ApplicationHandlerStop, CommandHandler, ContextTypes,
    MessageHandler, TypeHandler, CallbackQueryHandler, filters,
)

from agenda_bot.config import Settings
from agenda_bot.google_calendar import CalendarError, format_events, list_upcoming
from agenda_bot.commands import parse_draft
from agenda_bot.storage import Store
from agenda_bot import mutations
from agenda_bot import reminders
from agenda_bot.event_changes import prepare_change
from agenda_bot.interpreter import InterpreterError, interpret
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

HELP_TEXT = (
    "Comandos disponíveis:\n"
    "/start — iniciar o assistente\n"
    "/help — mostrar esta ajuda\n"
    "/agenda — consultar até 10 eventos nos próximos 7 dias\n\n"
    "Configure e autorize o Google no computador antes de usar /agenda.\n"
    "\n/criar Título | DD/MM/AAAA | HH:MM | duração | lembrete (minutos, opcionais)\n"
    "/reagendar ID | DD/MM/AAAA | HH:MM | duração | lembrete (opcionais)\n"
    "/cancelar ID — cancelar evento no Google, após confirmação\n"
    "/pendentes — recuperar confirmações após reinício\n\n"
    "/lembrar ID | minutos — configurar aviso antes do evento\n"
    "/lembretes — consultar estado dos avisos\n\n"
    "Copie o ID mostrado em /agenda. Sem duração: 60 min (ou padrão configurado).\n"
    "Mantenha o bot ligado para receber avisos.\n"
    "Com a IA local ligada, escreva também:\n"
    "dentista quinta às 17h · passa o dentista para sexta · cancela o dentista."
)


def is_authorized(update: Update, user_id: int) -> bool:
    return bool(
        update.effective_user and update.effective_user.id == user_id
        and update.effective_chat and update.effective_chat.type == ChatType.PRIVATE
    )


async def authorize(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_authorized(update, context.bot_data["owner_id"]):
        raise ApplicationHandlerStop


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message:
        await update.message.reply_text(
            "Olá! Sou seu assistente pessoal de agenda.\n"
            "A conexão com Telegram está funcionando. Use /help para ver os comandos."
        )


async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message:
        await update.message.reply_text(HELP_TEXT)


async def fallback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message:
        # Texto colado como código ou com espaço inicial pode não receber a
        # entidade bot_command do Telegram, exigida por CommandHandler.
        text = (update.message.text or "").strip()
        command = text.split(maxsplit=1)[0].split("@")[0].lower() if text else ""
        if command in ("/criar", "/reagendar", "/cancelar", "/lembrar"):
            await explicit_command(update, context)
            return
        handlers = {"/start": start, "/help": help_command,
                    "/agenda": agenda, "/pendentes": pending_commands, "/lembretes": reminder_list}
        if command in handlers:
            await handlers[command](update, context)
            return
        if text and not text.startswith("/") and context.bot_data["settings"].ai_provider == "ollama":
            await natural_message(update, context)
            return
        await update.message.reply_text("Para agendar use /criar Título | DD/MM/AAAA | HH:MM. Veja /help.")


async def natural_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """A IA só preenche o rascunho; a gravação exige o mesmo botão Confirmar."""
    settings = context.bot_data["settings"]
    keyboard = None
    try:
        understood = await asyncio.to_thread(interpret, update.message.text, settings)
        if understood.kind == "list":
            await agenda(update, context)
            return
        text = understood.text
        if understood.kind != "reply":
            store, owner = Store(settings.database_path), update.effective_user.id
            source = f"{update.effective_chat.id}:{update.message.message_id}"
            if understood.kind == "draft":
                operation = await asyncio.to_thread(mutations.prepare, settings, store, source, owner,
                                                    "create", understood.draft)
            else:
                operation = await asyncio.to_thread(prepare_change, settings, store, source, owner, understood)
            text, keyboard = operation_view(operation, settings.timezone)
    except (CalendarError, InterpreterError) as exc:
        text = str(exc)
    except Exception:
        text = "Não consegui preparar o pedido. Nenhuma alteração foi confirmada."
    await update.message.reply_text(text, reply_markup=keyboard)


async def agenda(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    try:
        settings = context.bot_data["settings"]
        events = await asyncio.to_thread(list_upcoming, settings)
        store = Store(settings.database_path)
        response = format_events(events, settings.timezone)
        if events:
            response += "\n\nIDs para /reagendar ou /cancelar:\n" + "\n".join(
                f"{store.reference(settings.google_calendar_id, event['id'])} — "
                + str(event.get('summary') or 'Sem título')[:80].replace('\n', ' ')
                for event in events
            )
    except CalendarError as exc:
        response = str(exc)
    except Exception:
        response = "Não consegui mostrar a agenda. Tente novamente; detalhes privados foram omitidos."
    await update.message.reply_text(response)


def operation_view(operation: dict, timezone_name: str):
    if operation["status"] == "done":
        return operation["result"], None
    if operation["status"] not in ("pending", "executing"):
        return "Pedido descartado ou expirado. Envie um novo comando corrigido.", None
    payload = operation["payload"]
    zone = ZoneInfo(timezone_name)
    title = str(payload["title"])[:160]
    begin = datetime.fromisoformat(payload["start"]).astimezone(zone)
    end = datetime.fromisoformat(payload["end"]).astimezone(zone)
    action = {"create": "Criar", "move": "Reagendar", "delete": "Cancelar no Google", "reminder": "Configurar lembrete"}[operation["kind"]]
    minutes = payload.get("reminder_minutes")
    reminder_text = f"{minutes} min antes" if minutes is not None else "nenhum"
    if operation["kind"] == "delete":
        reminder_text = "será cancelado, se existente"
    text = (f"{action}: {title}\nInício: {begin:%d/%m/%Y %H:%M}\nFim: {end:%d/%m/%Y %H:%M}\n"
            f"Fuso: {timezone_name}\nLembrete Telegram: {reminder_text}.")
    if minutes is not None and operation["kind"] != "delete":
        text += "\nAviso em: " + (begin - timedelta(minutes=minutes)).strftime("%d/%m/%Y %H:%M")
    if payload.get("default_duration"):
        text += f"\nDuração padrão aplicada: {int((end-begin).total_seconds()/60)} minutos."
    if operation["kind"] == "create":
        text += "\nLembrete Google: nenhum."
    elif operation["kind"] in ("move", "reminder"):
        text += "\nLembretes Google existentes preservados ao reagendar."
    else:
        text += "\nCancelar remove o evento e seus lembretes Google."
    if operation["kind"] == "move":
        original = payload["original"]
        text += "\nHorário anterior: " + format_events([original], timezone_name).split("\n\n", 1)[-1]
    conflict_items = payload.get("conflicts", [])
    if conflict_items:
        text += f"\n⚠️ {len(conflict_items)} conflito(s) na agenda configurada:\n"
        text += "\n".join(str(item["title"]).replace("\n", " ") for item in conflict_items[:5])
    text += "\nSó executarei o pedido após sua confirmação."
    if operation["status"] == "executing":
        text += "\nResultado anterior incerto; confirmar novamente reconcilia a mesma operação."
    confirm_label = "Confirmar mesmo assim" if conflict_items else "Confirmar"
    buttons = [[InlineKeyboardButton(confirm_label, callback_data=f"ok:{operation['id']}")]]
    if operation["status"] == "pending":
        buttons.append([InlineKeyboardButton("Editar pedido", callback_data=f"edit:{operation['id']}"),
                        InlineKeyboardButton("Descartar pedido", callback_data=f"no:{operation['id']}")])
    return text, InlineKeyboardMarkup(buttons)


async def explicit_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message:
        return
    settings = context.bot_data["settings"]
    try:
        parts = update.message.text.strip().split(maxsplit=1)
        command = parts[0].split("@")[0].lower()
        arguments = parts[1] if len(parts) == 2 else ""
        store = Store(settings.database_path)
        source = f"{update.effective_chat.id}:{update.message.message_id}"
        if command == "/criar":
            draft = parse_draft(arguments, settings)
            operation = await asyncio.to_thread(mutations.prepare, settings, store, source,
                                                 update.effective_user.id, "create", draft)
        elif command == "/reagendar":
            ref, separator, rest = arguments.partition("|")
            if not separator:
                raise ValueError("Use /reagendar ID | DD/MM/AAAA | HH:MM | minutos (opcional).")
            draft = parse_draft(rest, settings, title="Evento")
            operation = await asyncio.to_thread(mutations.prepare, settings, store, source,
                                                 update.effective_user.id, "move", draft, ref.strip())
        elif command == "/lembrar":
            parts = [piece.strip() for piece in arguments.split("|")]
            if len(parts) != 2:
                raise ValueError("Use /lembrar ID | minutos de antecedência (1 a 40320).")
            try:
                minutes = int(parts[1])
            except ValueError:
                raise ValueError("Informe a antecedência em minutos inteiros.") from None
            operation = await asyncio.to_thread(mutations.prepare, settings, store, source,
                update.effective_user.id, "reminder", None, parts[0], minutes)
        else:
            if not arguments.strip() or " " in arguments.strip():
                raise ValueError("Use /cancelar ID. Copie o ID mostrado em /agenda.")
            operation = await asyncio.to_thread(mutations.prepare, settings, store, source,
                                                 update.effective_user.id, "delete", None, arguments.strip())
        text, keyboard = operation_view(operation, settings.timezone)
    except (CalendarError, ValueError) as exc:
        # Pydantic ValidationError pode incluir valores: não mostrar texto completo.
        from pydantic import ValidationError
        text = "Dados inválidos: título de 1 a 160 caracteres; lembrete de 1 a 40320 minutos." if isinstance(exc, ValidationError) else str(exc)
        keyboard = None
    except Exception:
        text, keyboard = "Não consegui preparar o pedido. Nenhuma alteração foi confirmada.", None
    await update.message.reply_text(text, reply_markup=keyboard)


async def pending_commands(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    settings = context.bot_data["settings"]
    operations = Store(settings.database_path).unfinished(update.effective_user.id, settings.google_calendar_id)
    if not operations:
        await update.message.reply_text("Nenhum pedido pendente.")
    for operation in operations:
        text, keyboard = operation_view(operation, settings.timezone)
        await update.message.reply_text(text, reply_markup=keyboard)


async def reminder_list(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    settings = context.bot_data["settings"]
    items = Store(settings.database_path).list_reminders(update.effective_user.id, settings.google_calendar_id)
    names = {"pending": "pendente", "sending": "em envio", "sent": "enviado",
             "failed": "falhou", "cancelled": "cancelado", "expired": "expirado"}
    lines = ["Lembretes (até 10):"]
    for item in items:
        due = datetime.fromtimestamp(item["due"], ZoneInfo(settings.timezone))
        lines.append(f"{due:%d/%m/%Y %H:%M} — {item['title'][:160]} — {names[item['status']]}")
    await update.message.reply_text("\n".join(lines) if items else "Nenhum lembrete configurado.")


async def operation_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    settings = context.bot_data["settings"]
    store = Store(settings.database_path)
    action, operation_id = query.data.split(":", 1)
    operation = store.get(operation_id)
    if not operation or operation["owner"] != update.effective_user.id or operation["calendar_id"] != settings.google_calendar_id:
        await query.message.reply_text("Pedido não encontrado para esta conta e agenda.")
        return
    if action == "ok" and operation["status"] == "done":
        await query.message.reply_text(operation["result"])
        return
    result = None
    try:
        if action in ("no", "edit"):
            if operation["status"] != "pending":
                raise CalendarError("Esse pedido já foi confirmado ou precisa de reconciliação. Use /pendentes.")
            store.set_state(operation_id, "discarded")
            text = "Pedido descartado; nenhuma alteração enviada ao Google."
            if action == "edit":
                text += " Envie o comando corrigido; use /help para ver os formatos."
            await query.edit_message_text(text)
        else:
            # Serializar alteração e envio para não enviar aviso enquanto cancelamos/reagendamos.
            lock = context.bot_data.get("reminder_lock", asyncio.Lock())
            async with lock:
                result = await asyncio.to_thread(mutations.confirm, settings, store, operation_id, update.effective_user.id)
            await query.edit_message_text(result)
    except mutations.ReviewAgain:
        text, keyboard = operation_view(store.get(operation_id), settings.timezone)
        await query.edit_message_text(text, reply_markup=keyboard)
    except mutations.StaleOperation as exc:
        store.set_state(operation_id, "discarded")
        await query.message.reply_text(str(exc))
    except CalendarError as exc:
        await query.message.reply_text(str(exc))
    except Exception:
        # Falha ao editar mensagem Telegram não desfaz sucesso confirmado no Google.
        await query.message.reply_text(result if result is not None else
            "Resultado não confirmado. Use /pendentes para recuperar o mesmo pedido.")


async def report_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    # Nunca imprimir a exceção: URLs de requisições podem conter o token.
    if isinstance(context.error, Conflict):
        print("Conflito Telegram: mantenha apenas uma instância do bot aberta.")
    elif isinstance(context.error, NetworkError):
        print("Falha de conexão Telegram. Verifique a internet.")
    else:
        print("Falha ao processar atualização Telegram; nenhum dado privado foi registrado.")


def build_application(settings: Settings) -> Application:
    if not settings.telegram_bot_token or not settings.telegram_user_id:
        raise ValueError("Configure TELEGRAM_BOT_TOKEN e TELEGRAM_USER_ID no .env.")
    application = Application.builder().token(
        settings.telegram_bot_token.get_secret_value()
    ).post_init(reminders.start_worker).post_stop(reminders.stop_worker).build()
    application.bot_data["owner_id"] = settings.telegram_user_id
    application.bot_data["settings"] = settings
    application.bot_data["reminder_lock"] = asyncio.Lock()
    application.add_handler(TypeHandler(Update, authorize), group=-1)
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(CommandHandler("agenda", agenda))
    application.add_handler(CommandHandler(["criar", "reagendar", "cancelar", "lembrar"], explicit_command))
    application.add_handler(CommandHandler("pendentes", pending_commands))
    application.add_handler(CommandHandler("lembretes", reminder_list))
    application.add_handler(CallbackQueryHandler(operation_callback, pattern=r"^(ok|no|edit):[0-9a-f]{32}$"))
    application.add_handler(MessageHandler(filters.ALL, fallback))
    application.add_error_handler(report_error)
    return application


def run(settings: Settings) -> int:
    # Etapa inicial usa apenas mensagens sanitizadas, sem logs das bibliotecas.
    logging.disable(logging.CRITICAL)
    try:
        application = build_application(settings)
        print("Iniciando Telegram. Teste /start e /help no seu bot. Ctrl+C encerra.")
        application.run_polling(allowed_updates=["message", "callback_query"], drop_pending_updates=False)
    except ValueError:
        print("Configure TELEGRAM_BOT_TOKEN e TELEGRAM_USER_ID válidos no .env.")
        return 1
    except InvalidToken:
        print("Token recusado pelo Telegram. Revise o token local no .env.")
        return 1
    except TelegramError:
        print("Não foi possível iniciar o Telegram. Verifique internet e configuração local.")
        return 1
    except Exception:
        print("Falha ao iniciar o bot; detalhes privados foram omitidos.")
        return 1
    return 0
