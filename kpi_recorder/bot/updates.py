"""Read routing identity without trusting the shape of a persisted Telegram update."""


def identity(update: dict) -> tuple[int | None, int | None]:
    query = update.get("callback_query")
    query = query if isinstance(query, dict) else {}
    message = query.get("message") if query else update.get("message")
    message = message if isinstance(message, dict) else {}
    chat = message.get("chat")
    sender = query.get("from") or message.get("from")
    chat_id = chat.get("id") if isinstance(chat, dict) else None
    user_id = sender.get("id") if isinstance(sender, dict) else None
    return (chat_id if type(chat_id) is int else None, user_id if type(user_id) is int else None)
