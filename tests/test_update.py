"""Firmware installation behavior without updating a real receiver."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import aiohttp
import pytest
from homeassistant.components.update import UpdateEntityDescription
from homeassistant.exceptions import HomeAssistantError

from custom_components.hdhomerun import update


@pytest.fixture
def firmware(monkeypatch):
    """Create an update entity with short deadlines and an offline receiver."""
    monkeypatch.setattr(update, "INSTALL_POLL_SECS", 0)
    monkeypatch.setattr(update, "INSTALL_TIMEOUT_SECS", 0.05)
    monkeypatch.setattr(update, "INSTALL_REQUEST_TIMEOUT_SECS", 0.02, raising=False)
    monkeypatch.setattr(update, "INSTALL_REFRESH_TIMEOUT_SECS", 0.02, raising=False)
    device = SimpleNamespace(
        installed_version="20260326", latest_version="20261224",
        async_upgrade_install=AsyncMock(),
        async_get_firmware_version=AsyncMock(return_value="20261224"),
    )

    async def refresh():
        device.installed_version = "20261224"
        device.latest_version = None

    coordinator = SimpleNamespace(data=device, async_refresh=AsyncMock(side_effect=refresh))
    entity = update.HDHomerunUpdate(
        config_entry=SimpleNamespace(unique_id="1234ABCD"),
        coordinator=coordinator,
        description=UpdateEntityDescription(key="", name="Update", translation_key="update"),
    )
    entity.async_write_ha_state = Mock()
    return entity, device, coordinator


@pytest.mark.asyncio
@pytest.mark.parametrize("probes", [
    ["20261224"],
    ["20260326", TimeoutError(), "20261224"],
    [TimeoutError(), "20260326", aiohttp.ClientConnectionError(), "20260326", "20261224"],
])
async def test_install_waits_for_target_despite_transient_failures(firmware, probes):
    """Wait for the offered version, even after a missed request and old firmware."""
    entity, device, _ = firmware
    device.async_get_firmware_version.side_effect = probes
    await entity.async_install(None, False)
    assert entity.installed_version == "20261224"
    assert entity.latest_version == "20261224"
    assert entity.in_progress is False


@pytest.mark.asyncio
@pytest.mark.parametrize("reported", ["20260326", "20261107", None, TimeoutError()])
async def test_install_never_claims_success_without_target(firmware, reported):
    """A reachable or missing receiver cannot report success on the wrong version."""
    entity, device, _ = firmware
    if isinstance(reported, Exception):
        device.async_get_firmware_version.side_effect = reported
    else:
        device.async_get_firmware_version.return_value = reported
    with pytest.raises(HomeAssistantError) as error:
        await entity.async_install(None, False)
    assert error.value.translation_key == "firmware_install_timeout"
    assert entity.installed_version == "20260326"
    assert entity.in_progress is False


@pytest.mark.asyncio
@pytest.mark.parametrize("stage,key", [
    ("post", "firmware_request_uncertain"),
    ("refresh", "firmware_refresh_failed"),
])
async def test_install_bounds_requests_outside_probe_loop(firmware, stage, key):
    """Bound the initial request and the refresh after a successful probe."""
    entity, device, coordinator = firmware

    async def stall():
        await asyncio.Future()

    request = device.async_upgrade_install if stage == "post" else coordinator.async_refresh
    request.side_effect = stall
    async with asyncio.timeout(0.5):
        with pytest.raises(HomeAssistantError) as error:
            await entity.async_install(None, False)
    assert error.value.translation_key == key
    assert device.async_upgrade_install.await_count == 1
    assert entity.in_progress is False


@pytest.mark.asyncio
async def test_install_reports_rejection_without_retrying(firmware):
    """Surface an HTTP rejection without issuing a second installation request."""
    entity, device, _ = firmware
    device.async_upgrade_install.side_effect = aiohttp.ClientResponseError(
        Mock(real_url="http://receiver.invalid/system.post"), (), status=403,
    )
    with pytest.raises(HomeAssistantError) as error:
        await entity.async_install(None, False)
    assert error.value.translation_key == "firmware_request_rejected"
    assert device.async_upgrade_install.await_count == 1
    assert entity.in_progress is False


@pytest.mark.asyncio
@pytest.mark.parametrize("available", [False, True])
async def test_install_rejects_missing_device_or_update(firmware, available):
    """Require an available receiver with a firmware offer before installing."""
    entity, device, coordinator = firmware
    if available:
        device.latest_version = None
    else:
        coordinator.data = None
    with pytest.raises(HomeAssistantError):
        await entity.async_install(None, False)
    device.async_upgrade_install.assert_not_awaited()


@pytest.mark.asyncio
async def test_install_rejects_duplicates_and_clears_progress_on_cancel(firmware):
    """Reject a second installation and clear the first one's cancelled progress."""
    entity, device, _ = firmware
    started = asyncio.Event()

    async def stall():
        started.set()
        await asyncio.Future()

    device.async_upgrade_install.side_effect = stall
    first = asyncio.create_task(entity.async_install(None, False))
    try:
        await started.wait()
        assert entity.in_progress is True
        with pytest.raises(HomeAssistantError):
            await entity.async_install(None, False)
        assert device.async_upgrade_install.await_count == 1
    finally:
        first.cancel()
        with pytest.raises(asyncio.CancelledError):
            await first
    assert entity.in_progress is False


@pytest.mark.asyncio
async def test_install_through_ha_service_and_receiver_http(hass, config_entry, monkeypatch):
    """Exercise the real service, update entity, coordinator and HTTP client together."""
    import logging
    import shutil
    from pathlib import Path

    from aiohttp import web
    from aiohttp.test_utils import TestServer
    from homeassistant import auth, loader
    from homeassistant.components import update as ha_update
    from homeassistant.config_entries import ConfigEntryState, current_entry
    from homeassistant.helpers import frame
    from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
    from homeassistant.setup import async_setup_component

    from custom_components.hdhomerun.const import CONF_DATA_COORDINATOR_GENERAL, DOMAIN
    from custom_components.hdhomerun.pyhdhr.const import DiscoverMode
    from custom_components.hdhomerun.pyhdhr.device import HDHomeRunDevice

    monkeypatch.setattr(update, "INSTALL_POLL_SECS", 0)
    requests = []
    probes = 0

    async def install(request):
        assert dict(request.query) == {"upgrade": "install"}
        requests.append(request.method)
        return web.Response(text="Installing")

    async def discover(request):
        nonlocal probes
        probes += 1
        if probes == 1:
            return web.Response(status=503)
        return web.json_response({
            "FirmwareVersion": "20260326" if probes == 2 else "20261224",
            "BaseURL": str(request.url.origin()),
            "ModelNumber": "HDHR Test", "DeviceID": "1234ABCD",
        })

    app = web.Application()
    app.router.add_post("/system.post", install)
    app.router.add_get("/discover.json", discover)
    async with TestServer(app) as server, aiohttp.ClientSession() as session:
        device = HDHomeRunDevice(f"{server.host}:{server.port}", DiscoverMode.HTTP)
        device._session = session
        device._raw_details["discover"] = {
            "FirmwareVersion": "20260326", "UpgradeAvailable": "20261224",
            "BaseURL": str(server.make_url("/")).rstrip("/"),
        }

        async def refresh():
            await device.async_gather_details()
            return device

        coordinator = DataUpdateCoordinator(
            hass, logging.getLogger(__name__), name="firmware test",
            config_entry=config_entry, update_method=refresh,
        )
        coordinator.async_set_updated_data(device)
        hass.data[DOMAIN] = {config_entry.entry_id: {CONF_DATA_COORDINATOR_GENERAL: coordinator}}
        await hass.async_add_executor_job(
            shutil.copytree, Path(update.__file__).parent,
            Path(hass.config.config_dir) / "custom_components" / DOMAIN,
        )
        loader.async_setup(hass)
        frame.async_setup(hass)
        hass.auth = await auth.auth_manager_from_config(hass, [], [])
        assert await async_setup_component(hass, "update", {})
        # The shared routes are unrelated to this platform; its coordinator is ready.
        hass.config.components.add(DOMAIN)
        config_entry._async_set_state(hass, ConfigEntryState.SETUP_IN_PROGRESS, None)
        token = current_entry.set(config_entry)
        try:
            await ha_update.async_setup_entry(hass, config_entry)
        finally:
            current_entry.reset(token)
        states = hass.states.async_all("update")
        assert len(states) == 1
        entity_id = states[0].entity_id
        assert states[0].attributes["installed_version"] == "20260326"
        await hass.services.async_call("update", "install", {"entity_id": entity_id}, blocking=True)
        state = hass.states.get(entity_id)
        assert state.state == "off"
        assert state.attributes["installed_version"] == "20261224"
        assert state.attributes["in_progress"] is False
        assert requests == ["POST"]
        assert probes >= 4
        await ha_update.async_unload_entry(hass, config_entry)
