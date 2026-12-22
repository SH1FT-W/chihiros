"""What the lamp goes back to: after fading out, after the feeding light, after a restart, out of auto mode."""

from __future__ import annotations

import asyncio

from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
import pytest

from custom_components.chihiros.ble import ChihirosUnavailable
from custom_components.chihiros.const import DOMAIN

from .conftest import LIGHT_ADDR, FakeBluetooth, FakeDevices
from .test_extras import LIGHT, LNAME, L, call, curve, levels, tick
from .test_models import ADDR, curve_frames, setup

FEED = f"button.{L}_futterungslicht"
AUTO = f"switch.{L}_auto_modus"
SUN = f"switch.{L}_sonnenverlauf"
DAY = [
    {"time": "09:00", "red": 0, "green": 0, "blue": 0},
    {"time": "10:00", "red": 60, "green": 40, "blue": 20},
    {"time": "19:00"},
]


async def test_fade_out_keeps_last_mix(hass: HomeAssistant, light, devices: FakeDevices, freezer):
    """Off with a transition, then on: the mix from before, not the last barely lit step."""
    await call(hass, DOMAIN, "set_channels", {"entity_id": LIGHT, "red": 80, "green": 60, "blue": 40})
    await call(hass, "light", "turn_off", {"entity_id": LIGHT, "transition": 20})
    for _ in range(12):
        await tick(hass, freezer, 2)
    assert levels(devices) == {0: 0, 1: 0, 2: 0}
    await call(hass, "light", "turn_on", {"entity_id": LIGHT})
    assert levels(devices) == {0: 80, 1: 60, 2: 40}


async def test_fade_in_remembers_target(hass: HomeAssistant, light, devices: FakeDevices, freezer):
    await call(hass, DOMAIN, "set_channels", {"entity_id": LIGHT, "red": 0, "green": 0, "blue": 0})
    await call(hass, DOMAIN, "set_channels", {"entity_id": LIGHT, "red": 80, "green": 60, "blue": 40, "transition": 20})
    await call(hass, "light", "turn_off", {"entity_id": LIGHT})  # turned off halfway
    await call(hass, "light", "turn_on", {"entity_id": LIGHT})
    assert levels(devices) == {0: 80, 1: 60, 2: 40}


async def test_feeding_is_not_the_last_mix(hass: HomeAssistant, light, devices: FakeDevices, freezer):
    """Fed while the light was off: the next turn_on brings the old mix, not the feeding brightness."""
    await call(hass, DOMAIN, "set_channels", {"entity_id": LIGHT, "red": 20, "green": 10, "blue": 5})
    await call(hass, "light", "turn_off", {"entity_id": LIGHT})
    await call(hass, "button", "press", {"entity_id": FEED})
    await tick(hass, freezer, 15 * 60 + 1)
    assert hass.states.get(LIGHT).state == STATE_OFF
    await call(hass, "light", "turn_on", {"entity_id": LIGHT})
    assert levels(devices) == {0: 20, 1: 10, 2: 5}


async def test_feeding_out_of_auto_keeps_manual_mix(hass: HomeAssistant, light, devices: FakeDevices, freezer):
    await call(hass, DOMAIN, "set_channels", {"entity_id": LIGHT, "red": 20, "green": 10, "blue": 5})
    await call(hass, "switch", "turn_on", {"entity_id": AUTO})
    await call(hass, "button", "press", {"entity_id": FEED})
    await tick(hass, freezer, 15 * 60 + 1)
    assert hass.states.get(AUTO).state == STATE_ON
    await call(hass, "switch", "turn_off", {"entity_id": AUTO})
    assert levels(devices) == {0: 20, 1: 10, 2: 5}


@pytest.mark.parametrize("auto", [False, True])
async def test_feeding_ends_after_restart(hass: HomeAssistant, light, devices: FakeDevices, freezer, auto: bool):
    """Home Assistant restarts during the feeding light: it still ends, the lamp does not stay at 100 %."""
    await call(hass, DOMAIN, "set_channels", {"entity_id": LIGHT, "red": 20, "green": 10, "blue": 5})
    if auto:
        await call(hass, "switch", "turn_on", {"entity_id": AUTO})
    await call(hass, "button", "press", {"entity_id": FEED})
    until = hass.states.get(f"sensor.{L}_futterungslicht_bis").state
    assert await hass.config_entries.async_reload(light.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(f"sensor.{L}_futterungslicht_bis").state == until
    devices.clear()
    await tick(hass, freezer, 15 * 60 + 1)
    assert hass.states.get(AUTO).state == (STATE_ON if auto else STATE_OFF)
    if not auto:
        assert levels(devices) == {0: 20, 1: 10, 2: 5}
    assert hass.states.get(f"sensor.{L}_futterungslicht_bis").state == "unknown"


async def test_feeding_over_while_restarting(hass: HomeAssistant, light, devices: FakeDevices, freezer):
    """The feeding time ran out while Home Assistant was down: ended with the first contact, not during the start."""
    await call(hass, DOMAIN, "set_channels", {"entity_id": LIGHT, "red": 20, "green": 10, "blue": 5})
    await call(hass, "button", "press", {"entity_id": FEED})
    assert await hass.config_entries.async_unload(light.entry_id)
    freezer.tick(3600)
    devices.clear()
    assert await hass.config_entries.async_setup(light.entry_id)
    await hass.async_block_till_done()
    assert devices.sent == []
    await tick(hass, freezer, 91)
    assert levels(devices) == {0: 20, 1: 10, 2: 5}


async def test_feeding_end_retried_when_unreachable(hass: HomeAssistant, light, devices: FakeDevices, freezer):
    await call(hass, DOMAIN, "set_channels", {"entity_id": LIGHT, "red": 20, "green": 10, "blue": 5})
    await call(hass, "button", "press", {"entity_id": FEED})
    devices.offline = True
    await tick(hass, freezer, 15 * 60 + 1)
    devices.offline = False
    await tick(hass, freezer, 301)
    assert levels(devices) == {0: 20, 1: 10, 2: 5}


async def test_feeding_survives_short_absence(
    hass: HomeAssistant, light, devices: FakeDevices, bt: FakeBluetooth, freezer
):
    """Out of range for a moment while feeding: bright again, and it still ends."""
    await call(hass, DOMAIN, "set_channels", {"entity_id": LIGHT, "red": 20, "green": 10, "blue": 5})
    await call(hass, "button", "press", {"entity_id": FEED})
    bt.vanish(LIGHT_ADDR)
    bt.advertise(LIGHT_ADDR)
    await hass.async_block_till_done()
    assert levels(devices)[0] == 100
    await tick(hass, freezer, 15 * 60 + 1)
    assert levels(devices) == {0: 20, 1: 10, 2: 5}


@pytest.mark.parametrize("bad", [None, "x", {"auto": 1}, {"auto": True, "levels": [1]}, {"auto": True, "levels": None}])
async def test_broken_feeding_data_is_ignored(hass: HomeAssistant, light, devices: FakeDevices, bad: object):
    dev = light.runtime_data
    dev._load({"feeding": bad})
    assert dev._feed_restore is None and dev.feeding_until is None


async def _auto_at_half(hass: HomeAssistant, freezer) -> None:
    """09:30 local time: the schedule shows 30/20/10, the old manual mix was 90/0/0."""
    await hass.config.async_set_time_zone("Europe/Berlin")
    freezer.move_to("2030-10-07 07:30:00+00:00")
    await call(hass, DOMAIN, "set_channels", {"entity_id": LIGHT, "red": 90, "green": 0, "blue": 0})
    await call(hass, DOMAIN, "set_auto_curve", {"entity_id": LIGHT, "points": DAY})


@pytest.mark.parametrize(
    ("domain", "service", "data", "expected"),
    [
        ("light", "turn_on", {"brightness": 153}, {0: 60, 1: 40, 2: 20}),
        ("light", "turn_on", {"rgb_color": [0, 255, 0]}, {0: 0, 1: 30, 2: 0}),
        (DOMAIN, "set_channels", {"blue": 50}, {0: 30, 1: 20, 2: 50}),
    ],
)
async def test_commands_start_from_schedule(
    hass: HomeAssistant, light, devices: FakeDevices, freezer, domain: str, service: str, data: dict, expected: dict
):
    """In auto mode a command changes what the lamp shows now, not the manual mix from some time ago."""
    await _auto_at_half(hass, freezer)
    await call(hass, domain, service, {"entity_id": LIGHT, **data})
    assert levels(devices) == expected


async def test_transition_out_of_auto(hass: HomeAssistant, light, devices: FakeDevices, freezer):
    """A transition is a transition in auto mode too, not a jump."""
    await _auto_at_half(hass, freezer)
    await call(hass, "light", "turn_off", {"entity_id": LIGHT, "transition": 20})
    assert levels(devices) == {0: 27, 1: 18, 2: 9}
    for _ in range(12):
        await tick(hass, freezer, 2)
    assert levels(devices) == {0: 0, 1: 0, 2: 0}


async def test_slider_out_of_auto_dims_once(hass: HomeAssistant, light, devices: FakeDevices, freezer):
    """Acclimatization at 50 %: the untouched channels stay as bright as they are, they are not dimmed twice."""
    await _auto_at_half(hass, freezer)
    await call(hass, "switch", "turn_on", {"entity_id": f"switch.{L}_eingewohnung"})
    assert hass.states.get(f"number.{L}_grun").state == "10"  # schedule 20 %, dimmed to half
    await call(hass, "number", "set_value", {"entity_id": f"number.{L}_rot", "value": 80})
    assert levels(devices) == {0: 40, 1: 10, 2: 5}


async def test_set_channels_needs_a_channel(hass: HomeAssistant, light, devices: FakeDevices):
    await call(hass, "switch", "turn_on", {"entity_id": AUTO})
    devices.clear()
    with pytest.raises(ServiceValidationError, match=r"mindestens einen Kanal|at least one channel"):
        await call(hass, DOMAIN, "set_channels", {"entity_id": LIGHT, "transition": 5})
    assert devices.sent == [] and hass.states.get(AUTO).state == STATE_ON


async def test_restore_retried_after_power_cut(
    hass: HomeAssistant, light, devices: FakeDevices, bt: FakeBluetooth, freezer
):
    """Back after a power cut, but the first try to restore fails (e.g. no free proxy slot): tried again."""
    await call(hass, DOMAIN, "set_channels", {"entity_id": LIGHT, "red": 40, "green": 30, "blue": 20})
    devices.offline = True
    bt.vanish(LIGHT_ADDR)
    bt.advertise(LIGHT_ADDR)
    await hass.async_block_till_done()
    devices.clear()
    devices.offline = False
    await tick(hass, freezer, 301)
    assert levels(devices) == {0: 40, 1: 30, 2: 20}
    devices.clear()
    await tick(hass, freezer, 301)
    assert levels(devices) == {}  # once is enough


async def test_nightly_schedule_retried(hass: HomeAssistant, light, devices: FakeDevices, freezer):
    """The nightly sun cycle rewrite failed: tried again, or the lamp could stay without a schedule for a day."""
    await call(hass, DOMAIN, "set_channels", {"entity_id": LIGHT, "red": 70, "green": 60, "blue": 50})
    await call(hass, "switch", "turn_on", {"entity_id": f"switch.{L}_sonnenverlauf"})
    devices.offline = True
    await tick(hass, freezer, 86400)
    devices.offline = False
    devices.clear()
    await tick(hass, freezer, 301)
    assert len(curve(devices)) == 18


async def test_command_drops_pending_retry(hass: HomeAssistant, light, devices: FakeDevices, freezer):
    """Taken over by hand before the retry: the light stays as set, no jump back to the schedule."""
    await call(hass, DOMAIN, "set_channels", {"entity_id": LIGHT, "red": 70, "green": 60, "blue": 50})
    await call(hass, "switch", "turn_on", {"entity_id": f"switch.{L}_sonnenverlauf"})
    devices.offline = True
    await tick(hass, freezer, 86400)
    with pytest.raises(HomeAssistantError):
        await call(hass, "switch", "turn_off", {"entity_id": AUTO})
    devices.offline = False
    await call(hass, DOMAIN, "set_channels", {"entity_id": LIGHT, "red": 5, "green": 5, "blue": 5})
    devices.clear()
    await tick(hass, freezer, 301)
    # The schedule itself is brought up to date, without switching to it and without touching the channels.
    assert levels(devices) == {} and [f for f in devices.frames(LNAME) if f[0] == 0x5A and f[5:7] == b"\x05\x03"] == []
    assert hass.states.get(AUTO).state == STATE_OFF


async def test_unchanged_counters_are_not_saved(hass: HomeAssistant, doser, devices: FakeDevices, freezer):
    """The pump is polled every 30 minutes: only new counters are written to disk."""
    dev = doser.runtime_data
    await tick(hass, freezer, 91)
    saves: list[int] = []
    original = dev.save
    dev.save = lambda: (saves.append(1), original())[1]
    await tick(hass, freezer, 1801)
    assert saves == []
    devices.total[0] += 5
    await tick(hass, freezer, 1801)
    assert saves


async def test_fade_continues_after_restart(hass: HomeAssistant, light, devices: FakeDevices, freezer):
    """A long evening fade and Home Assistant restarts halfway: the light still goes off, not dim all night."""
    await call(hass, DOMAIN, "set_channels", {"entity_id": LIGHT, "red": 80, "green": 60, "blue": 40})
    await call(hass, "light", "turn_off", {"entity_id": LIGHT, "transition": 3600})
    for _ in range(40):
        await tick(hass, freezer, 45)
    halfway = levels(devices)[0]
    assert 30 < halfway < 50
    assert await hass.config_entries.async_reload(light.entry_id)
    await hass.async_block_till_done()
    devices.clear()
    await tick(hass, freezer, 91)  # first contact, never during the start
    await tick(hass, freezer, 60)
    assert halfway - 5 < levels(devices)[0] < halfway
    for _ in range(45):
        await tick(hass, freezer, 45)
    assert levels(devices) == {0: 0, 1: 0, 2: 0}
    assert light.runtime_data._dump()["fade"] is None
    await call(hass, "light", "turn_on", {"entity_id": LIGHT})
    assert levels(devices) == {0: 80, 1: 60, 2: 40}


async def test_fade_over_while_restarting(hass: HomeAssistant, light, devices: FakeDevices, freezer):
    """Time ran out while Home Assistant was down; the first try to finish fails, the next one works."""
    await call(hass, DOMAIN, "set_channels", {"entity_id": LIGHT, "red": 80, "green": 60, "blue": 40})
    await call(hass, "light", "turn_off", {"entity_id": LIGHT, "transition": 600})
    assert await hass.config_entries.async_unload(light.entry_id)
    freezer.tick(3600)
    assert await hass.config_entries.async_setup(light.entry_id)
    await hass.async_block_till_done()
    devices.offline = True
    await tick(hass, freezer, 91)
    devices.offline = False
    await tick(hass, freezer, 301)
    assert levels(devices) == {0: 0, 1: 0, 2: 0}


async def test_command_after_restart_beats_fade(hass: HomeAssistant, light, devices: FakeDevices, freezer):
    await call(hass, DOMAIN, "set_channels", {"entity_id": LIGHT, "red": 80, "green": 60, "blue": 40})
    await call(hass, "light", "turn_off", {"entity_id": LIGHT, "transition": 600})
    assert await hass.config_entries.async_reload(light.entry_id)
    await hass.async_block_till_done()
    await call(hass, DOMAIN, "set_channels", {"entity_id": LIGHT, "red": 5, "green": 5, "blue": 5})
    await tick(hass, freezer, 1200)
    assert levels(devices) == {0: 5, 1: 5, 2: 5}


async def test_feeding_during_fade_goes_to_its_target(hass: HomeAssistant, light, devices: FakeDevices, freezer):
    await call(hass, DOMAIN, "set_channels", {"entity_id": LIGHT, "red": 80, "green": 60, "blue": 40})
    await call(hass, "light", "turn_off", {"entity_id": LIGHT, "transition": 600})
    await call(hass, "button", "press", {"entity_id": FEED})
    await tick(hass, freezer, 15 * 60 + 1)
    assert levels(devices) == {0: 0, 1: 0, 2: 0}


@pytest.mark.parametrize("bad", ["x", {}, {"levels": [1], "until": "2026-01-01T00:00:00+00:00"}, {"levels": [1, 2, 3]}])
async def test_broken_fade_data_is_ignored(hass: HomeAssistant, light, devices: FakeDevices, bad: object):
    light.runtime_data._load({"fade": bad})
    assert light.runtime_data._fade_goal is None


async def test_old_fade_is_dropped(hass: HomeAssistant, light, devices: FakeDevices, freezer):
    """Home Assistant was off for days: the light must not change because of a transition from back then."""
    await call(hass, DOMAIN, "set_channels", {"entity_id": LIGHT, "red": 80, "green": 60, "blue": 40})
    await call(hass, "light", "turn_off", {"entity_id": LIGHT, "transition": 600})
    assert await hass.config_entries.async_unload(light.entry_id)
    freezer.tick(3 * 86400)
    assert await hass.config_entries.async_setup(light.entry_id)
    await hass.async_block_till_done()
    assert light.runtime_data._fade_goal is None


def breaks_after(dev, count: int) -> None:
    """The connection drops after this many successful transfers."""
    real, sent = dev.send, 0

    async def send(frames, wait=0.5, *, retry=True):
        nonlocal sent
        sent += 1
        if sent > count:
            raise ChihirosUnavailable("gone")
        await real(frames, wait, retry=retry)

    dev.send = send


@pytest.mark.parametrize("how", ["setting", "nightly"])
async def test_erased_schedule_is_written_again(hass: HomeAssistant, light, devices: FakeDevices, freezer, how: str):
    """Dropped between erasing the schedule and writing the points: made up for, also after a restart."""
    await call(hass, DOMAIN, "set_channels", {"entity_id": LIGHT, "red": 70, "green": 60, "blue": 50})
    await call(hass, "switch", "turn_on", {"entity_id": SUN})
    dev = light.runtime_data
    breaks_after(dev, 1)
    if how == "setting":
        with pytest.raises(HomeAssistantError):
            await dev.async_set_setting("sun_ramp", 30)
    else:
        dev._nightly(None)
        await hass.async_block_till_done()
    assert await hass.config_entries.async_reload(light.entry_id)
    await hass.async_block_till_done()
    devices.clear()
    await tick(hass, freezer, 91)
    assert len(curve(devices)) == 18
    assert light.runtime_data._schedule_open is False and light.runtime_data._sun_due is False


async def test_manual_color_after_erased_schedule(hass: HomeAssistant, light, devices: FakeDevices, freezer):
    """A manual command meanwhile: the schedule is written again, but the lamp stays manual."""
    await call(hass, DOMAIN, "set_channels", {"entity_id": LIGHT, "red": 70, "green": 60, "blue": 50})
    await call(hass, "switch", "turn_on", {"entity_id": SUN})
    dev = light.runtime_data
    real = dev.send
    breaks_after(dev, 1)
    dev._nightly(None)
    await hass.async_block_till_done()
    dev.send = real
    await call(hass, "light", "turn_off", {"entity_id": LIGHT})
    devices.clear()
    await tick(hass, freezer, 301)
    assert len(curve(devices)) == 18
    assert dev.auto is False and dev.levels == (0, 0, 0) and levels(devices) == {}


@pytest.mark.parametrize("running", ["rewrite", "feeding"])
async def test_off_while_the_lamp_goes_to_auto(hass: HomeAssistant, light, devices: FakeDevices, freezer, running: str):
    """Off sent while a background task switches to the schedule: off wins and leaves auto mode in the lamp."""
    await call(hass, DOMAIN, "set_channels", {"entity_id": LIGHT, "red": 70, "green": 60, "blue": 50})
    await call(hass, "switch", "turn_on", {"entity_id": SUN})
    dev = light.runtime_data
    if running == "feeding":
        await call(hass, "button", "press", {"entity_id": FEED})
    real, lock, go = dev.send, asyncio.Lock(), asyncio.Event()

    async def one_at_a_time(frames, wait=0.5, *, retry=True):
        async with lock:
            await go.wait()
            await real(frames, wait, retry=retry)

    dev.send = one_at_a_time
    devices.clear()
    if running == "feeding":
        dev._feed_cancel()
        dev._feed_done(None)
    else:
        dev._nightly(None)
    for _ in range(50):
        await asyncio.sleep(0)
    off = hass.async_create_task(dev.async_set_levels((0, 0, 0)))
    for _ in range(50):
        await asyncio.sleep(0)
    go.set()
    await off
    await hass.async_block_till_done()
    assert dev.auto is False and dev.levels == (0, 0, 0)
    modes = [f[6] for f in devices.frames(LNAME) if f[0] == 0x5A and f[5] == 5 and f[6] in (3, 11)]
    assert modes[-1] == 11  # manual, not auto


async def test_lite_schedule_runs_after_power_cut_during_feeding(
    hass: HomeAssistant, devices: FakeDevices, bt, freezer
):
    """Lite controllers start their schedule after a power cut only when it is written again."""
    name = "DYNA2N0011"
    entry = await setup(hass, name)
    points = [{"time": "09:00", "white": 0}, {"time": "10:00", "white": 70}, {"time": "19:00", "white": 0}]
    await call(hass, DOMAIN, "set_auto_curve", {"entity_id": "light.dyna2n0011", "points": points})
    await entry.runtime_data.async_feed()
    bt.vanish(ADDR)
    freezer.tick(130)
    bt.advertise(ADDR)
    await hass.async_block_till_done()
    devices.clear()
    await tick(hass, freezer, 901)
    assert entry.runtime_data.auto is True and len(curve_frames(devices, name)) == 3
    await hass.config_entries.async_unload(entry.entry_id)
