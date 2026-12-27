"""Authenticated daily and optional derived-data APIs. Inputs stay in POST bodies."""
from contextlib import contextmanager, suppress
from datetime import timedelta
import sqlite3
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from .browse import Channel
from .daily import Daily, boundaries, chicago, half
from .health import Health
from .jobs import Conflict


class Body(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class Day(Body):
    day: str = Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")


class View(Day):
    channel: Channel | None = None
    system: str = Field(default="", max_length=64)
    talkgroup: str = Field(default="", pattern="^[0-9]{0,9}$")
    name: str = Field(default="", max_length=64)
    kind: Literal["", "conventional", "trunked", "unknown"] = ""
    hz: int | None = Field(default=None, ge=1, le=2_000_000_000)
    offset: int = Field(default=0, ge=0, le=2**31-1)


class Backfill(Body):
    first: str = Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
    last: str = Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
    approval: str | None = Field(default=None, pattern="^[0-9a-f]{64}$")
    confirm: bool = False


class Seen(Body):
    """The state on screen when the owner decided."""
    revision: str = Field(pattern="^[0-9a-f]{64}$")


class Report(Day, Seen):
    pass


class Settings(Seen):
    mode: Literal["off", "demand", "selected", "all"] | None = None
    model: Literal["tiny.en", "base.en"] | None = None
    selections: list[dict] | None = Field(default=None, max_length=32)
    summary: bool | None = None
    paused: bool | None = None
    idle_start: int | None = None
    idle_end: int | None = None


class Schedule(Seen):
    enabled: bool
    clock: str


class Action(Body):
    revision: str = Field(pattern="^[0-9a-f]{64}$")
    state: Literal["skipped", "pending", "failed", "usable", "silent", "unclear"]
    action: Literal["queue", "retry", "cancel", "remove"]


class Edit(Body):
    revision: str = Field(pattern="^[0-9a-f]{64}$")
    segment: int = Field(ge=0, le=511)
    text: str = Field(min_length=1, max_length=2048)


def open_jobs(root, config, archive, daily):
    from .jobs import Jobs
    return Jobs(root, config.mode, archive, Path("/inbox"), Path("/results"),
                on_remove=daily.remove, on_change=daily.changed)


@contextmanager
def services(state, directory, config):
    health = Health(directory)
    health.thread.start()
    receiver = state.recorder
    receiver.health = health
    daily = state.daily = Daily(directory, state.archive, health)
    state.jobs = jobs = None
    state.matching = None
    state.ai_fault = False
    try:
        receiver.start()
        try:
            if config.ai:
                try:
                    jobs = open_jobs(directory, config, state.archive, daily)
                    daily.enable(jobs)
                    jobs.start()
                    daily.start()
                    state.jobs = jobs
                    state.matching = jobs.matching
                except Exception:
                    # Missing model infrastructure must never take down the radio.
                    state.ai_fault = True
                    with suppress(Exception):
                        daily.close()
                    if jobs:
                        with suppress(Exception):
                            jobs.close()
                        jobs = None
                    daily.jobs = None
            yield
        finally:
            # Save the last call first. Optional work gets an early signal to
            # stop, but must never use up the recorder's shutdown time.
            daily.stop.set()
            daily.wake.set()
            if jobs:
                jobs.stop.set()
            try:
                receiver.close()
            finally:
                with suppress(Exception):
                    daily.close()
                if jobs:
                    with suppress(Exception):
                        jobs.close()
    finally:
        health.close()


@contextmanager
def validated():
    try:
        yield
    except Conflict:
        raise HTTPException(409, "Source or approval changed. Review again.") from None
    except KeyError:
        raise HTTPException(404, "Source unavailable") from None
    except (ValueError, OverflowError):
        raise HTTPException(422, "Check selection, capacity and input") from None
    except BlockingIOError:
        raise HTTPException(429, "Busy") from None
    except (OSError, sqlite3.Error):
        raise HTTPException(503, "Local storage temporarily unavailable") from None


def attach(app: FastAPI):
    s = app.state

    def require():
        if not s.jobs:
            raise HTTPException(409, "Local processing unavailable")
        return s.jobs

    def snapshot():
        """Current settings, schedule and the revision that identifies both.

        The first half covers settings, the second the schedule. Stopping needs
        only the first, so a fault in the Daily database cannot prevent it.
        """
        from .contract import ENGINE_VERSION
        jobs = require()
        with jobs.lock:
            state = dict(enabled=True, fault=s.daily.fault, engine=ENGINE_VERSION, **jobs.status())
            seen = half(jobs.scope, jobs.settings, jobs.decision("settings"), jobs.halted)
            try:
                plan = s.daily.schedule()
                planned = half(plan["enabled"], plan["clock"], jobs.decision("schedule"))
            except (sqlite3.Error, OSError, ValueError):
                plan, planned, state["fault"] = None, "0" * 32, True
            return dict(state, schedule=plan, revision=seen + planned)

    def unchanged(current, body):
        if body.revision != current:
            raise Conflict

    def dates():
        today = chicago().date()
        return dict(today=today.isoformat(), yesterday=(today-timedelta(days=1)).isoformat())

    @app.get("/api/ai")
    def info():
        if not s.jobs:
            return dict(enabled=False, fault=s.ai_fault, **dates())
        try:
            state = snapshot()
        except (sqlite3.Error, OSError, ValueError):
            state = dict(enabled=False, fault=True)
        return state | dates()

    @app.post("/api/ai/settings")
    def configure(body: Settings):
        with validated():
            params = body.model_dump(exclude={"revision"}, exclude_none=True)
            if params.get("mode") == "off":
                params["summary"] = False
            jobs = require()
            with jobs.lock:
                try:
                    current = snapshot()
                except (OSError, sqlite3.Error):
                    if params.get("mode") == "off" or params.get("paused"):
                        jobs.halt()
                    raise
                # A request that only reduces processing. Anything else,
                # including an unchanged form, must match the schedule too.
                changed = {k: v for k, v in params.items() if v != jobs.settings[k]}
                stopping = (params.get("mode") == "off" or params == {"paused": True}
                            or changed and all((k, v) in (("paused", True), ("summary", False))
                                               for k, v in changed.items()))
                if stopping:
                    if body.revision[:32] != current["revision"][:32]:
                        raise Conflict
                elif current["schedule"] is None:
                    raise OSError("Schedule unavailable")
                else:
                    unchanged(current["revision"], body)
                if params.get("summary") and params.get("mode", jobs.settings["mode"]) == "off":
                    raise ValueError
                if params.get("summary") and not jobs.settings["summary"]:
                    # A prior failed clear must not silently re-arm an old schedule.
                    s.daily.clear()
                status = jobs.configure(params)
                if not status["settings"]["summary"]:
                    # Already off and saved. Old reports are hidden, and turning
                    # summaries on again requires this same clear to succeed.
                    with suppress(OSError, sqlite3.Error, ValueError):
                        s.daily.clear()
                # Take the reply under the same lock. It must never carry the
                # revision of another tab's later decision.
                saved = snapshot()
            return saved | dates()

    @app.post("/api/ai/schedule")
    def schedule(body: Schedule):
        with validated():
            with require().lock:
                current = snapshot()
                if current["schedule"] is None:
                    raise OSError("Schedule unavailable")
                unchanged(current["revision"], body)
                if body.enabled and not require().settings["summary"]:
                    raise ValueError
                return s.daily.schedule(body.enabled, body.clock)

    @app.post("/api/ai/backfill")
    def backfill(body: Backfill, request: Request):
        with validated():
            start, end = boundaries(body.first)[0], boundaries(body.last)[1]
            if end <= start or end - start > 367 * 86400:
                raise ValueError
            token = request.state.token
            return require().backfill(start, end, body.confirm, session=token,
                                      approval=body.approval, authorized=lambda: bool(s.auth.check(token)))

    @app.get("/api/transcript/{key}")
    def transcript(key: str):
        with validated():
            return require().transcript(key)

    @app.post("/api/transcript/{key}")
    def action(key: str, body: Action):
        with validated():
            return require().action(key, body.action, revision=body.revision, state=body.state)

    @app.post("/api/transcript/{key}/edit")
    def edit(key: str, body: Edit):
        with validated():
            return require().correct(key, body.segment, body.text, body.revision)

    @app.post("/api/daily")
    def daily(body: View):
        with validated():
            fields = body.model_dump(exclude={"day", "offset"}, exclude_none=True)
            filters = {k: v for k, v in fields.items() if v != ""}
            if body.channel:
                filters.pop("channel")
                channel = body.channel.model_dump()
                if channel["talkgroup"]:
                    channel = {k: channel[k] for k in ("system", "talkgroup")}
                if any(k in filters and filters[k] != v for k, v in channel.items()):
                    raise ValueError
                filters.update(channel)
            view = s.daily.view(body.day, filters, body.offset)
            state = s.recorder.snapshot()
            view.update(capturing=state["capturing"], pending=state["pending"])
            return view

    @app.post("/api/daily/generate")
    def generate(body: Report):
        with validated():
            status = require().status()
            if (not status["settings"]["summary"] or status["settings"]["mode"] == "off"
                    or "qwen" not in status["models"] or status["limited"]):
                raise HTTPException(409, "Enable local summaries and verify worker and storage")
            boundaries(body.day)
            with require().lock:
                unchanged(s.daily.revision(body.day), body)
                s.daily.generate(body.day)
            return {"state": "pending"}

    @app.post("/api/daily/remove")
    def remove(body: Report):
        with validated():
            boundaries(body.day)
            with require().lock:
                try:
                    unchanged(s.daily.revision(body.day), body)
                except (OSError, sqlite3.Error):
                    # Removing only needs the Jobs database. The report itself
                    # is unreadable, but a newer decision still wins.
                    if body.revision[:32] != s.daily.decision(body.day):
                        raise Conflict from None
                require().discard_summaries(body.day)
            return {"state": "removed"}
