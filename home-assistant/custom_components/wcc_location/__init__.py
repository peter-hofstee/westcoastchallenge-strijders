"""Public read-only WCC location and separately authenticated GPS updates."""

import asyncio
import hmac
import json
import logging
import re
import time

from aiohttp import web
import voluptuous as vol

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.http import HomeAssistantView
from homeassistant.helpers.storage import Store
from homeassistant.helpers.typing import ConfigType

from .position import Position, validate_position

DOMAIN = "wcc_location"
LOGGER = logging.getLogger(__name__)
CONFIG_SCHEMA = vol.Schema(
    {
        DOMAIN: vol.Schema(
            {vol.Required("write_token"): vol.All(str, vol.Match(r"^[A-Za-z0-9_-]{32,128}$"))}
        )
    },
    extra=vol.ALLOW_EXTRA,
)


class LocationView(HomeAssistantView):
    url = "/api/wcc/location"
    name = "api:wcc:location"
    requires_auth = False
    # Only this public endpoint uses HA's built-in CORS, not the rest of HA.
    cors_allowed = True
    max_body_size = 2048

    def __init__(
        self, store: Store[Position], token: str, position: Position | None
    ) -> None:
        self.store = store
        self.token = token.encode("ascii")
        self.position = position
        self.lock = asyncio.Lock()

    async def get(self, request: web.Request) -> web.Response:
        return self.json(self.position, headers={"Cache-Control": "no-store"})

    async def post(self, request: web.Request) -> web.Response:
        authorization = request.headers.get("Authorization", "")
        if not re.fullmatch(r"WCC [A-Za-z0-9_-]{32,128}", authorization) or not hmac.compare_digest(
            authorization[4:].encode("ascii"), self.token
        ):
            return self.json_message("Invalid WCC write key.", 401)
        try:
            data = validate_position(await request.json())
        except (ValueError, UnicodeDecodeError):
            return self.json_message("Invalid GPS position.", 400)
        except web.HTTPRequestEntityTooLarge:
            return self.json_message("Location payload too large.", 413)
        now = time.time()
        if not now - 600 <= data["at"] <= now + 120:
            return self.json_message("GPS timestamp is not current.", 400)
        async with self.lock:
            if self.position:
                if data == self.position:
                    return self.json(self.position, headers={"Cache-Control": "no-store"})
                if data["at"] <= self.position["at"]:
                    return self.json_message("A newer team position is already stored.", 409)
            try:
                await self.store.async_save(data)
            except (HomeAssistantError, OSError):
                LOGGER.exception("WCC team position could not be saved")
                return self.json_message("Position was not saved.", 503)
            self.position = data
        return self.json(data, headers={"Cache-Control": "no-store"})


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    store = Store[Position](hass, 1, DOMAIN)
    saved = await store.async_load()
    position = validate_position(saved) if saved is not None else None
    hass.http.register_view(LocationView(store, config[DOMAIN]["write_token"], position))
    return True
