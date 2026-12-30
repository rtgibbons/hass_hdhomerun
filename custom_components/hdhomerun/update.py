"""Update entities."""

# region #-- imports --#
from __future__ import annotations

import asyncio
from abc import ABC
from typing import Any

import aiohttp

from homeassistant.components.update import DOMAIN as ENTITY_DOMAIN
from homeassistant.components.update import (
    UpdateDeviceClass,
    UpdateEntity,
    UpdateEntityDescription,
    UpdateEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from . import HDHomerunEntity
from .const import CONF_DATA_COORDINATOR_GENERAL, DOMAIN
from .pyhdhr.const import DiscoverMode
from .pyhdhr.discover import HDHomeRunDevice

# Probes are short-lived; the receiver may keep serving old firmware while flashing.
INSTALL_POLL_SECS: int = 2
INSTALL_PROBE_TIMEOUT_SECS: int = 2
INSTALL_REQUEST_TIMEOUT_SECS: int = 10
INSTALL_REFRESH_TIMEOUT_SECS: int = 10
# Generous in case the device still has to download the release.
INSTALL_TIMEOUT_SECS: int = 10 * 60

# endregion


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the update entity."""
    coordinator_general: DataUpdateCoordinator[HDHomeRunDevice | None] = hass.data[
        DOMAIN
    ][config_entry.entry_id][CONF_DATA_COORDINATOR_GENERAL]

    # region #-- add default sensors --#
    update_entities: list[HDHomerunUpdate] = []

    if (
        coordinator_general.data is not None
        and coordinator_general.data.discovery_method is DiscoverMode.HTTP
    ):
        update_entities.append(
            HDHomerunUpdate(
                config_entry=config_entry,
                coordinator=coordinator_general,
                description=UpdateEntityDescription(
                    device_class=UpdateDeviceClass.FIRMWARE,
                    key="",
                    name="Update",
                    translation_key="update",
                ),
            )
        )
    # endregion

    async_add_entities(update_entities)


# region #-- update classes --#
class HDHomerunUpdate(HDHomerunEntity, UpdateEntity, ABC):
    """Representation of an HDHomeRun update entity."""

    _attr_supported_features = UpdateEntityFeature.INSTALL | UpdateEntityFeature.PROGRESS

    def __init__(
        self,
        config_entry: ConfigEntry,
        coordinator: DataUpdateCoordinator[HDHomeRunDevice | None],
        description: UpdateEntityDescription,
    ) -> None:
        """Initialise."""
        self.entity_domain = ENTITY_DOMAIN
        super().__init__(
            config_entry=config_entry,
            coordinator=coordinator,
            description=description,
        )

    async def async_install(
        self, version: str | None, backup: bool, **kwargs: Any
    ) -> None:
        """Install the pending firmware and wait for the device to report it."""
        if self.in_progress:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="firmware_install_in_progress"
            )
        device = self.coordinator.data
        if device is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="firmware_device_unavailable"
            )
        target: str | None = device.latest_version
        if not target:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="firmware_no_update"
            )

        self._attr_in_progress = True
        self.async_write_ha_state()
        try:
            try:
                # Never retry this POST: a lost response can mean it was accepted.
                async with asyncio.timeout(INSTALL_REQUEST_TIMEOUT_SECS):
                    await device.async_upgrade_install()
            except aiohttp.ClientResponseError as err:
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="firmware_request_rejected",
                    translation_placeholders={"status": str(err.status)},
                ) from err
            except (aiohttp.ClientError, TimeoutError) as err:
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="firmware_request_uncertain"
                ) from err

            try:
                async with asyncio.timeout(INSTALL_TIMEOUT_SECS):
                    while True:
                        await asyncio.sleep(INSTALL_POLL_SECS)
                        try:
                            reported = await device.async_get_firmware_version(
                                timeout=INSTALL_PROBE_TIMEOUT_SECS
                            )
                        except (aiohttp.ClientError, TimeoutError):
                            continue
                        if reported == target:
                            break
                        # Old firmware and missed probes do not prove a failed reboot.
            except TimeoutError as err:
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="firmware_install_timeout",
                    translation_placeholders={"version": target},
                ) from err

            try:
                # Even a successful probe does not guarantee the next request answers.
                async with asyncio.timeout(INSTALL_REFRESH_TIMEOUT_SECS):
                    await self.coordinator.async_refresh()
            except TimeoutError as err:
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="firmware_refresh_failed",
                    translation_placeholders={"version": target},
                ) from err
        finally:
            self._attr_in_progress = False
            self.async_write_ha_state()

    @property
    def in_progress(self) -> bool:
        """Report installation progress for the UI and duplicate service-call guard."""
        return self._attr_in_progress

    @property
    def installed_version(self) -> str | None:
        """Get the currently installed firmware version."""
        device = self.coordinator.data
        return device.installed_version if device is not None else None

    @property
    def latest_version(self) -> str | None:
        """Get the latest available version of the firmware.

        N.B. this is set to the currently installed version if not found
        """
        device = self.coordinator.data
        return (
            device.latest_version or self.installed_version
            if device is not None
            else self.installed_version
        )

    @property
    def release_url(self) -> str | None:
        """Get the URL to release notes."""
        return "https://www.silicondust.com/support/downloads/firmware-changelog/"


# endregion
