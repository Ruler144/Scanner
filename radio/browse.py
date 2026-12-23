"""Private, filter-bound archive windows. All search text stays in POST bodies."""
import hmac
import json
import secrets
import sqlite3
import struct
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

PAGE = 50
# SQLite rowid ceiling, unrounded float64 UTC time, full opaque call ID.
_ANCHOR = struct.Struct("!Qd16s")


class _Input(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", str_max_length=120)


class Channel(_Input):
    kind: Literal["trunked", "conventional", "unknown"]
    name: str
    system: str
    talkgroup: str
    hz: int | None = Field(ge=1, le=2_000_000_000)
    department: str
    modulation: str


class HistoryGroup(Channel):
    # All identity fields are required, even when blank or null.
    start: int = Field(ge=0, le=99_999_999_999, multiple_of=3600)
    through: int | None = Field(default=None, ge=0, le=2**63 - 1)


class Filters(_Input):
    start: str = ""
    end: str = ""
    source: Literal["", "demo", "hardware"] = ""
    system: str = ""
    name: str = ""
    talkgroup: str = ""
    kind: Literal["", "trunked", "conventional", "unknown"] = ""
    hz: int | None = Field(default=None, ge=1, le=2_000_000_000)
    unit: str = ""
    bookmarked: bool = False
    uncertain: bool = False
    channel: Channel | None = None
    group: HistoryGroup | None = None
    phrase: str = ""


class Browse(_Input):
    filters: Filters
    cursor: str = Field(default="", max_length=128, pattern="^(?:[a-f0-9]{128})?$")
    check: bool = False


def attach(app: FastAPI, instant) -> None:
    # Fresh key per process. Cursor signatures also bind the browser session
    # and all filters, including the phrase. Neither is returned in the token.
    key = secrets.token_bytes(32)

    @app.post("/api/browse")
    def browse(body: Browse, request: Request):
        archive = app.state.archive
        filters = body.filters
        context = json.dumps([request.state.csrf, filters.model_dump()], sort_keys=True).encode()

        def signed(payload):
            return payload + hmac.digest(key, context + payload, "sha256")

        current = archive.tail()
        through, anchor = current, None
        if body.cursor:
            token = bytes.fromhex(body.cursor)
            payload = token[:_ANCHOR.size]
            if not hmac.compare_digest(token, signed(payload)):
                raise HTTPException(422, "Invalid cursor")
            through, start, raw_id = _ANCHOR.unpack(payload)
            anchor = (start, raw_id.hex())
        elif body.check:
            raise HTTPException(422, "Missing cursor")
        elif filters.group and filters.group.through is not None:
            through = min(current, filters.group.through)

        params = filters.model_dump(exclude={"phrase"})
        for bound in ("start", "end"):
            params[bound] = instant(params[bound])
        if params["start"] is not None and params["end"] is not None and params["start"] >= params["end"]:
            raise HTTPException(422, "Invalid time range")
        phrase = filters.phrase.strip()
        matching = getattr(app.state, "matching", None)
        if phrase and matching is None:
            raise HTTPException(409, "Transcripts unavailable")

        if body.check:
            if current == through:
                return {"arrivals": 0}
            params.update(since=through, through=current)
            anchor = None
        else:
            params["through"] = through

        # Consult derived data in small batches *outside* the archive lock.
        # The returned anchor always describes the oldest displayed match.
        arrivals, items = 0, []
        limit = 128 if phrase or body.check else PAGE + 1
        while True:
            rows = archive.search(**params, anchor=anchor, limit=limit)
            matches = rows
            if phrase and rows:
                try:
                    ids = matching(phrase, [r["id"] for r in rows])
                except (OSError, sqlite3.Error):
                    raise HTTPException(503, "Transcript search temporarily unavailable") from None
                matches = [row for row in rows if row["id"] in ids]
            if body.check:
                arrivals += len(matches)
            else:
                items.extend(matches)
                if len(items) > PAGE:
                    break
            if len(rows) < limit:
                break
            anchor = (rows[-1]["start"], rows[-1]["id"])
        if body.check:
            return {"arrivals": arrivals}

        more = len(items) > PAGE
        items = items[:PAGE]
        start, raw_id = (items[-1]["start"], bytes.fromhex(items[-1]["id"])) if items else (0, bytes(16))
        cursor = signed(_ANCHOR.pack(through, start, raw_id)).hex()
        return {"items": items, "cursor": cursor, "more": more}
