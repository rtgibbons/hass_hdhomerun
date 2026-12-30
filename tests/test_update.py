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
