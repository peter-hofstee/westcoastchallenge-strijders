"""Public read-only WCC location and separately authenticated GPS updates."""

import asyncio
from collections import deque
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import logging
import math
import re
import secrets
import time
from zoneinfo import ZoneInfo

from aiohttp import web
import voluptuous as vol

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.http import HomeAssistantView
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType

from .position import Position, validate_position  # noqa: F401

DOMAIN = "wcc_location"
LOGGER = logging.getLogger(__name__)
SUPPORTER_LIMIT = 60
SUPPORTER_MIN_INTERVAL = 15
SESSION_LIFETIME = 14 * 24 * 3600
AMSTERDAM = ZoneInfo("Europe/Amsterdam")
RACE_DAY_START = datetime(2026, 12, 12, tzinfo=timezone(timedelta(hours=1))).timestamp()
CONFIG_SCHEMA = vol.Schema(
    {
        DOMAIN: vol.Schema(
            {
                vol.Required("write_token"): vol.All(str, vol.Match(r"^[A-Za-z0-9_-]{32,128}$")),
                vol.Optional("login_password_hash"): vol.All(str, vol.Match(r"^[a-f0-9]{64}$")),
            }
        )
    },
    extra=vol.ALLOW_EXTRA,
)


def is_today(at: int, now: float) -> bool:
    return datetime.fromtimestamp(at, AMSTERDAM).date() == datetime.fromtimestamp(now, AMSTERDAM).date()


class LocationView(HomeAssistantView):
    url = "/api/wcc/location"
    name = "api:wcc:location"
    requires_auth = False
    # Only this public endpoint uses HA's built-in CORS, not the rest of HA.
    cors_allowed = True
    max_body_size = 2048

    def __init__(
        self, store: Store, token: str, positions: dict[str, Position] | None
    ) -> None:
        self.store = store
        self.token = token.encode("ascii")
        self.positions = positions or {}
        self.lock = asyncio.Lock()
        self.sessions: dict[str, float] = {}

    def authorized(self, request: web.Request) -> bool:
        authorization = request.headers.get("Authorization", "")
        if not re.fullmatch(r"WCC [A-Za-z0-9_-]{32,128}", authorization):
            return False
        token = authorization[4:]
        digest = hashlib.sha256(token.encode("ascii")).hexdigest()
        return hmac.compare_digest(token.encode("ascii"), self.token) or self.sessions.get(digest, 0) > time.time()

    def snapshot(self) -> dict | None:
        # Top level stays the newest team position so older apps keep working; supporters only appear in the list.
        now = time.time()
        current = [item for item in self.positions.values() if is_today(item["at"], now)]
        team = [item for item in current if item.get("role") != "supporter"]
        if not team:
            return None
        ordered = sorted(current, key=lambda item: item["at"], reverse=True)
        newest = max(team, key=lambda item: item["at"])
        return {**newest, "positions": ordered}

    async def get(self, request: web.Request) -> web.Response:
        return self.json(self.snapshot(), headers={"Cache-Control": "no-store"})

    async def post(self, request: web.Request) -> web.Response:
        try:
            data = validate_position(await request.json())
        except (ValueError, UnicodeDecodeError):
            return self.json_message("Invalid GPS position.", 400)
        except web.HTTPRequestEntityTooLarge:
            return self.json_message("Location payload too large.", 413)
        supporter = data.get("role") == "supporter"
        if not supporter:
            if not self.authorized(request):
                return self.json_message("Invalid WCC write key.", 401)
        now = time.time()
        if "simulated_at" in data and now >= RACE_DAY_START:
            return self.json_message("Simulation is disabled on race day.", 400)
        if not now - 600 <= data["at"] <= now + 120:
            return self.json_message("GPS timestamp is not current.", 400)
        # Supporters share a namespace of their own, so they can never overwrite a team member.
        key = ("supporter:" if supporter else "") + data.get("name", "").casefold()
        async with self.lock:
            current = {k: v for k, v in self.positions.items() if is_today(v["at"], now)}
            previous = current.get(key)
            if previous:
                if data == previous:
                    return self.json(previous, headers={"Cache-Control": "no-store"})
                if data["at"] <= previous["at"]:
                    return self.json_message("A newer position is already stored.", 409)
                if supporter and data["at"] - previous["at"] < SUPPORTER_MIN_INTERVAL:
                    return self.json_message("Supporter positions can be updated once per 15 seconds.", 429)
            if supporter:
                if key not in current and sum(1 for v in current.values() if v.get("role") == "supporter") >= SUPPORTER_LIMIT:
                    return self.json_message("Too many supporters are sharing a position.", 429)
            updated = {**current, key: data}
            try:
                await self.store.async_save({"positions": updated})
            except (HomeAssistantError, OSError):
                LOGGER.exception("WCC position could not be saved")
                return self.json_message("Position was not saved.", 503)
            self.positions = updated
        return self.json(data, headers={"Cache-Control": "no-store"})

    async def delete(self, request: web.Request) -> web.Response:
        if not self.authorized(request):
            return self.json_message("Invalid WCC write key.", 401)
        async with self.lock:
            try:
                await self.store.async_save({"positions": {}})
            except (HomeAssistantError, OSError):
                LOGGER.exception("WCC positions could not be cleared")
                return self.json_message("Positions were not cleared.", 503)
            self.positions = {}
        return self.json({"cleared": True}, headers={"Cache-Control": "no-store"})


class SessionView(HomeAssistantView):
    url = "/api/wcc/session"
    name = "api:wcc:session"
    requires_auth = False
    cors_allowed = True
    max_body_size = 2048

    def __init__(self, locations: LocationView, password_hash: str | None, store: Store) -> None:
        self.locations = locations
        self.password_hash = password_hash
        self.store = store
        self.lock = asyncio.Lock()
        self.attempts: deque[float] = deque()

    async def post(self, request: web.Request) -> web.Response:
        now = time.time()
        while self.attempts and self.attempts[0] <= now - 60:
            self.attempts.popleft()
        if len(self.attempts) >= 20:
            return self.json_message("Too many login attempts. Try again in a minute.", 429)
        self.attempts.append(now)
        if not self.password_hash:
            return self.json_message("Password login is not configured.", 503)
        try:
            data = await request.json()
        except (ValueError, UnicodeDecodeError):
            return self.json_message("Invalid login.", 400)
        except web.HTTPRequestEntityTooLarge:
            return self.json_message("Login payload too large.", 413)
        if not isinstance(data, dict):
            return self.json_message("Invalid login.", 400)
        name, password = data.get("name"), data.get("password")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,19}", name):
            return self.json_message("Invalid name.", 400)
        if not isinstance(password, str) or not 1 <= len(password) <= 128:
            return self.json_message("Invalid password.", 400)
        digest = hashlib.sha256(password.encode("utf-8")).hexdigest()
        if not hmac.compare_digest(digest, self.password_hash):
            return self.json_message("Invalid password.", 401)
        async with self.lock:
            sessions = {key: expiry for key, expiry in self.locations.sessions.items() if expiry > now}
            if len(sessions) >= 100:
                return self.json_message("Too many active sessions.", 429)
            token = secrets.token_urlsafe(32)
            expires = now + SESSION_LIFETIME
            sessions[hashlib.sha256(token.encode("ascii")).hexdigest()] = expires
            try:
                await self.store.async_save({"password_hash": self.password_hash, "sessions": sessions})
            except (HomeAssistantError, OSError):
                LOGGER.exception("WCC login could not be saved")
                return self.json_message("Login was not saved.", 503)
            self.locations.sessions = sessions
        return self.json({"token": token, "expires": expires}, headers={"Cache-Control": "no-store"})


def load_sessions(saved: object, password_hash: str | None) -> dict[str, float]:
    if saved is None:
        return {}
    if not isinstance(saved, dict) or not isinstance(saved.get("sessions"), dict):
        raise ValueError("Invalid stored WCC sessions.")
    if saved.get("password_hash") != password_hash or password_hash is None:
        LOGGER.info("Stored WCC logins invalidated because the login configuration changed")
        return {}
    now = time.time()
    sessions = {}
    for digest, expires in saved["sessions"].items():
        if (not isinstance(digest, str) or not re.fullmatch(r"[a-f0-9]{64}", digest)
                or isinstance(expires, bool) or not isinstance(expires, (int, float))
                or not math.isfinite(expires)):
            raise ValueError("Invalid stored WCC session.")
        if expires > now:
            sessions[digest] = expires
    return sessions


def load_positions(saved: object) -> dict[str, Position]:
    if saved is None:
        return {}
    if isinstance(saved, dict) and "positions" in saved:
        return {key: validate_position(value) for key, value in saved["positions"].items()}
    position = validate_position(saved)
    return {position.get("name", "").casefold(): position}


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    store = Store(hass, 1, DOMAIN)
    positions = load_positions(await store.async_load())
    locations = LocationView(store, config[DOMAIN]["write_token"], positions)
    password_hash = config[DOMAIN].get("login_password_hash")
    session_store = Store(hass, 1, DOMAIN + "_sessions")
    locations.sessions = load_sessions(await session_store.async_load(), password_hash)
    hass.http.register_view(locations)
    hass.http.register_view(SessionView(locations, password_hash, session_store))
    return True
