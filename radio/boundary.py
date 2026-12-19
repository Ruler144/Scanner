"""Fail closed before FastAPI routing, JSON decoding, or serving files."""
import re
import secrets
from urllib.parse import urlsplit

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse

PUBLIC = {"/", "/static/style.css", "/static/app.js", "/static/browse.js", "/static/daily.js", "/static/ai.js", "/static/daily.css", "/static/icons.svg", "/static/mark.svg", "/api/login"}
HEADERS = {
    "Cache-Control": "private, no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": (
        "default-src 'none'; style-src 'self'; script-src 'self'; img-src 'self'; "
        "media-src 'self'; connect-src 'self'; frame-ancestors 'none'; "
        "form-action 'self'; base-uri 'none'"
    ),
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cross-Origin-Resource-Policy": "same-origin",
    "X-Frame-Options": "DENY",
}


def cookie_name(config):
    return "radio-demo" if config.trial else "__Host-radio"


class Boundary:
    def __init__(self, app, config):
        self.app = app
        self.config = config
        self.host = urlsplit(config.origin).netloc
        self.cookie = cookie_name(config)

    def check(self, scope):
        h = Headers(scope=scope)
        path = scope["path"]
        write = scope["method"] == "POST"
        if scope["method"] not in ("GET", "POST", "HEAD"):
            return 405
        if h.getlist("host") != [self.host]:
            return 403
        if not self.config.trial and h.getlist("x-forwarded-proto") != ["https"]:
            return 403
        if ("origin" in h or write) and h.getlist("origin") != [self.config.origin]:
            return 403
        if path.startswith("/api/") and h.get("sec-fetch-site") in ("cross-site", "same-site"):
            return 403
        if len(scope["query_string"]) > 4096 or len(path) > 256:
            return 400
        if "range" in h and (len(h.getlist("range")) != 1
                             or not re.fullmatch(r"bytes=[0-9]{0,16}-[0-9]{0,16}", h["range"])):
            return 416
        if write:
            if h.getlist("x-console") != ["1"]:
                return 403
            if h.get("content-type", "").split(";")[0].lower() != "application/json":
                return 415
            # No chunked bodies or ambiguous framing on this small JSON API.
            if ("transfer-encoding" in h or len(h.getlist("content-length")) != 1
                    or not re.fullmatch("[0-9]{1,4}", h["content-length"])
                    or int(h["content-length"]) > 4096):
                return 413
        if path not in PUBLIC:
            tokens = [v for line in h.getlist("cookie") for part in line.split(";")
                      for k, _, v in [part.strip().partition("=")] if k.strip() == self.cookie]
            if len(tokens) != 1 or not re.fullmatch("[a-zA-Z0-9_-]{43}", tokens[0]):
                return 401
            csrf = scope["app"].state.auth.check(tokens[0])
            if not csrf:
                return 401
            if write:
                submitted = h.getlist("x-csrf-token")
                if len(submitted) != 1 or not secrets.compare_digest(
                    submitted[0].encode(), csrf.encode()
                ):
                    return 403
            scope.setdefault("state", {}).update(token=tokens[0], csrf=csrf)
        return None

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        started = False

        async def secure_send(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                MutableHeaders(scope=message).update(HEADERS)
            await send(message)

        try:
            code = self.check(scope)
            if code:
                await JSONResponse({"detail": "Request refused"}, code)(scope, receive, secure_send)
            else:
                await self.app(scope, receive, secure_send)
        except Exception:
            if started:
                raise
            await JSONResponse({"detail": "Service error"}, 500)(scope, receive, secure_send)
