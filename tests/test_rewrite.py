"""The schedule got lost halfway: it is written again without getting in the way of anything else."""

from __future__ import annotations

import asyncio
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util
import pytest

from custom_components.chihiros.ble import ChihirosUnavailable
from custom_components.chihiros.const import DOMAIN

from .conftest import FakeDevices
from .test_extras import LIGHT, LNAME, L, call, curve, levels, tick

FEED = f"button.{L}_futterungslicht"
AUTO = f"switch.{L}_auto_modus"
MANUAL = {"entity_id": LIGHT, "red": 70, "green": 60, "blue": 50}
POINTS = [
    {"time": "09:00", "red": 0, "green": 0, "blue": 0},
    {"time": "10:00", "red": 60, "green": 40, "blue": 20},
    {"time": "19:00"},
]
WEEK = {"sunrise": "09:00", "sunset": "19:00", "ramp": 30, "red": 60, "green": 40, "blue": 20}


async def spin() -> None:
    for _ in range(150):
        await asyncio.sleep(0)


async def lose(dev: Any, command: Any, after: int = 1) -> None:
    """Run a command whose connection drops after `after` transfers."""
    real, sent = dev.send, 0

    async def send(frames, wait=0.5, *, retry=True):
        nonlocal sent
        sent += 1
        if sent > after:
            raise ChihirosUnavailable("gone")
        await real(frames, wait, retry=retry)

    dev.send = send
    with pytest.raises(HomeAssistantError):
        await command
    dev.send = real
    assert dev._schedule_open


@pytest.fixture
async def auto(hass: HomeAssistant, light, freezer):
    freezer.move_to(dt_util.now().replace(hour=12))  # not across the nightly calculation at 03:00
    await call(hass, DOMAIN, "set_channels", MANUAL)
    await call(hass, DOMAIN, "set_auto_curve", {"entity_id": LIGHT, "points": POINTS})
    return light.runtime_data


async def test_feeding_ends_before_the_rewrite(hass: HomeAssistant, auto, devices: FakeDevices, freezer):
    await lose(auto, auto.async_set_curve(list(auto.curve), activate=True))
    await call(hass, "button", "press", {"entity_id": FEED})
    devices.clear()
    await tick(hass, freezer, 301)
    assert not curve(devices) and auto.feeding_until is not None
    for _ in range(6):
        await tick(hass, freezer, 301)
    assert auto.auto is True and len(curve(devices)) == 9


async def test_fade_ends_before_the_rewrite(hass: HomeAssistant, auto, devices: FakeDevices, freezer):
    await lose(auto, auto.async_set_curve(list(auto.curve), activate=True))
    await call(hass, DOMAIN, "set_channels", MANUAL)
    await call(hass, "light", "turn_off", {"entity_id": LIGHT, "transition": 1200})
    for _ in range(150):
        await tick(hass, freezer, 18)
    assert levels(devices) == {0: 0, 1: 0, 2: 0}
    assert auto._schedule_open is False and auto._sync_retry is None


async def test_failed_setting_then_feeding(hass: HomeAssistant, auto, devices: FakeDevices, freezer):
    await call(hass, "switch", "turn_on", {"entity_id": f"switch.{L}_eingewohnung"})
    await lose(auto, auto.async_set_setting("acclim_start", 60))
    await call(hass, "button", "press", {"entity_id": FEED})
    devices.clear()
    for _ in range(8):
        await tick(hass, freezer, 301)
    assert len(curve(devices)) == 9 and auto._schedule_open is False


@pytest.mark.parametrize("kind", ["weekday", "curve"])
async def test_auto_on_writes_a_lost_schedule_first(
    hass: HomeAssistant, light, devices: FakeDevices, freezer, kind: str
):
    """Lost, then manual: switching auto on must not play an empty schedule."""
    dev = light.runtime_data
    if kind == "weekday":
        await call(hass, DOMAIN, "set_weekday_schedule", {"entity_id": LIGHT, "settings": [WEEK]})
        await lose(dev, dev.async_set_weekday_schedule(dev.weekday_settings), after=0)
    else:
        await call(hass, DOMAIN, "set_auto_curve", {"entity_id": LIGHT, "points": POINTS})
        await lose(dev, dev.async_set_curve(list(dev.curve), activate=True))
    await call(hass, DOMAIN, "set_channels", MANUAL)
    devices.clear()
    await call(hass, "switch", "turn_on", {"entity_id": AUTO})
    assert dev.auto is True and dev._schedule_open is False
    weekday = [f for f in devices.frames(LNAME) if f[0] == 0xA5 and f[5] == 25]
    assert len(weekday) == 1 if kind == "weekday" else len(curve(devices)) == 9


async def test_lost_weekday_schedule_waits_for_auto(hass: HomeAssistant, light, devices: FakeDevices, freezer):
    """In manual mode there is nothing to do: no endless writing."""
    await call(hass, DOMAIN, "set_weekday_schedule", {"entity_id": LIGHT, "settings": [WEEK]})
    dev = light.runtime_data
    await lose(dev, dev.async_set_weekday_schedule(dev.weekday_settings), after=0)
    await call(hass, DOMAIN, "set_channels", MANUAL)
    await tick(hass, freezer, 301)
    assert dev._sync_retry is None and dev._schedule_open is True


async def test_off_on_its_way_when_the_rewrite_starts(hass: HomeAssistant, auto, devices: FakeDevices, freezer):
    auto._schedule_open = True
    real, lock, go = auto.send, asyncio.Lock(), asyncio.Event()

    async def send(frames, wait=0.5, *, retry=True):
        async with lock:
            await go.wait()
            await real(frames, wait, retry=retry)

    auto.send = send
    off = hass.async_create_task(auto.async_set_levels((0, 0, 0)))
    await spin()
    auto._sync_again(None)
    await spin()
    go.set()
    await off
    await hass.async_block_till_done(wait_background_tasks=True)
    assert auto.auto is False
    await tick(hass, freezer, 301)
    assert auto.auto is False and auto._schedule_open is False
    assert levels(devices) == {0: 0, 1: 0, 2: 0}


async def test_off_queued_behind_a_rewrite(hass: HomeAssistant, auto, devices: FakeDevices, freezer):
    await call(hass, DOMAIN, "set_channels", MANUAL)
    auto._schedule_open = True
    real, lock, go = auto.send, asyncio.Lock(), asyncio.Event()

    async def send(frames, wait=0.5, *, retry=True):
        async with lock:
            await go.wait()
            await real(frames, wait, retry=retry)

    auto.send = send
    auto._sync_again(None)
    await spin()
    off = hass.async_create_task(auto.async_set_levels((0, 0, 0)))
    await spin()
    go.set()
    await off
    await hass.async_block_till_done(wait_background_tasks=True)
    assert auto.levels == (0, 0, 0) and levels(devices) == {0: 0, 1: 0, 2: 0}
