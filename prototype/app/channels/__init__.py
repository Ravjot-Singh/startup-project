"""Where a message goes out: Meta's WhatsApp Cloud API, an unofficial WhatsApp number (demo only), or Telegram.

  base.py     what every channel provides
  meta.py     Meta Cloud API (approved templates), unchanged from app/whatsapp/provider.py
  waweb.py    the unofficial WhatsApp program in prototype/waweb (Baileys), plain text + files
  telegram.py a Telegram bot, plain text + files
  router.py   picks the channel for each customer and falls back to the next one

Only Meta is allowed for the business's real number. The other two exist so the app can be tested and
shown working before the WhatsApp Business account is ready.
"""

LABELS = {
    "meta": "WhatsApp",
    "waweb": "WhatsApp (demo number)",
    "telegram": "Telegram",
    "dryrun": "Test mode",
    "auto": "Automatic",
}

# Fallback order when a customer's channel is "auto", or their own channel can't reach them
ORDER = ("meta", "waweb", "telegram")
CHOICES = ("auto",) + ORDER


def label(name: str | None) -> str:
    return LABELS.get(name or "", name or "")
