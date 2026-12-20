"""Tests for device info built for the main receiver and its tuners."""

import logging
from types import SimpleNamespace

import pytest

from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceInfo

from custom_components.hdhomerun import (
    _VIA_DEVICE_ID_SUPPORTED,
    HDHomerunEntity,
    HDHomerunTunerEntity,
)
from custom_components.hdhomerun.pyhdhr.const import DiscoverMode


def _fields(info: DeviceInfo) -> dict:
    """Read fields from a dataclass (HA 2026.11+) or TypedDict device info."""
    return info.as_dict() if hasattr(info, "as_dict") else dict(info)


@pytest.mark.asyncio
async def test_device_info_is_built_without_deprecated_access(
    hass, config_entry, caplog
):
    """Main and tuner device infos link correctly and log no deprecations."""
    device = SimpleNamespace(
        base_url="http://192.0.2.1",
        discovery_method=DiscoverMode.HTTP,
        model="HDHR5-4US",
        installed_version="20261201",
    )
    coordinator = SimpleNamespace(data=device)
    description = SimpleNamespace(name="Tuner 0", translation_key=None)
    parent = dr.async_get(hass).async_get_or_create(
        config_entry_id=config_entry.entry_id, identifiers={("hdhomerun", "1234ABCD")}
    )

    main = HDHomerunEntity(config_entry, coordinator, description)
    tuner = HDHomerunTunerEntity(config_entry, coordinator, description)
    tuner.hass = hass
    tuner._device_name = "tuner0"

    with caplog.at_level(logging.WARNING):
        main_info = main.device_info
        tuner_info = tuner.device_info

    assert _fields(main_info)["identifiers"] == {("hdhomerun", "1234ABCD")}
    assert _fields(main_info)["sw_version"] == "20261201"
    tuner_fields = _fields(tuner_info)
    assert tuner_fields["identifiers"] == {("hdhomerun", "1234ABCD_tuner0")}
    if _VIA_DEVICE_ID_SUPPORTED:
        assert tuner_fields["via_device_id"] == parent.id
    else:
        assert tuner_fields["via_device"] == ("hdhomerun", "1234ABCD")
    assert "deprecated" not in caplog.text


@pytest.mark.asyncio
async def test_device_info_tolerates_missing_device(hass, config_entry):
    """Coordinator data can be None before the receiver is discovered."""
    coordinator = SimpleNamespace(data=None)
    description = SimpleNamespace(name="Tuner 0", translation_key=None)

    assert not _fields(HDHomerunEntity(config_entry, coordinator, description).device_info)
    tuner = HDHomerunTunerEntity(config_entry, coordinator, description)
    tuner.hass = hass
    tuner._device_name = "tuner0"
    assert _fields(tuner.device_info)["model"] == ""
