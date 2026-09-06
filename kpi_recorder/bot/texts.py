"""User-approved messages and Telegram command descriptions."""

WELCOME_TEXT = (
    "👋 Привіт! Тебе вітає бот для запису пар сервісу schedule.kpi.lat.\n\n"
    "🎓 Як почати запис?\n"
    "Знайди код пари в розкладі на schedule.kpi.lat та надішли його боту, наприклад: #8849.\n\n"
    "Підтримувані платформи:\n"
    "📹 Zoom\n"
    "👥 Microsoft Teams\n"
    "🎥 Google Meet\n"
    "🎓 BigBlueButton — DEMO\n\n"
    "Після цього бот попросить посилання на конференцію та, за потреби, пароль."
)

HELP_TEXT = (
    "🎓 Як почати запис?\n\n"
    "Знайди код пари в розкладі на schedule.kpi.lat та надішли його боту, наприклад: #8849.\n\n"
    "Після цього бот попросить посилання на конференцію та, за потреби, пароль."
)

CUSTOM_EMOJI_LINES = {
    "🎓 Як почати запис?": "5253833983376009801",
    "📹 Zoom": "5256249301184587052",
    "👥 Microsoft Teams": "5253904523918878982",
    "🎥 Google Meet": "5253633361158645560",
    "🎓 BigBlueButton — DEMO": "5256226735426414224",
}

BOT_COMMANDS = [
    {"command": "start", "description": "Коротка інструкція та меню"},
    {"command": "help", "description": "Як користуватися ботом"},
]
