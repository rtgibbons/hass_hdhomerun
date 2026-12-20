"""Status and diagnostic sensors for the optional programme guide."""

from __future__ import annotations

from datetime import datetime, timezone

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import EntityCategory

from .const import CONF_DATA_COORDINATOR_GENERAL, DOMAIN
from .epg import EPGProxy


class EPGStatus(SensorEntity):
    """Guide health and UHF URL for an authenticated HA user."""

    _attr_has_entity_name = True
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = ["empty", "expired", "refresh_failed", "ready"]

    def __init__(self, entry: ConfigEntry, proxy: EPGProxy) -> None:
        """Bind the status entity to the entry's cache."""
        self.entry = entry
        self.proxy = proxy
        self._attr_unique_id = f"{entry.unique_id}::epg::status"
        self._attr_translation_key = "epg_status"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, entry.unique_id)})

    async def async_added_to_hass(self) -> None:
        """Listen for snapshot and token changes."""
        self.proxy.listeners.append(self.async_write_ha_state)
        self.async_on_remove(lambda: self.proxy.listeners.remove(self.async_write_ha_state))

    @property
    def native_value(self) -> str:
        """Show whether the cached guide is present and still covers now."""
        if not self.proxy.xml:
            return "empty"
        if datetime.fromisoformat(self.proxy.summary["coverage_end"]) < datetime.now(timezone.utc):
            return "expired"
        return "refresh_failed" if self.proxy.error else "ready"

    @property
    def extra_state_attributes(self) -> dict:
        """Expose URLs, cache age, coverage and lineup-to-XMLTV ID matches."""
        proxy = self.proxy
        base = self.hass.config.external_url or self.hass.config.internal_url or ""
        path = f"/api/hdhomerun/xmltv/{proxy.token}"
        attrs = {
            "url": f"{base.rstrip('/')}{path}",
            "gzip_url": f"{base.rstrip('/')}{path}.xml.gz",
            "m3u_url": f"{base.rstrip('/')}/api/hdhomerun/m3u/{proxy.token}",
            "fetched_at": proxy.fetched_at,
            "cache_age_hours": round((datetime.now(timezone.utc) - datetime.fromisoformat(proxy.fetched_at)).total_seconds() / 3600, 2) if proxy.fetched_at else None,
            "last_error_type": proxy.error,
            **proxy.summary,
        }
        device = self.hass.data[DOMAIN][self.entry.entry_id][CONF_DATA_COORDINATOR_GENERAL].data
        lineup = getattr(device, "channels", None) or []
        unmatched = [f"{channel.get('GuideNumber', '?')} {channel.get('GuideName', '')}" for channel in lineup
                     if proxy.index.match(channel.get("GuideNumber"), channel.get("GuideName")) is None]
        attrs["lineup_channels"] = len(lineup)
        attrs["lineup_name_matches"] = len(lineup) - len(unmatched)
        attrs["unmatched_lineup_examples"] = unmatched[:20]
        return attrs


class EPGDiagnostic(SensorEntity):
    """Expose guide freshness and refresh failure history."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self, entry: ConfigEntry, proxy: EPGProxy, description: SensorEntityDescription
    ) -> None:
        """Bind the diagnostic to the entry's guide cache."""
        self.proxy = proxy
        self.entity_description = description
        self._attr_unique_id = f"{entry.unique_id}::epg::{description.key}"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, entry.unique_id)})

    async def async_added_to_hass(self) -> None:
        """Update alongside the guide status and unsubscribe on removal."""
        self.proxy.listeners.append(self.async_write_ha_state)
        self.async_on_remove(lambda: self.proxy.listeners.remove(self.async_write_ha_state))

    @property
    def native_value(self) -> datetime | int | None:
        """Return a failure count or a time-zone-aware cached timestamp."""
        key = self.entity_description.key
        value = self.proxy.summary.get(key) if key == "coverage_end" else getattr(self.proxy, key)
        if self.entity_description.device_class == SensorDeviceClass.TIMESTAMP and value is not None:
            return datetime.fromisoformat(value)
        return value


def build_epg_sensors(entry: ConfigEntry, proxy: EPGProxy) -> list[SensorEntity]:
    """Build the status and diagnostic sensors for an enabled guide."""
    sensors: list[SensorEntity] = [EPGStatus(entry, proxy)]
    sensors.extend(
        EPGDiagnostic(entry, proxy, description)
        for description in (
            SensorEntityDescription(
                key="fetched_at",
                name="EPG Updated",
                translation_key="epg_updated",
                device_class=SensorDeviceClass.TIMESTAMP,
            ),
            SensorEntityDescription(
                key="coverage_end",
                name="EPG Coverage End",
                translation_key="epg_coverage_end",
                device_class=SensorDeviceClass.TIMESTAMP,
            ),
            SensorEntityDescription(
                key="consecutive_failures",
                name="EPG Consecutive Failures",
                translation_key="epg_consecutive_failures",
                icon="mdi:alert-circle-outline",
            ),
            SensorEntityDescription(
                key="last_failure",
                name="EPG Last Failure",
                translation_key="epg_last_failure",
                device_class=SensorDeviceClass.TIMESTAMP,
            ),
        )
    )
    return sensors
