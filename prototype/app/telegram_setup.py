"""Point the Telegram bot at the live app (TELEGRAM_MODE=webhook).

The app does this by itself every time it starts online (app/main.py), so it is rarely needed by hand:

    python -m app.telegram_setup            register APP_URL/webhooks/telegram
    python -m app.telegram_setup --remove   switch the webhook off (e.g. to use polling on a computer)
"""

import sys

from app import config
from app.channels.telegram import TelegramError, telegram_channel


def register_webhook() -> str:
    """Tell Telegram to deliver the bot's messages to APP_URL/webhooks/telegram; returns that address."""
    url = f"{config.APP_URL}/webhooks/telegram"
    telegram_channel().call("setWebhook", {"url": url, "secret_token": config.TELEGRAM_WEBHOOK_SECRET,
                                           "allowed_updates": ["message", "edited_message"]})
    return url


def main(argv: list[str]) -> int:
    if not config.TELEGRAM_BOT_TOKEN:
        print("TELEGRAM_BOT_TOKEN is not set.")
        return 1
    ch = telegram_channel()
    try:
        me = ch.get_me()
        print(f"Bot: @{me.get('username')} ({me.get('first_name')})")
        if "--remove" in argv:
            ch.call("deleteWebhook", {"drop_pending_updates": False})
            print("Webhook removed.")
            return 0
        if not config.APP_URL.startswith("https://"):
            print(f"APP_URL must be the app's public https address (it is {config.APP_URL}).")
            return 1
        print(f"Webhook set: {register_webhook()}")
    except TelegramError as e:
        print(f"Telegram said: {e}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
