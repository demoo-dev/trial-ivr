"""TTS Script Builder conversation flows (Super_Admin only).

Provides ConversationHandler factories for:
- TTS Script Builder   (``build_tts_builder_handler``)
- TTS Template Select  (``build_tts_template_handler``)
- TTS Save Template    (``build_tts_save_template_handler``)
- TTS Library Manage   (``build_tts_library_handler``)
- TTS Default Voice    (``build_tts_default_voice_handler``)

Each flow follows the same patterns established in *self_service_flows.py*:
1. Entry: Super_Admin presses the corresponding TTS button
2. Access check: verify Super_Admin status
3. Prompt: bot shows inline-keyboard options or text input
4. Validate / generate via TTSScriptBuilder
5. Confirm: success message with back button

Requirements: 11.1, 12.1, 12.2, 12.3, 13.1, 13.2, 13.3, 13.4,
              14.1, 14.2, 14.3, 14.4, 14.5
"""

from __future__ import annotations

import io
import logging
import re

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    CallbackQueryHandler,
    ConversationHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from bot.database import get_session
from bot.models import TTSAudioFile
from bot.tts.script_builder import TTSBackend, TTSConfig

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Markdown escape helper
# ---------------------------------------------------------------------------

def _md_escape(text: str) -> str:
    """Escape Markdown V1 special characters in user-provided text.

    Prevents underscores, asterisks, backticks, and brackets in user
    content from breaking Telegram's Markdown parser.
    """
    for ch in ("_", "*", "`", "["):
        text = text.replace(ch, f"\\{ch}")
    return text


# ---------------------------------------------------------------------------
# Shared keyboard helpers
# ---------------------------------------------------------------------------

_BACK_TO_TTS_KEYBOARD = InlineKeyboardMarkup([
    [InlineKeyboardButton("🔙 Back to TTS Menu", callback_data="admin:tts_menu")],
])

_CANCEL_KEYBOARD = InlineKeyboardMarkup([
    [InlineKeyboardButton("❌ Cancel", callback_data="ttsflow:cancel")],
])


# ---------------------------------------------------------------------------
# Helper: super-admin check
# ---------------------------------------------------------------------------

def _is_super_admin(user_id: int, context) -> bool:
    """Return ``True`` if *user_id* matches the configured Super_Admin."""
    super_admin_id = context.bot_data.get("SUPER_ADMIN_ID", 0)
    return user_id == super_admin_id


def _restriction_message() -> str:
    return "🔒 This feature is restricted to administrators."


def _get_tts_builder(context):
    """Retrieve the TTSScriptBuilder from bot_data."""
    return context.bot_data.get("tts_builder")


# ---------------------------------------------------------------------------
# Shared fallback / timeout handlers
# ---------------------------------------------------------------------------

async def _ttsflow_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle the Cancel button — return to TTS menu."""
    query = update.callback_query
    await query.answer()
    for key in list(context.user_data.keys()):
        if key.startswith("ttsflow_"):
            context.user_data.pop(key, None)
    await query.edit_message_text(
        "❌ Cancelled. No changes were made.",
        reply_markup=_BACK_TO_TTS_KEYBOARD,
    )
    return ConversationHandler.END


async def _ttsflow_timeout(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle conversation timeout for TTS flows."""
    for key in list(context.user_data.keys()):
        if key.startswith("ttsflow_"):
            context.user_data.pop(key, None)
    context.user_data.pop("flow_state", None)
    if update and update.effective_user:
        await context.bot.send_message(
            chat_id=update.effective_user.id,
            text="⏰ TTS flow timed out due to inactivity.",
            reply_markup=_BACK_TO_TTS_KEYBOARD,
        )
    return ConversationHandler.END


# ===================================================================
# Backend / voice / language keyboard builders
# ===================================================================

_BACKEND_KEYBOARD = InlineKeyboardMarkup([
    [
        InlineKeyboardButton("🖥️ Piper (Local)", callback_data="ttsflow:backend:piper"),
    ],
    [
        InlineKeyboardButton("☁️ Google Cloud", callback_data="ttsflow:backend:google"),
        InlineKeyboardButton("☁️ Amazon Polly", callback_data="ttsflow:backend:polly"),
    ],
    [InlineKeyboardButton("❌ Cancel", callback_data="ttsflow:cancel")],
])


def _build_voice_keyboard(voices: list) -> InlineKeyboardMarkup:
    """Build an inline keyboard from a list of voice dicts."""
    buttons = [
        [InlineKeyboardButton(
            f"🗣️ {v['name']}",
            callback_data=f"ttsflow:voice:{v['voice_id']}:{v['language']}",
        )]
        for v in voices
    ]
    buttons.append([InlineKeyboardButton("❌ Cancel", callback_data="ttsflow:cancel")])
    return InlineKeyboardMarkup(buttons)


# ===================================================================
# 1. TTS Script Builder flow
#    text input → voice/language → generate → preview → approve/reject → deploy
# ===================================================================

_TB_TEXT = 0
_TB_BACKEND = 1
_TB_VOICE = 2
_TB_GENERATE = 3
_TB_APPROVE = 4


async def _tts_builder_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point — verify Super_Admin and prompt for text input."""
    query = update.callback_query
    await query.answer()

    if not _is_super_admin(update.effective_user.id, context):
        await query.edit_message_text(
            _restriction_message(),
            reply_markup=_BACK_TO_TTS_KEYBOARD,
        )
        return ConversationHandler.END

    context.user_data["ttsflow_builder"] = {}

    # Check for stored default voice/language
    default_info = ""
    default_voice = context.bot_data.get("tts_default_voice")
    default_lang = context.bot_data.get("tts_default_language")
    if default_voice and default_lang:
        default_info = f"\n\n💡 Default voice: `{default_voice}` ({default_lang})"

    await query.edit_message_text(
        "🎙️ *TTS Script Builder*\n\n"
        "Enter the text you want to convert to speech.\n"
        "This will be used as an IVR audio prompt."
        f"{default_info}",
        parse_mode="Markdown",
        reply_markup=_CANCEL_KEYBOARD,
    )
    return _TB_TEXT


async def _tts_builder_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Store text input and prompt for backend selection."""
    text = update.message.text.strip()

    if not text:
        await update.message.reply_text(
            "❌ Text cannot be empty. Please enter the script text:",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _TB_TEXT

    if len(text) > 5000:
        await update.message.reply_text(
            f"❌ Text too long ({len(text)} chars, max 5000).\n"
            "Please shorten the text:",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _TB_TEXT

    context.user_data.setdefault("ttsflow_builder", {})["text"] = text

    await update.message.reply_text(
        f"✅ Text received ({len(text)} chars).\n\n"
        "Select the TTS engine backend:",
        reply_markup=_BACKEND_KEYBOARD,
    )
    return _TB_BACKEND


async def _tts_builder_backend(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle backend selection and show available voices."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":")
    if len(parts) < 3:
        return _TB_BACKEND

    backend_str = parts[2]
    try:
        backend = TTSBackend(backend_str)
    except ValueError:
        await query.edit_message_text(
            "❌ Invalid backend. Please select one:",
            reply_markup=_BACKEND_KEYBOARD,
        )
        return _TB_BACKEND

    context.user_data.setdefault("ttsflow_builder", {})["backend"] = backend_str

    tts_builder = _get_tts_builder(context)
    if tts_builder is None:
        await query.edit_message_text(
            "❌ TTS Script Builder is not configured.",
            reply_markup=_BACK_TO_TTS_KEYBOARD,
        )
        return ConversationHandler.END

    voices = tts_builder.get_available_voices(backend)
    if not voices:
        await query.edit_message_text(
            f"❌ No voices available for {backend.value} backend.",
            reply_markup=_BACKEND_KEYBOARD,
        )
        return _TB_BACKEND

    await query.edit_message_text(
        f"✅ Backend: *{_md_escape(backend.value)}*\n\n"
        "Select a voice:",
        parse_mode="Markdown",
        reply_markup=_build_voice_keyboard(voices),
    )
    return _TB_VOICE


async def _tts_builder_voice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle voice selection and generate audio."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":")
    if len(parts) < 4:
        return _TB_VOICE

    voice_id = parts[2]
    language = parts[3]

    data = context.user_data.setdefault("ttsflow_builder", {})
    data["voice"] = voice_id
    data["language"] = language

    await query.edit_message_text(
        f"✅ Voice: `{voice_id}` ({_md_escape(language)})\n\n"
        "⏳ Generating audio... Please wait.",
        parse_mode="Markdown",
    )

    tts_builder = _get_tts_builder(context)
    if tts_builder is None:
        await query.edit_message_text(
            "❌ TTS Script Builder is not configured.",
            reply_markup=_BACK_TO_TTS_KEYBOARD,
        )
        return ConversationHandler.END

    backend = TTSBackend(data.get("backend", "piper"))
    config = TTSConfig(
        backend=backend,
        voice=voice_id,
        language=language,
    )

    audio_record = await tts_builder.generate_audio(data["text"], config)

    if audio_record is None:
        await context.bot.send_message(
            chat_id=update.effective_user.id,
            text=(
                "❌ Audio generation failed.\n\n"
                "Please try a different backend or voice, or check the logs."
            ),
            reply_markup=_BACKEND_KEYBOARD,
        )
        return _TB_BACKEND

    data["audio_id"] = audio_record.audio_id

    # Send preview as Telegram voice message (Req 14.1)
    audio_bytes = await tts_builder.preview_audio(audio_record.audio_id)
    if audio_bytes:
        try:
            await context.bot.send_voice(
                chat_id=update.effective_user.id,
                voice=io.BytesIO(audio_bytes),
                caption="🔊 TTS Preview — Listen and approve or reject.",
            )
        except Exception:
            logger.exception("Failed to send TTS preview voice message")

    approve_keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅ Approve & Deploy", callback_data="ttsflow:approve"),
            InlineKeyboardButton("❌ Reject", callback_data="ttsflow:reject"),
        ],
        [InlineKeyboardButton("🔄 Regenerate", callback_data="ttsflow:regenerate")],
        [InlineKeyboardButton("❌ Cancel", callback_data="ttsflow:cancel")],
    ])

    await context.bot.send_message(
        chat_id=update.effective_user.id,
        text=(
            f"🎙️ *TTS Audio Generated*\n\n"
            f"• *Backend:* {_md_escape(backend.value)}\n"
            f"• *Voice:* {_md_escape(voice_id)}\n"
            f"• *Language:* {_md_escape(language)}\n"
            f"• *Audio ID:* `{audio_record.audio_id}`\n\n"
            "Approve to deploy to Asterisk, or reject to try again."
        ),
        parse_mode="Markdown",
        reply_markup=approve_keyboard,
    )
    return _TB_APPROVE


async def _tts_builder_approve(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle approve/reject/regenerate for generated audio."""
    query = update.callback_query
    await query.answer()

    action = query.data.split(":")[-1]
    data = context.user_data.get("ttsflow_builder", {})
    audio_id = data.get("audio_id")

    if action == "approve":
        tts_builder = _get_tts_builder(context)
        if tts_builder and audio_id:
            uri = await tts_builder.deploy_audio(audio_id)
            if uri:
                await query.edit_message_text(
                    f"✅ *Audio Deployed!*\n\n"
                    f"• *Audio ID:* `{audio_id}`\n"
                    f"• *ARI URI:* `{uri}`\n\n"
                    "The audio is now available for IVR configurations.",
                    parse_mode="Markdown",
                    reply_markup=_BACK_TO_TTS_KEYBOARD,
                )
            else:
                await query.edit_message_text(
                    "❌ Deployment failed. Please try again.",
                    reply_markup=_BACK_TO_TTS_KEYBOARD,
                )
        else:
            await query.edit_message_text(
                "❌ Error: TTS builder or audio not found.",
                reply_markup=_BACK_TO_TTS_KEYBOARD,
            )
        context.user_data.pop("ttsflow_builder", None)
        return ConversationHandler.END

    elif action == "reject":
        # Delete the generated audio and prompt to re-enter text (Req 14.3)
        tts_builder = _get_tts_builder(context)
        if tts_builder and audio_id:
            await tts_builder.delete_audio(audio_id, force=True)

        await query.edit_message_text(
            "❌ Audio rejected.\n\n"
            "You can edit the text or select a different voice.\n"
            "Enter new text for the script:",
            reply_markup=_CANCEL_KEYBOARD,
        )
        context.user_data["ttsflow_builder"] = {}
        return _TB_TEXT

    elif action == "regenerate":
        # Re-generate with same settings
        tts_builder = _get_tts_builder(context)
        if tts_builder and audio_id:
            await tts_builder.delete_audio(audio_id, force=True)

        await query.edit_message_text(
            "🔄 Select a new backend and voice to regenerate:",
            reply_markup=_BACKEND_KEYBOARD,
        )
        return _TB_BACKEND

    return _TB_APPROVE


# ===================================================================
# 2. TTS Template Selection flow
#    list templates → select → fill placeholders → generate
# ===================================================================

_TT_SELECT = 0
_TT_FILL = 1
_TT_BACKEND = 2
_TT_VOICE = 3
_TT_APPROVE = 4


async def _tts_template_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point — verify Super_Admin and list available templates."""
    query = update.callback_query
    await query.answer()

    if not _is_super_admin(update.effective_user.id, context):
        await query.edit_message_text(
            _restriction_message(),
            reply_markup=_BACK_TO_TTS_KEYBOARD,
        )
        return ConversationHandler.END

    context.user_data["ttsflow_template"] = {}

    tts_builder = _get_tts_builder(context)
    if tts_builder is None:
        await query.edit_message_text(
            "❌ TTS Script Builder is not configured.",
            reply_markup=_BACK_TO_TTS_KEYBOARD,
        )
        return ConversationHandler.END

    templates = await tts_builder.get_templates()
    if not templates:
        await query.edit_message_text(
            "📋 No templates available.",
            reply_markup=_BACK_TO_TTS_KEYBOARD,
        )
        return ConversationHandler.END

    buttons = [
        [InlineKeyboardButton(
            f"📄 {t.name} [{t.category}]",
            callback_data=f"ttsflow:tpl:{t.template_id}",
        )]
        for t in templates
    ]
    buttons.append([InlineKeyboardButton("❌ Cancel", callback_data="ttsflow:cancel")])

    await query.edit_message_text(
        "📋 *TTS Script Templates*\n\n"
        "Select a template to customize and generate audio:",
        parse_mode="Markdown",
        reply_markup=InlineKeyboardMarkup(buttons),
    )
    return _TT_SELECT


async def _tts_template_select(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle template selection and prompt for placeholder values."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":")
    if len(parts) < 3:
        return _TT_SELECT

    template_id = parts[2]
    tts_builder = _get_tts_builder(context)
    if tts_builder is None:
        return ConversationHandler.END

    templates = await tts_builder.get_templates()
    template = None
    for t in templates:
        if t.template_id == template_id:
            template = t
            break

    if template is None:
        await query.edit_message_text(
            "❌ Template not found.",
            reply_markup=_BACK_TO_TTS_KEYBOARD,
        )
        return ConversationHandler.END

    data = context.user_data.setdefault("ttsflow_template", {})
    data["template_id"] = template_id
    data["template_name"] = template.name
    data["template_text"] = template.text
    data["placeholders"] = template.placeholders
    data["filled"] = {}
    data["fill_index"] = 0

    if not template.placeholders:
        # No placeholders — go straight to backend selection
        data["rendered_text"] = template.text
        await query.edit_message_text(
            f"✅ Template: *{_md_escape(template.name)}*\n\n"
            f"Text: {_md_escape(template.text)}\n\n"
            "Select the TTS engine backend:",
            parse_mode="Markdown",
            reply_markup=_BACKEND_KEYBOARD,
        )
        return _TT_BACKEND

    # Prompt for first placeholder
    first_ph = template.placeholders[0]
    await query.edit_message_text(
        f"📄 *Template: {_md_escape(template.name)}*\n\n"
        f"Text: {_md_escape(template.text)}\n\n"
        f"Please enter a value for `[{first_ph}]`:",
        parse_mode="Markdown",
        reply_markup=_CANCEL_KEYBOARD,
    )
    return _TT_FILL


async def _tts_template_fill(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Collect placeholder values one by one."""
    value = update.message.text.strip()
    data = context.user_data.get("ttsflow_template", {})
    placeholders = data.get("placeholders", [])
    fill_index = data.get("fill_index", 0)

    if not value:
        ph = placeholders[fill_index] if fill_index < len(placeholders) else "?"
        await update.message.reply_text(
            f"❌ Value cannot be empty. Please enter a value for `[{ph}]`:",
            parse_mode="Markdown",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _TT_FILL

    current_ph = placeholders[fill_index]
    data.setdefault("filled", {})[current_ph] = value
    data["fill_index"] = fill_index + 1

    if data["fill_index"] < len(placeholders):
        next_ph = placeholders[data["fill_index"]]
        await update.message.reply_text(
            f"✅ `[{current_ph}]` = *{value}*\n\n"
            f"Please enter a value for `[{next_ph}]`:",
            parse_mode="Markdown",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _TT_FILL

    # All placeholders filled — render template
    tts_builder = _get_tts_builder(context)
    if tts_builder is None:
        await update.message.reply_text(
            "❌ TTS Script Builder is not configured.",
            reply_markup=_BACK_TO_TTS_KEYBOARD,
        )
        return ConversationHandler.END

    try:
        rendered = await tts_builder.render_template(
            data["template_id"], data["filled"]
        )
    except ValueError as exc:
        await update.message.reply_text(
            f"❌ Error rendering template: {exc}",
            reply_markup=_BACK_TO_TTS_KEYBOARD,
        )
        return ConversationHandler.END

    data["rendered_text"] = rendered

    await update.message.reply_text(
        f"✅ *Template Rendered*\n\n"
        f"{_md_escape(rendered)}\n\n"
        "Select the TTS engine backend:",
        parse_mode="Markdown",
        reply_markup=_BACKEND_KEYBOARD,
    )
    return _TT_BACKEND


async def _tts_template_backend(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle backend selection for template flow."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":")
    if len(parts) < 3:
        return _TT_BACKEND

    backend_str = parts[2]
    try:
        backend = TTSBackend(backend_str)
    except ValueError:
        await query.edit_message_text(
            "❌ Invalid backend.",
            reply_markup=_BACKEND_KEYBOARD,
        )
        return _TT_BACKEND

    data = context.user_data.setdefault("ttsflow_template", {})
    data["backend"] = backend_str

    tts_builder = _get_tts_builder(context)
    if tts_builder is None:
        return ConversationHandler.END

    voices = tts_builder.get_available_voices(backend)
    if not voices:
        await query.edit_message_text(
            f"❌ No voices available for {backend.value}.",
            reply_markup=_BACKEND_KEYBOARD,
        )
        return _TT_BACKEND

    await query.edit_message_text(
        f"✅ Backend: *{_md_escape(backend.value)}*\n\nSelect a voice:",
        parse_mode="Markdown",
        reply_markup=_build_voice_keyboard(voices),
    )
    return _TT_VOICE


async def _tts_template_voice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle voice selection and generate audio from template."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":")
    if len(parts) < 4:
        return _TT_VOICE

    voice_id = parts[2]
    language = parts[3]

    data = context.user_data.get("ttsflow_template", {})
    data["voice"] = voice_id
    data["language"] = language

    await query.edit_message_text(
        "⏳ Generating audio from template... Please wait.",
    )

    tts_builder = _get_tts_builder(context)
    if tts_builder is None:
        return ConversationHandler.END

    backend = TTSBackend(data.get("backend", "piper"))
    config = TTSConfig(backend=backend, voice=voice_id, language=language)

    audio_record = await tts_builder.generate_audio(data["rendered_text"], config)
    if audio_record is None:
        await context.bot.send_message(
            chat_id=update.effective_user.id,
            text="❌ Audio generation failed. Try a different backend or voice.",
            reply_markup=_BACKEND_KEYBOARD,
        )
        return _TT_BACKEND

    data["audio_id"] = audio_record.audio_id

    # Send preview
    audio_bytes = await tts_builder.preview_audio(audio_record.audio_id)
    if audio_bytes:
        try:
            await context.bot.send_voice(
                chat_id=update.effective_user.id,
                voice=io.BytesIO(audio_bytes),
                caption="🔊 TTS Template Preview",
            )
        except Exception:
            logger.exception("Failed to send template preview voice message")

    approve_keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("✅ Approve & Deploy", callback_data="ttsflow:tpl_approve"),
            InlineKeyboardButton("❌ Reject", callback_data="ttsflow:tpl_reject"),
        ],
        [InlineKeyboardButton("❌ Cancel", callback_data="ttsflow:cancel")],
    ])

    await context.bot.send_message(
        chat_id=update.effective_user.id,
        text=(
            f"🎙️ *Template Audio Generated*\n\n"
            f"• *Template:* {_md_escape(data.get('template_name', 'N/A'))}\n"
            f"• *Audio ID:* `{audio_record.audio_id}`\n\n"
            "Approve to deploy or reject to discard."
        ),
        parse_mode="Markdown",
        reply_markup=approve_keyboard,
    )
    return _TT_APPROVE


async def _tts_template_approve(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle approve/reject for template-generated audio."""
    query = update.callback_query
    await query.answer()

    action = query.data.split(":")[-1]
    data = context.user_data.get("ttsflow_template", {})
    audio_id = data.get("audio_id")
    tts_builder = _get_tts_builder(context)

    if action == "tpl_approve":
        if tts_builder and audio_id:
            uri = await tts_builder.deploy_audio(audio_id)
            if uri:
                await query.edit_message_text(
                    f"✅ *Template Audio Deployed!*\n\n"
                    f"• *Audio ID:* `{audio_id}`\n"
                    f"• *ARI URI:* `{uri}`",
                    parse_mode="Markdown",
                    reply_markup=_BACK_TO_TTS_KEYBOARD,
                )
            else:
                await query.edit_message_text(
                    "❌ Deployment failed.",
                    reply_markup=_BACK_TO_TTS_KEYBOARD,
                )
        context.user_data.pop("ttsflow_template", None)
        return ConversationHandler.END

    elif action == "tpl_reject":
        if tts_builder and audio_id:
            await tts_builder.delete_audio(audio_id, force=True)
        await query.edit_message_text(
            "❌ Audio rejected and deleted.",
            reply_markup=_BACK_TO_TTS_KEYBOARD,
        )
        context.user_data.pop("ttsflow_template", None)
        return ConversationHandler.END

    return _TT_APPROVE


# ===================================================================
# 3. TTS Save Custom Template flow
# ===================================================================

_ST_NAME = 0
_ST_TEXT = 1
_ST_CATEGORY = 2


async def _tts_save_template_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point — verify Super_Admin and prompt for template name."""
    query = update.callback_query
    await query.answer()

    if not _is_super_admin(update.effective_user.id, context):
        await query.edit_message_text(
            _restriction_message(),
            reply_markup=_BACK_TO_TTS_KEYBOARD,
        )
        return ConversationHandler.END

    context.user_data["ttsflow_save"] = {}

    await query.edit_message_text(
        "💾 *Save Custom Template*\n\n"
        "Enter a name for the new template:",
        parse_mode="Markdown",
        reply_markup=_CANCEL_KEYBOARD,
    )
    return _ST_NAME


async def _tts_save_template_name(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Store template name and prompt for text."""
    name = update.message.text.strip()
    if not name or len(name) > 100:
        await update.message.reply_text(
            "❌ Name must be 1-100 characters. Please try again:",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _ST_NAME

    context.user_data.setdefault("ttsflow_save", {})["name"] = name

    await update.message.reply_text(
        f"✅ Template name: *{name}*\n\n"
        "Enter the template text.\n"
        "Use `[placeholder_name]` for variables.\n\n"
        "Example: `Thank you for calling [company_name].`",
        parse_mode="Markdown",
        reply_markup=_CANCEL_KEYBOARD,
    )
    return _ST_TEXT


async def _tts_save_template_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Store template text and prompt for category."""
    text = update.message.text.strip()
    if not text:
        await update.message.reply_text(
            "❌ Template text cannot be empty:",
            reply_markup=_CANCEL_KEYBOARD,
        )
        return _ST_TEXT

    context.user_data.setdefault("ttsflow_save", {})["text"] = text

    category_keyboard = InlineKeyboardMarkup([
        [
            InlineKeyboardButton("📞 Greeting", callback_data="ttsflow:cat:greeting"),
            InlineKeyboardButton("📋 Campaign", callback_data="ttsflow:cat:campaign"),
        ],
        [
            InlineKeyboardButton("📧 Voicemail", callback_data="ttsflow:cat:voicemail"),
            InlineKeyboardButton("📊 Survey", callback_data="ttsflow:cat:survey"),
        ],
        [
            InlineKeyboardButton("📢 Announcement", callback_data="ttsflow:cat:announcement"),
            InlineKeyboardButton("🔄 Callback", callback_data="ttsflow:cat:callback"),
        ],
        [InlineKeyboardButton("❌ Cancel", callback_data="ttsflow:cancel")],
    ])

    await update.message.reply_text(
        "✅ Text saved.\n\nSelect a category for this template:",
        reply_markup=category_keyboard,
    )
    return _ST_CATEGORY


async def _tts_save_template_category(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle category selection and save the template."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":")
    if len(parts) < 3:
        return _ST_CATEGORY

    category = parts[2]
    data = context.user_data.get("ttsflow_save", {})

    tts_builder = _get_tts_builder(context)
    if tts_builder is None:
        await query.edit_message_text(
            "❌ TTS Script Builder is not configured.",
            reply_markup=_BACK_TO_TTS_KEYBOARD,
        )
        return ConversationHandler.END

    try:
        template = await tts_builder.save_custom_template(
            name=data.get("name", "Unnamed"),
            text=data.get("text", ""),
            category=category,
            created_by=update.effective_user.id,
        )

        placeholders_text = ", ".join(
            f"`[{p}]`" for p in template.placeholders
        ) if template.placeholders else "None"

        await query.edit_message_text(
            f"✅ *Custom Template Saved!*\n\n"
            f"• *Name:* {template.name}\n"
            f"• *ID:* `{template.template_id}`\n"
            f"• *Category:* {category}\n"
            f"• *Placeholders:* {placeholders_text}",
            parse_mode="Markdown",
            reply_markup=_BACK_TO_TTS_KEYBOARD,
        )
    except Exception as exc:
        logger.error("Error saving custom template: %s", exc)
        await query.edit_message_text(
            "❌ Error saving template. Please try again.",
            reply_markup=_BACK_TO_TTS_KEYBOARD,
        )

    context.user_data.pop("ttsflow_save", None)
    return ConversationHandler.END


# ===================================================================
# 4. TTS Library Management flow
#    list → re-preview / delete with usage warnings
# ===================================================================

_LIB_LIST = 0
_LIB_ACTION = 1
_LIB_CONFIRM_DELETE = 2


async def _tts_library_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point — verify Super_Admin and list TTS audio files."""
    query = update.callback_query
    await query.answer()

    if not _is_super_admin(update.effective_user.id, context):
        await query.edit_message_text(
            _restriction_message(),
            reply_markup=_BACK_TO_TTS_KEYBOARD,
        )
        return ConversationHandler.END

    context.user_data["ttsflow_library"] = {}

    try:
        async with get_session() as session:
            result = await session.execute(
                select(TTSAudioFile)
                .where(TTSAudioFile.deployment_status != "deleted")
                .order_by(TTSAudioFile.created_at.desc())
            )
            files = result.scalars().all()

        if not files:
            await query.edit_message_text(
                "📚 *TTS Audio Library*\n\nNo audio files found.",
                parse_mode="Markdown",
                reply_markup=_BACK_TO_TTS_KEYBOARD,
            )
            return ConversationHandler.END

        buttons = [
            [InlineKeyboardButton(
                f"🔊 {f.audio_id[:8]}… ({f.deployment_status}) - {f.voice}",
                callback_data=f"ttsflow:lib:{f.audio_id}",
            )]
            for f in files[:20]  # Limit to 20 items
        ]
        buttons.append([InlineKeyboardButton("❌ Cancel", callback_data="ttsflow:cancel")])

        await query.edit_message_text(
            f"📚 *TTS Audio Library* ({len(files)} files)\n\n"
            "Select a file to manage:",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(buttons),
        )
        return _LIB_LIST

    except SQLAlchemyError as exc:
        logger.error("Database error in TTS library flow: %s", exc)
        await query.edit_message_text(
            "❌ Error loading TTS library.",
            reply_markup=_BACK_TO_TTS_KEYBOARD,
        )
        return ConversationHandler.END


async def _tts_library_select(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Show details and action buttons for selected audio file."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":")
    if len(parts) < 3:
        return _LIB_LIST

    audio_id = parts[2]
    context.user_data.setdefault("ttsflow_library", {})["audio_id"] = audio_id

    try:
        async with get_session() as session:
            result = await session.execute(
                select(TTSAudioFile).where(TTSAudioFile.audio_id == audio_id)
            )
            audio = result.scalar_one_or_none()

        if not audio:
            await query.edit_message_text(
                "❌ Audio file not found.",
                reply_markup=_BACK_TO_TTS_KEYBOARD,
            )
            return ConversationHandler.END

        usage_warning = ""
        if audio.usage_count and audio.usage_count > 0:
            usage_warning = f"\n⚠️ Referenced by {audio.usage_count} IVR config(s)"

        action_keyboard = InlineKeyboardMarkup([
            [InlineKeyboardButton(
                "🔊 Re-Preview", callback_data=f"ttsflow:libact:preview:{audio_id}",
            )],
            [InlineKeyboardButton(
                "🗑️ Delete", callback_data=f"ttsflow:libact:delete:{audio_id}",
            )],
            [InlineKeyboardButton("🔙 Back to Library", callback_data="tts:library")],
            [InlineKeyboardButton("❌ Cancel", callback_data="ttsflow:cancel")],
        ])

        text_preview = (audio.text_content or "")[:200]
        if len(audio.text_content or "") > 200:
            text_preview += "…"
        text_preview = _md_escape(text_preview)

        await query.edit_message_text(
            f"📄 *TTS Audio Details*\n\n"
            f"• *Audio ID:* `{audio.audio_id}`\n"
            f"• *Voice:* {_md_escape(audio.voice or '')}\n"
            f"• *Language:* {_md_escape(audio.language or '')}\n"
            f"• *Backend:* {_md_escape(audio.backend or '')}\n"
            f"• *Status:* {_md_escape(audio.deployment_status or '')}\n"
            f"• *URI:* `{audio.ari_media_uri or 'Not deployed'}`\n"
            f"• *Text:* {text_preview}"
            f"{usage_warning}",
            parse_mode="Markdown",
            reply_markup=action_keyboard,
        )
        return _LIB_ACTION

    except SQLAlchemyError as exc:
        logger.error("Database error in TTS library select: %s", exc)
        await query.edit_message_text(
            "❌ Error loading audio details.",
            reply_markup=_BACK_TO_TTS_KEYBOARD,
        )
        return ConversationHandler.END


async def _tts_library_action(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle re-preview or delete actions."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":")
    if len(parts) < 4:
        return _LIB_ACTION

    action = parts[2]
    audio_id = parts[3]

    tts_builder = _get_tts_builder(context)
    if tts_builder is None:
        await query.edit_message_text(
            "❌ TTS Script Builder is not configured.",
            reply_markup=_BACK_TO_TTS_KEYBOARD,
        )
        return ConversationHandler.END

    if action == "preview":
        audio_bytes = await tts_builder.preview_audio(audio_id)
        if audio_bytes:
            try:
                await context.bot.send_voice(
                    chat_id=update.effective_user.id,
                    voice=io.BytesIO(audio_bytes),
                    caption=f"🔊 Re-Preview: {audio_id[:8]}…",
                )
            except Exception:
                logger.exception("Failed to send re-preview voice message")
                await context.bot.send_message(
                    chat_id=update.effective_user.id,
                    text="❌ Failed to send preview.",
                )
        else:
            await context.bot.send_message(
                chat_id=update.effective_user.id,
                text="❌ Audio file not found on disk.",
            )

        # Stay on the action screen
        return _LIB_ACTION

    elif action == "delete":
        # Check usage before deleting (Req 21.4)
        result = await tts_builder.delete_audio(audio_id, force=False)
        if not result["success"] and result.get("affected_configs"):
            # Warn about usage — ask for confirmation
            context.user_data.setdefault("ttsflow_library", {})["delete_audio_id"] = audio_id
            confirm_keyboard = InlineKeyboardMarkup([
                [
                    InlineKeyboardButton(
                        "⚠️ Force Delete", callback_data="ttsflow:force_delete",
                    ),
                    InlineKeyboardButton(
                        "🔙 Cancel", callback_data="ttsflow:cancel_delete",
                    ),
                ],
            ])
            await query.edit_message_text(
                f"⚠️ *Warning*\n\n{result['message']}\n\n"
                "Force delete anyway?",
                parse_mode="Markdown",
                reply_markup=confirm_keyboard,
            )
            return _LIB_CONFIRM_DELETE
        elif result["success"]:
            await query.edit_message_text(
                f"✅ Audio file `{audio_id}` deleted.",
                parse_mode="Markdown",
                reply_markup=_BACK_TO_TTS_KEYBOARD,
            )
            context.user_data.pop("ttsflow_library", None)
            return ConversationHandler.END
        else:
            await query.edit_message_text(
                f"❌ {result['message']}",
                reply_markup=_BACK_TO_TTS_KEYBOARD,
            )
            return ConversationHandler.END

    return _LIB_ACTION


async def _tts_library_confirm_delete(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle force delete confirmation."""
    query = update.callback_query
    await query.answer()

    if query.data == "ttsflow:force_delete":
        audio_id = context.user_data.get("ttsflow_library", {}).get("delete_audio_id")
        tts_builder = _get_tts_builder(context)
        if tts_builder and audio_id:
            result = await tts_builder.delete_audio(audio_id, force=True)
            if result["success"]:
                await query.edit_message_text(
                    f"✅ Audio file `{audio_id}` force-deleted.",
                    parse_mode="Markdown",
                    reply_markup=_BACK_TO_TTS_KEYBOARD,
                )
            else:
                await query.edit_message_text(
                    f"❌ {result['message']}",
                    reply_markup=_BACK_TO_TTS_KEYBOARD,
                )
        else:
            await query.edit_message_text(
                "❌ Error: audio not found.",
                reply_markup=_BACK_TO_TTS_KEYBOARD,
            )
    else:
        await query.edit_message_text(
            "❌ Delete cancelled.",
            reply_markup=_BACK_TO_TTS_KEYBOARD,
        )

    context.user_data.pop("ttsflow_library", None)
    return ConversationHandler.END


# ===================================================================
# 5. TTS Default Voice/Language flow
#    Store Super_Admin's preferred default voice and language
# ===================================================================

_DV_BACKEND = 0
_DV_VOICE = 1


async def _tts_default_voice_entry(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Entry point — verify Super_Admin and prompt for backend."""
    query = update.callback_query
    await query.answer()

    if not _is_super_admin(update.effective_user.id, context):
        await query.edit_message_text(
            _restriction_message(),
            reply_markup=_BACK_TO_TTS_KEYBOARD,
        )
        return ConversationHandler.END

    current_voice = context.bot_data.get("tts_default_voice", "Not set")
    current_lang = context.bot_data.get("tts_default_language", "Not set")

    await query.edit_message_text(
        f"🎙️ *Set Default Voice*\n\n"
        f"Current: `{current_voice}` ({current_lang})\n\n"
        "Select a TTS backend:",
        parse_mode="Markdown",
        reply_markup=_BACKEND_KEYBOARD,
    )
    return _DV_BACKEND


async def _tts_default_voice_backend(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Handle backend selection for default voice."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":")
    if len(parts) < 3:
        return _DV_BACKEND

    backend_str = parts[2]
    try:
        backend = TTSBackend(backend_str)
    except ValueError:
        return _DV_BACKEND

    context.user_data["ttsflow_dv_backend"] = backend_str

    tts_builder = _get_tts_builder(context)
    if tts_builder is None:
        await query.edit_message_text(
            "❌ TTS Script Builder is not configured.",
            reply_markup=_BACK_TO_TTS_KEYBOARD,
        )
        return ConversationHandler.END

    voices = tts_builder.get_available_voices(backend)
    if not voices:
        await query.edit_message_text(
            f"❌ No voices for {backend.value}.",
            reply_markup=_BACKEND_KEYBOARD,
        )
        return _DV_BACKEND

    await query.edit_message_text(
        f"✅ Backend: *{_md_escape(backend.value)}*\n\nSelect your default voice:",
        parse_mode="Markdown",
        reply_markup=_build_voice_keyboard(voices),
    )
    return _DV_VOICE


async def _tts_default_voice_select(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Store the selected default voice and language in bot_data (Req 12.3)."""
    query = update.callback_query
    await query.answer()

    parts = query.data.split(":")
    if len(parts) < 4:
        return _DV_VOICE

    voice_id = parts[2]
    language = parts[3]

    # Store in bot_data for persistence (Req 12.3)
    context.bot_data["tts_default_voice"] = voice_id
    context.bot_data["tts_default_language"] = language
    context.bot_data["tts_default_backend"] = context.user_data.get("ttsflow_dv_backend", "piper")

    context.user_data.pop("ttsflow_dv_backend", None)

    await query.edit_message_text(
        f"✅ *Default Voice Updated!*\n\n"
        f"• *Voice:* `{voice_id}`\n"
        f"• *Language:* {_md_escape(language)}\n\n"
        "This will be used as the default for new TTS generations.",
        parse_mode="Markdown",
        reply_markup=_BACK_TO_TTS_KEYBOARD,
    )
    return ConversationHandler.END


# ===================================================================
# ConversationHandler factories
# ===================================================================

def build_tts_builder_handler() -> ConversationHandler:
    """Build the TTS Script Builder ConversationHandler."""
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(_tts_builder_entry, pattern=r"^tts:builder$"),
        ],
        states={
            _TB_TEXT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, _tts_builder_text),
            ],
            _TB_BACKEND: [
                CallbackQueryHandler(_tts_builder_backend, pattern=r"^ttsflow:backend:"),
            ],
            _TB_VOICE: [
                CallbackQueryHandler(_tts_builder_voice, pattern=r"^ttsflow:voice:"),
            ],
            _TB_APPROVE: [
                CallbackQueryHandler(_tts_builder_approve, pattern=r"^ttsflow:(approve|reject|regenerate)$"),
            ],
            ConversationHandler.TIMEOUT: [
                MessageHandler(filters.ALL, _ttsflow_timeout),
                CallbackQueryHandler(_ttsflow_timeout),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(_ttsflow_cancel, pattern=r"^ttsflow:cancel$"),
        ],
        conversation_timeout=300,
        allow_reentry=True,
    )


def build_tts_template_handler() -> ConversationHandler:
    """Build the TTS Template Selection ConversationHandler."""
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(_tts_template_entry, pattern=r"^tts:templates$"),
        ],
        states={
            _TT_SELECT: [
                CallbackQueryHandler(_tts_template_select, pattern=r"^ttsflow:tpl:"),
            ],
            _TT_FILL: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, _tts_template_fill),
            ],
            _TT_BACKEND: [
                CallbackQueryHandler(_tts_template_backend, pattern=r"^ttsflow:backend:"),
            ],
            _TT_VOICE: [
                CallbackQueryHandler(_tts_template_voice, pattern=r"^ttsflow:voice:"),
            ],
            _TT_APPROVE: [
                CallbackQueryHandler(_tts_template_approve, pattern=r"^ttsflow:tpl_(approve|reject)$"),
            ],
            ConversationHandler.TIMEOUT: [
                MessageHandler(filters.ALL, _ttsflow_timeout),
                CallbackQueryHandler(_ttsflow_timeout),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(_ttsflow_cancel, pattern=r"^ttsflow:cancel$"),
        ],
        conversation_timeout=300,
        allow_reentry=True,
    )


def build_tts_save_template_handler() -> ConversationHandler:
    """Build the TTS Save Custom Template ConversationHandler."""
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(_tts_save_template_entry, pattern=r"^tts:save_template$"),
        ],
        states={
            _ST_NAME: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, _tts_save_template_name),
            ],
            _ST_TEXT: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, _tts_save_template_text),
            ],
            _ST_CATEGORY: [
                CallbackQueryHandler(_tts_save_template_category, pattern=r"^ttsflow:cat:"),
            ],
            ConversationHandler.TIMEOUT: [
                MessageHandler(filters.ALL, _ttsflow_timeout),
                CallbackQueryHandler(_ttsflow_timeout),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(_ttsflow_cancel, pattern=r"^ttsflow:cancel$"),
        ],
        conversation_timeout=300,
        allow_reentry=True,
    )


def build_tts_library_handler() -> ConversationHandler:
    """Build the TTS Library Management ConversationHandler."""
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(_tts_library_entry, pattern=r"^tts:library$"),
        ],
        states={
            _LIB_LIST: [
                CallbackQueryHandler(_tts_library_select, pattern=r"^ttsflow:lib:"),
            ],
            _LIB_ACTION: [
                CallbackQueryHandler(_tts_library_action, pattern=r"^ttsflow:libact:"),
            ],
            _LIB_CONFIRM_DELETE: [
                CallbackQueryHandler(
                    _tts_library_confirm_delete,
                    pattern=r"^ttsflow:(force_delete|cancel_delete)$",
                ),
            ],
            ConversationHandler.TIMEOUT: [
                MessageHandler(filters.ALL, _ttsflow_timeout),
                CallbackQueryHandler(_ttsflow_timeout),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(_ttsflow_cancel, pattern=r"^ttsflow:cancel$"),
        ],
        conversation_timeout=300,
        allow_reentry=True,
    )


def build_tts_default_voice_handler() -> ConversationHandler:
    """Build the TTS Default Voice/Language ConversationHandler."""
    return ConversationHandler(
        entry_points=[
            CallbackQueryHandler(_tts_default_voice_entry, pattern=r"^tts:default_voice$"),
        ],
        states={
            _DV_BACKEND: [
                CallbackQueryHandler(_tts_default_voice_backend, pattern=r"^ttsflow:backend:"),
            ],
            _DV_VOICE: [
                CallbackQueryHandler(_tts_default_voice_select, pattern=r"^ttsflow:voice:"),
            ],
            ConversationHandler.TIMEOUT: [
                MessageHandler(filters.ALL, _ttsflow_timeout),
                CallbackQueryHandler(_ttsflow_timeout),
            ],
        },
        fallbacks=[
            CallbackQueryHandler(_ttsflow_cancel, pattern=r"^ttsflow:cancel$"),
        ],
        conversation_timeout=300,
        allow_reentry=True,
    )
