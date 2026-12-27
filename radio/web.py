"""Authenticated same-origin console. No API for changing receiver or deleting files."""
import re
from contextlib import asynccontextmanager
from datetime import datetime
import sqlite3
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, StrictBool

from . import auth, features
from .archive import Archive
from .boundary import Boundary, cookie_name
from .config import Config
from .browse import attach as attach_browse
from .recorder import Recorder

STATIC = Path(__file__).parent / "static"
CENTRAL = ZoneInfo("America/Chicago")


def instant(value: str) -> float | None:
    """Accept an epoch or a Chicago wall time. Do not guess a repeated hour."""
    if not value:
        return None
    if re.fullmatch("[0-9]{1,11}", value):
        return float(value)
    try:
        wall = datetime.strptime(value, "%Y-%m-%dT%H:%M")
        possibilities = {wall.replace(tzinfo=CENTRAL, fold=f).timestamp() for f in (0, 1)}
        if len(possibilities) == 1:
            return possibilities.pop()
    except (ValueError, OverflowError):
        pass
    raise HTTPException(422, "Use a valid, unambiguous Chicago time or select an hour in History")


class Login(BaseModel):
    model_config = ConfigDict(extra="forbid")
    password: str = ""


class Bookmark(BaseModel):
    model_config = ConfigDict(extra="forbid")
    value: StrictBool


def create_app(config: Config) -> FastAPI:
    cookie = cookie_name(config)

    @asynccontextmanager
    async def lifespan(app):
        app.state.auth = auth.Auth(config.root, config.trial)
        directory = config.root / config.mode
        auth.private_root(directory)
        archive = app.state.archive = Archive(directory, config.mode, config.budget, config.reserve)
        try:
            app.state.recorder = Recorder(config, archive)
            with features.services(app.state, directory, config):
                yield
        finally:
            archive.close()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False,
                  lifespan=lifespan)
    app.add_middleware(Boundary, config=config)
    features.attach(app)
    attach_browse(app, instant)

    @app.exception_handler(RequestValidationError)
    async def invalid(request, exc):
        return JSONResponse({"detail": "Invalid request"}, 422)

    @app.get("/")
    def index():
        html = (STATIC / "index.html").read_text()
        return HTMLResponse(html.replace("{{trial}}", "yes" if config.trial else "no"))

    @app.get("/static/{asset}")
    def asset(asset: str):
        if asset not in ("app.js", "browse.js", "daily.js", "ai.js", "daily.css", "style.css", "icons.svg", "mark.svg"):
            raise HTTPException(404)
        return FileResponse(STATIC / asset)

    @app.post("/api/login")
    def login(body: Login, response: Response):
        try:
            token, csrf = app.state.auth.login(body.password)
        except PermissionError:
            raise HTTPException(401) from None
        except BlockingIOError:
            raise HTTPException(429) from None
        response.set_cookie(cookie, token, max_age=auth.SESSION_SECONDS, secure=not config.trial,
                            httponly=True, samesite="strict")
        return {"csrf": csrf}

    @app.get("/api/session")
    def session(request: Request):
        return {"csrf": request.state.csrf}

    @app.post("/api/logout")
    def logout(request: Request, response: Response):
        app.state.auth.revoke(request.state.token)
        response.delete_cookie(cookie, secure=not config.trial, httponly=True, samesite="strict")
        return {"ok": True}

    @app.get("/api/status")
    def status():
        return dict(app.state.recorder.snapshot(), exposed=app.state.archive.exposed())

    @app.get("/api/admin")
    def admin():
        try:
            storage = app.state.archive.stats(config.days)
        except (OSError, sqlite3.Error):
            raise HTTPException(503, "Archive temporarily unavailable") from None
        return dict(**status(), storage=storage, days=config.days,
                    pre=config.pre, delay=config.delay)

    @app.get("/api/live")
    def live(after: int = Query(-1, ge=-1, le=2**60)):
        if after % 2 and after != -1:
            raise HTTPException(400)
        cursor, pcm = app.state.recorder.live.read(after)
        return Response(pcm, media_type="application/octet-stream",
                        headers={"X-Cursor": str(cursor)})

    @app.get("/api/calls")
    def calls(kind: str = "", start: str = "", end: str = "", source: str = "", system: str = "",
              name: str = "", talkgroup: str = "", hz: int | None = Query(None, ge=1, le=2_000_000_000),
              unit: str = "", bookmarked: bool = False, limit: int = Query(50, ge=1, le=100),
              offset: int = Query(0, ge=0, le=100_000_000)):
        return app.state.archive.search(
            kind=kind, start=instant(start), end=instant(end), source=source, system=system,
            name=name, talkgroup=talkgroup, hz=hz, unit=unit, bookmarked=bookmarked,
            limit=limit, offset=offset,
        )

    @app.get("/api/history")
    def history():
        return app.state.archive.history()

    @app.post("/api/bookmark/{key}")
    def bookmark(key: str, body: Bookmark):
        try:
            app.state.archive.bookmark(key, body.value)
        except KeyError:
            raise HTTPException(404) from None
        except (OSError, sqlite3.Error):
            raise HTTPException(503, "Archive temporarily unavailable") from None
        return {"bookmarked": body.value}

    @app.get("/api/audio/{key}")
    def clip(key: str, download: bool = False):
        try:
            path = app.state.archive.path(key, pinned=True)
        except KeyError:
            raise HTTPException(404) from None
        return FileResponse(path, media_type="audio/wav", filename=path.name if download else None)

    return app
