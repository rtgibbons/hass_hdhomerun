"""Maintenance buttons for the optional programme guide."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceInfo

from .const import DOMAIN
from .epg import EPGProxy


class EPGButton(ButtonEntity):
    """Authenticated EPG maintenance action."""

    _attr_has_entity_name = True

    def __init__(self, entry: ConfigEntry, proxy: EPGProxy, action: str) -> None:
        """Bind a maintenance button to the entry's cache."""
        self.proxy = proxy
        self.action = action
        self._attr_unique_id = f"{entry.unique_id}::epg::{action}"
        self._attr_translation_key = f"epg_{action}"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, entry.unique_id)})

    async def async_press(self) -> None:
        """Refresh or revoke the previous URL."""
        if self.action == "refresh":
            if not await self.proxy.refresh():
                raise HomeAssistantError(
                    "EPG refresh failed; see the EPG status sensor",
                    translation_domain=DOMAIN,
                    translation_key="epg_refresh_failed",
                )
        else:
            await self.proxy.rotate(self.hass.data[DOMAIN]["_epg_tokens"])


def build_epg_buttons(entry: ConfigEntry, proxy: EPGProxy) -> list[EPGButton]:
    """Build the refresh and URL rotation buttons for an enabled guide."""
    return [EPGButton(entry, proxy, "refresh"), EPGButton(entry, proxy, "rotate")]
