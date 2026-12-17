"""Two small layers in front of every request (pure ASGI, so nothing is read before they decide):

- BodyLimit: refuses request bodies that are too big before any form is read: 64 KB for ordinary forms,
  1 MB for webhooks, and more only for the pages that upload files.
- SecurityHeaders: tells browsers not to run scripts from anywhere but /static, not to show the app inside
  another site's frame, not to guess file types, and (online) to always use https.
"""

import re

from app import config

KB, MB = 1024, 1024 * 1024
FORM_LIMIT = 64 * KB
WEBHOOK_LIMIT = 1 * MB
UPLOAD_LIMIT = 25 * MB
BILL_PDFS_LIMIT = 60 * MB  # several bill PDFs at once (each at most 5 MB)

_UPLOADS = re.compile(r"^/(import|import/customers|leads/import|catalogues|settings/catalogue|products(/\d+)?|promotions"
                      r"|customers/\d+/bills/new)$")


def body_limit(path: str) -> int:
    if path == "/import/bill-pdfs":
        return BILL_PDFS_LIMIT
    if _UPLOADS.match(path):
        return UPLOAD_LIMIT
    if path.startswith("/webhooks/"):
        return WEBHOOK_LIMIT
    return FORM_LIMIT


def _too_large(limit: int) -> bytes:
    size = f"{limit // MB} MB" if limit >= MB else f"{limit // KB} KB"
    return f"Too large: this page accepts at most {size}. Go back and choose a smaller file.".encode()


class BodyLimit:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] in ("GET", "HEAD", "OPTIONS"):
            return await self.app(scope, receive, send)
        limit = body_limit(scope["path"])
        headers = dict(scope["headers"])
        declared = headers.get(b"content-length")
        if declared is not None:
            try:
                too_big = int(declared) > limit
            except ValueError:
                too_big = True
            if too_big:
                return await _plain(send, 413, _too_large(limit))

        seen = 0
        refused = False

        async def counted():
            nonlocal seen, refused
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > limit:  # sent without a length (chunked): stop reading as soon as it's over
                    refused = True
                    raise _BodyTooLarge()
            return message

        started = False

        async def tracked_send(message):
            # FastAPI may turn the read error into its own error page: send "too large" instead
            nonlocal started
            if refused:
                if message["type"] == "http.response.start" and not started:
                    started = True
                    await _plain(send, 413, _too_large(limit))
                return
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, counted, tracked_send)
        except Exception:
            if not refused:
                raise
            if not started:
                await _plain(send, 413, _too_large(limit))


class _BodyTooLarge(Exception):
    pass


async def _plain(send, status: int, body: bytes) -> None:
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"text/plain; charset=utf-8"), (b"content-length", str(len(body)).encode()),
                            (b"connection", b"close")]})
    await send({"type": "http.response.body", "body": body})


# Inline styles stay allowed (style="..." attributes in the templates); scripts only from /static.
CSP = ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
       "font-src 'self'; connect-src 'self'; object-src 'none'; base-uri 'self'; frame-ancestors 'none'")


def security_headers() -> list[tuple[bytes, bytes]]:
    h = [
        (b"content-security-policy", CSP.encode()),
        (b"x-content-type-options", b"nosniff"),
        (b"x-frame-options", b"DENY"),
        (b"referrer-policy", b"same-origin"),
        (b"permissions-policy", b"camera=(), microphone=(), geolocation=()"),
    ]
    if config.IS_PRODUCTION:
        h.append((b"strict-transport-security", b"max-age=31536000"))
    return h


class SecurityHeaders:
    def __init__(self, app):
        self.app = app
        self.headers = security_headers()

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def with_headers(message):
            if message["type"] == "http.response.start":
                names = {k.lower() for k, _ in message.get("headers", [])}
                message.setdefault("headers", [])
                message["headers"] = list(message["headers"]) + [(k, v) for k, v in self.headers if k not in names]
            await send(message)

        await self.app(scope, receive, with_headers)
