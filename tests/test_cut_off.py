"""A dose that went out is counted whatever cuts the caller off; Lite lamps after a power cut during feeding."""

from __future__ import annotations

import asyncio
import dataclasses
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
import pytest

from custom_components.chihiros import ble
from custom_components.chihiros.const import DOMAIN

from .conftest import LIGHT_ADDR, FakeBluetooth, FakeDevices, doser_entry
from .test_ble import make_client
from .test_extras import LIGHT, call, curve, tick
from .test_overlap import FEED, P1


@pytest.fixture
async def pump(hass: HomeAssistant, bt: FakeBluetooth):
    """The dosing pump with the real connection layer above a fake Bluetooth client."""
    client = make_client()
    with (
        patch.object(ble.bluetooth, "async_ble_device_from_address", return_value=MagicMock()),
        patch.object(ble, "establish_connection", AsyncMock(return_value=client)),
        patch.object(ble.ChihirosLink, "_arm_idle", lambda self: None),
    ):
        entry = doser_entry()
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        yield entry, client
        await hass.config_entries.async_unload(entry.entry_id)


def doses(client: MagicMock) -> int:
    frames = [c.args[1] for c in client.write_gatt_char.await_args_list]
    return sum(f[0] == 0xA5 and f[5] == 0x1B for f in frames)


async def until_dosed(client: MagicMock) -> None:
    for _ in range(500):
        if doses(client):
            return
        await asyncio.sleep(0.01)
    raise AssertionError("nothing dosed")


async def test_dose_counted_when_the_reload_runs_out_of_time(hass: HomeAssistant, pump):
    """No "please send it again" for a dose that is out: that would double it."""
    entry, client = pump
    dev = entry.runtime_data
    dev.stop_wait = 0.2
    dose = hass.async_create_background_task(dev.async_dose(1, 2.0), "dose")
    await until_dosed(client)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await dose  # no error
    assert doses(client) == 1
    assert entry.runtime_data is not dev
    assert entry.runtime_data.pumps[0].total_ml == 2.0


async def test_dose_counted_when_the_caller_is_cancelled(hass: HomeAssistant, pump):
    """A stopped script, or Home Assistant shutting down."""
    entry, client = pump
    dose = hass.async_create_background_task(entry.runtime_data.async_dose(1, 2.0), "dose")
    await until_dosed(client)
    dose.cancel()
    with pytest.raises(asyncio.CancelledError):
        await dose
    assert doses(client) == 1
    assert entry.runtime_data.pumps[0].total_ml == 2.0


async def test_dose_not_counted_when_cancelled_before_it_went_out(hass: HomeAssistant, pump):
    entry, client = pump
    dev = entry.runtime_data
    await dev.async_dose(1, 2.0)  # an earlier one must not be taken for this one

    async def hang(*_: object) -> None:
        await asyncio.sleep(3600)

    client.write_gatt_char.side_effect = hang
    dose = hass.async_create_background_task(dev.async_dose(1, 3.0), "dose")
    await asyncio.sleep(0.05)
    dose.cancel()
    with pytest.raises(asyncio.CancelledError):
        await dose
    client.write_gatt_char.side_effect = None
    assert dev.pumps[0].total_ml == 2.0


async def feed_a_lite_lamp(hass: HomeAssistant, light) -> None:
    dev = light.runtime_data
    dev.lite = True
    dev.model = dataclasses.replace(dev.model, sea_led=False)  # cannot be asked for its schedule
    await call(hass, DOMAIN, "set_auto_curve", {"entity_id": LIGHT, "points": P1})
    await call(hass, "button", "press", FEED)


async def test_lite_gets_its_schedule_after_a_power_cut_during_feeding(
    hass: HomeAssistant, light, devices: FakeDevices, bt: FakeBluetooth, freezer
):
    await feed_a_lite_lamp(hass, light)
    await tick(hass, freezer, 180)
    bt.vanish(LIGHT_ADDR)
    bt.advertise(LIGHT_ADDR)
    await hass.async_block_till_done(wait_background_tasks=True)
    devices.clear()
    await tick(hass, freezer, 15 * 60)
    for _ in range(2):
        await hass.async_block_till_done(wait_background_tasks=True)
        await tick(hass, freezer, 301)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert curve(devices)


async def test_feeding_alone_does_not_write_the_schedule_at_night(
    hass: HomeAssistant, light, devices: FakeDevices, freezer
):
    """It may have been changed in the app since."""
    freezer.move_to(dt_util.now().replace(hour=12, minute=0))
    await feed_a_lite_lamp(hass, light)
    await tick(hass, freezer, 15 * 60 + 1)
    await hass.async_block_till_done(wait_background_tasks=True)
    devices.clear()
    for _ in range(16):
        await tick(hass, freezer, 3600)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert not curve(devices)
