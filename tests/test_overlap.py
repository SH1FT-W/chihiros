"""Commands that fail, overlap or are cut off: the lamp ends up with what was wanted, whatever the order."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime, timedelta
import os
import random
from typing import Any
from unittest.mock import patch

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
import pytest

from custom_components.chihiros.ble import ChihirosUnavailable
from custom_components.chihiros.const import DOMAIN

from .conftest import FakeDevices, light_entry
from .test_extras import LIGHT, LNAME, L, call, curve, levels, tick

FEED = {"entity_id": f"button.{L}_futterungslicht"}
AUTO = {"entity_id": f"switch.{L}_auto_modus"}
ACCLIM = {"entity_id": f"switch.{L}_eingewohnung"}
OFF = {"entity_id": LIGHT}
MANUAL = {"entity_id": LIGHT, "red": 70, "green": 60, "blue": 50}
P1 = [{"time": "09:00"}, {"time": "10:00", "red": 60, "green": 40, "blue": 20}, {"time": "19:00"}]
P2 = [{"time": "12:00"}, {"time": "13:00", "red": 30, "green": 30, "blue": 30}, {"time": "16:00"}]
WEEK = {"sunrise": "09:00", "sunset": "19:00", "ramp": 30, "red": 60, "green": 40, "blue": 20}
DAY = 86400


async def spin(n: int = 100) -> None:
    for _ in range(n):
        await asyncio.sleep(0)


def mode(devices: FakeDevices) -> int | None:
    """Last mode frame: 3 = plays the schedule, 11 = manual."""
    modes = [f[6] for f in devices.frames(LNAME) if f[0] == 0x5A and f[5] == 5 and f[6] in (3, 11)]
    return modes[-1] if modes else None


def reds(devices: FakeDevices) -> set[int]:
    return {v for *_, v in devices.red_curve or []}


def fails_after_delivery(dev: Any) -> Callable[[], None]:
    """Everything arrives, but is reported as failed (timeout while waiting)."""
    real = dev.send

    async def send(frames: Sequence[bytes], wait: float = 0.5, *, retry: bool = True) -> None:
        await real(frames, wait, retry=retry)
        raise ChihirosUnavailable("timed out after 40 s")

    dev.send = send

    def repair() -> None:
        dev.send = real

    return repair


@pytest.fixture
async def auto(hass: HomeAssistant, light, freezer):
    freezer.move_to(dt_util.now().replace(hour=12))  # not across the nightly calculation at 03:00
    await call(hass, DOMAIN, "set_auto_curve", {"entity_id": LIGHT, "points": P1})
    return light.runtime_data


# --- feeding light ---------------------------------------------------------------------------------


@pytest.mark.parametrize("what", ["off", "auto", "curve"])
async def test_failed_command_during_feeding(hass: HomeAssistant, auto, devices: FakeDevices, freezer, what: str):
    """Radio gone for a moment while the feeding light is on: it still ends."""
    await call(hass, "button", "press", FEED)
    devices.offline = True
    command = {
        "off": ("light", "turn_off", OFF),
        "auto": ("switch", "turn_on", AUTO),
        "curve": (DOMAIN, "set_auto_curve", {"entity_id": LIGHT, "points": P2}),
    }[what]
    with pytest.raises(HomeAssistantError):
        await call(hass, *command)
    devices.offline = False
    for _ in range(5):
        await tick(hass, freezer, 301)
    assert mode(devices) == 3 and auto.auto is True and auto.feeding_until is None


async def test_feeding_command_reported_as_failed(hass: HomeAssistant, auto, devices: FakeDevices, freezer):
    repair = fails_after_delivery(auto)
    with pytest.raises(HomeAssistantError):
        await call(hass, "button", "press", FEED)
    repair()
    assert max(levels(devices).values()) == 100
    await tick(hass, freezer, 301)
    assert mode(devices) == 3 and auto.auto is True


async def test_auto_off_during_feeding_is_not_full_brightness(hass: HomeAssistant, light, devices: FakeDevices):
    await call(hass, DOMAIN, "set_channels", MANUAL)
    await call(hass, "switch", "turn_on", AUTO)
    await call(hass, "button", "press", FEED)
    await call(hass, "switch", "turn_off", AUTO)
    assert levels(devices) == {0: 70, 1: 60, 2: 50}


async def test_failed_command_does_not_stop_a_fade(hass: HomeAssistant, light, devices: FakeDevices, freezer):
    await call(hass, DOMAIN, "set_channels", MANUAL)
    await call(hass, "light", "turn_off", {**OFF, "transition": 600})
    devices.offline = True
    with pytest.raises(HomeAssistantError):
        await call(hass, "switch", "turn_on", AUTO)
    devices.offline = False
    for _ in range(160):
        await tick(hass, freezer, 15)
    assert levels(devices) == {0: 0, 1: 0, 2: 0}


async def test_fade_reaches_its_target_after_a_radio_gap(hass: HomeAssistant, light, devices: FakeDevices, freezer):
    """The last steps do not get through: the target is sent once the lamp is back."""
    await call(hass, DOMAIN, "set_channels", MANUAL)
    await call(hass, "light", "turn_off", {**OFF, "transition": 60})
    await tick(hass, freezer, 5)
    devices.offline = True
    for _ in range(40):
        await tick(hass, freezer, 5)
    assert levels(devices)[0] > 0 and light.runtime_data._fade_goal is not None
    devices.offline = False
    for _ in range(3):
        await tick(hass, freezer, 301)
    assert levels(devices) == {0: 0, 1: 0, 2: 0} and light.runtime_data._fade_goal is None


# --- overlapping writes ----------------------------------------------------------------------------


@pytest.mark.parametrize("steps", [5, 50, 110])
@pytest.mark.parametrize("kind", ["curve", "weekday"])
async def test_new_schedule_during_a_rewrite(
    hass: HomeAssistant, auto, devices: FakeDevices, freezer, kind: str, steps: int
):
    """The new schedule wins, never a mixture of both."""
    real, link = auto.send, asyncio.Lock()

    async def send(frames: Sequence[bytes], wait: float = 0.5, *, retry: bool = True) -> None:
        async with link:
            await real(frames, wait, retry=retry)
            await spin(int(wait * 100))

    auto.send = send
    auto._schedule_open = True
    auto._sync_again(None)
    await spin(steps)
    if kind == "curve":
        await call(hass, DOMAIN, "set_auto_curve", {"entity_id": LIGHT, "points": P2})
    else:
        await call(hass, DOMAIN, "set_weekday_schedule", {"entity_id": LIGHT, "settings": [WEEK]})
    await hass.async_block_till_done(wait_background_tasks=True)
    for _ in range(3):
        await tick(hass, freezer, DAY)
    times = sorted((h, m) for h, m, _ in devices.red_curve or [])
    if kind == "curve":
        assert auto.curve[0][0] == 720 and times == [(12, 0), (13, 0), (16, 0)]
    else:
        assert auto.weekday_settings and not auto.curve and times == []


# --- the schedule in the lamp is the wanted one ----------------------------------------------------


@pytest.mark.parametrize("meanwhile", ["manual", "feeding"])
async def test_dimming_ends_outside_auto(hass: HomeAssistant, auto, devices: FakeDevices, freezer, meanwhile: str):
    """Acclimatization off in manual mode or during feeding: the schedule in the lamp must not stay dimmed."""
    await call(hass, "switch", "turn_on", ACCLIM)
    assert max(reds(devices)) == 30
    if meanwhile == "manual":
        await call(hass, DOMAIN, "set_channels", MANUAL)
    else:
        await call(hass, "button", "press", FEED)
    await call(hass, "switch", "turn_off", ACCLIM)
    if meanwhile == "manual":
        assert auto.auto is False and mode(devices) == 11  # written without switching to it
        await call(hass, "switch", "turn_on", AUTO)
    await tick(hass, freezer, 15 * 60 + 1)
    assert auto.auto is True and max(reds(devices)) == 60


async def test_last_night_missed_then_manual_then_auto(hass: HomeAssistant, auto, devices: FakeDevices, freezer):
    await call(hass, "number", "set_value", {"entity_id": f"number.{L}_eingewohnung_dauer_wochen", "value": 1})
    await call(hass, "switch", "turn_on", ACCLIM)
    devices.offline = True
    await tick(hass, freezer, 8 * DAY)
    devices.offline = False
    await call(hass, DOMAIN, "set_channels", MANUAL)
    await call(hass, "switch", "turn_on", AUTO)
    assert auto.settings.acclim_on is False and max(reds(devices)) == 60


async def test_stopped_in_the_pause_after_erasing(hass: HomeAssistant, auto, devices: FakeDevices, freezer, light):
    """Home Assistant reloads between erasing and writing: the next start writes the schedule."""
    real, erased = auto.link.send, asyncio.Event()

    async def send(frames: Sequence[bytes], wait: float = 0.5, *, retry: bool = True) -> None:
        await real(frames, wait, retry=retry)
        if frames[0][5:7] == b"\x05\x05":
            erased.set()
            await asyncio.Event().wait()

    auto.link.send = send
    auto.lite = True  # rewrites its schedule when it comes back after a power cut
    auto._on_came_back()
    await erased.wait()
    reload = hass.async_create_task(hass.config_entries.async_reload(light.entry_id))
    await spin()
    freezer.tick(11)  # unloading does not wait for ever
    assert await reload
    await hass.async_block_till_done()
    assert devices.red_curve == []
    await tick(hass, freezer, 91)
    assert max(reds(devices)) == 60 and light.runtime_data.auto is True


async def test_erased_but_reported_as_failed(hass: HomeAssistant, auto, devices: FakeDevices, freezer):
    """The new schedule was refused with an error: the one from before comes back."""
    repair = fails_after_delivery(auto)
    with pytest.raises(HomeAssistantError):
        await call(hass, DOMAIN, "set_auto_curve", {"entity_id": LIGHT, "points": P2})
    repair()
    assert devices.red_curve == []
    await tick(hass, freezer, 301)
    assert max(reds(devices)) == 60 and auto.auto is True


async def test_swallowed_points_without_activating(hass: HomeAssistant, light, devices: FakeDevices):
    devices.drop_after_reset = 3
    await call(hass, DOMAIN, "set_auto_curve", {"entity_id": LIGHT, "points": P1, "activate": False})
    assert len(set(devices.red_curve or [])) == 3 and light.runtime_data.auto is False


async def test_swallowed_points_are_tried_again_later(hass: HomeAssistant, auto, devices: FakeDevices, freezer):
    """Not confirmed: again after 1 h and 2 h, then once per night until the lamp has it."""
    freezer.move_to((dt_util.now() + timedelta(days=1)).replace(hour=4, minute=0, second=0))
    await tick(hass, freezer, 1)  # the night just skipped
    answer = devices._answer
    devices._answer = lambda link, f: None if f[0] == 0x5A and f[5] == 6 else answer(link, f)
    await call(hass, DOMAIN, "set_auto_curve", {"entity_id": LIGHT, "points": P2})
    devices.clear()
    writes = []
    for minute in range(5, 48 * 60, 5):
        await tick(hass, freezer, 300)
        if curve(devices):
            writes.append(minute // 60)
            devices.clear()
    assert writes == [1, 3, 23, 47]
    devices._answer = answer
    await call(hass, "switch", "turn_on", AUTO)
    assert max(reds(devices)) == 30 and auto._schedule_open is False


async def test_confirmed_schedule_is_not_written_again(hass: HomeAssistant, auto, devices: FakeDevices, freezer):
    devices.clear()
    for _ in range(12 * 24):
        await tick(hass, freezer, 300)
    assert curve(devices) == []


# --- random run ------------------------------------------------------------------------------------


class Lamp:
    """Plays what arrives, frame by frame; transfers can fail before, in the middle of or after delivery."""

    def __init__(self, rng: random.Random) -> None:
        self.rng = rng
        self.lock = asyncio.Lock()
        self.trouble = 0.0
        self.auto = False
        self.levels = {0: 0, 1: 0, 2: 0}
        self.curve: dict[tuple[int, int, int], int] = {}
        self.weekdays = 0
        self.erased = 0
        self.app: dict[tuple[int, int, int], int] | None = None  # the schedule was changed in the app
        self.may_replace_app: Callable[[], bool] = lambda: True
        self.closed: set[Any] = set()  # connections of unloaded coordinators
        self.wrong: list[str] = []

    async def send(self, link: Any, frames: Sequence[bytes], wait: float = 0.5, *, retry: bool = True) -> None:
        if link in self.closed:
            self.wrong.append("sent after unloading")
        async with self.lock:
            await spin(self.rng.randrange(6))
            arrives = len(frames)
            failed = self.rng.random() < self.trouble
            if failed:
                arrives = self.rng.choice([0, self.rng.randrange(len(frames) + 1), len(frames)])
            for frame in frames[:arrives]:
                self.take(link, bytes(frame))
                if self.rng.random() < 0.2:
                    await asyncio.sleep(0)
            await spin(self.rng.randrange(int(wait * 20) + 1))
            if failed:
                raise ChihirosUnavailable("gone")

    def take(self, link: Any, f: bytes) -> None:
        if f[0] == 0xA5 and f[5] == 25:
            self.weekdays += 1
        if f[0] != 0x5A:
            return
        if f[5] == 5 and f[6] == 5:
            if self.app and not self.may_replace_app():
                self.wrong.append("change from the app overwritten")
            self.curve, self.weekdays, self.app = {}, 0, None
            self.erased += 1
        elif f[5] == 5 and f[6] in (3, 11):
            self.auto = f[6] == 3
        elif f[5] == 6:
            if self.app:
                self.wrong.append("mixed with the change from the app")
            self.curve[f[6], f[7], f[8]] = f[9]
        elif f[5] == 7:
            self.levels[f[6]] = f[7]
        elif f[5] == 4:
            snap = bytearray([0x5B, 0x17, 0x30, 0, 2, 0xFE]) + bytes(19)
            red = [(h, m, v) for (ch, h, m), v in self.curve.items() if ch == 0][:8]
            for point in red:
                snap += bytes(point)
            link._on_notification(bytes(snap + bytes(3 * (8 - len(red)))))


SEEDS = range(*map(int, os.environ.get("CHIHIROS_SEEDS", "0-12").split("-")))  # "12-1000" for a long run


@pytest.mark.parametrize("seed", SEEDS)
async def test_random_commands_radio_errors_and_restarts(hass: HomeAssistant, bt, freezer, seed: int):
    """Overlapping commands on a bad connection with restarts; then the radio is fine and everything settles."""
    rng = random.Random(seed)
    # From 03:30 local time on: the dimming of the day changes at midnight, the lamp gets it at 03:00.
    freezer.move_to(datetime(2026, 12, 22, 11, 30, tzinfo=UTC) + timedelta(minutes=seed % 300))
    lamp = Lamp(rng)

    async def send(self: Any, frames: Sequence[bytes], wait: float = 0.5, *, retry: bool = True) -> None:
        await lamp.send(self, frames, wait, retry=retry)

    with patch("custom_components.chihiros.ble.ChihirosLink.send", send):
        entry = light_entry()
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        outcome: list[tuple[str, bool]] = []  # in the order the commands were given
        running: set[asyncio.Task[None]] = set()
        points = [
            [(540, (0, 0, 0)), (600, (60, 40, 20)), (1140, (0, 0, 0))],
            [(720, (0, 0, 0)), (780, (30, 30, 30)), (960, (0, 0, 0))],
        ]

        def give(name: str, command: Awaitable[None]) -> None:
            place = len(outcome)
            outcome.append((name, False))

            async def run() -> None:
                try:
                    await command
                except HomeAssistantError:
                    return
                outcome[place] = (name, True)

            task = hass.async_create_task(run())
            running.add(task)
            task.add_done_callback(running.discard)

        async def pause(seconds: float) -> None:
            freezer.tick(seconds)
            async_fire(hass)
            await spin(rng.randrange(120))

        async def reload() -> None:
            old = entry.runtime_data
            assert await hass.config_entries.async_reload(entry.entry_id)
            lamp.closed.add(old.link)
            assert entry.runtime_data is not old and old._sync_retry is None and old._feed_cancel is None

        def use_app() -> None:
            """Another schedule, set in the app while Home Assistant is not connected."""
            dev = entry.runtime_data
            if dev._lock.locked() or lamp.lock.locked():
                return
            unreadable = dev._attempt is not None and dev._attempt.red is None
            place = len(outcome)
            hour, value = rng.randrange(1, 20), rng.randrange(70, 80)
            lamp.app = {(ch, hour + i, 7): v for ch in range(3) for i, v in enumerate((0, value, 0))}
            lamp.curve, lamp.weekdays = dict(lamp.app), 0
            outcome.append(("app", True))

            def allowed() -> bool:
                now = entry.runtime_data
                # May wait for the end of a feeding light.
                later = any(n in ("setting", "sun") for n, _ in outcome[place:])
                return unreadable or later or now._pending > 0 or now.settings.sun_on or now.settings.acclim_on

            lamp.may_replace_app = allowed

        for _ in range(rng.randrange(5, 30)):
            dev = entry.runtime_data
            lamp.trouble = rng.choice([0.0, 0.0, 0.3, 0.6, 1.0])
            pick = rng.randrange(16)
            if pick == 0:
                give("levels", dev.async_set_levels((0, 0, 0)))
            elif pick == 1:
                give("levels", dev.async_set_levels((rng.randrange(1, 101), 50, 10)))
            elif pick == 2:
                give("levels", dev.async_set_levels((rng.randrange(101), 5, 5), rng.choice([20.0, 900.0])))
            elif pick == 3:
                give("auto", dev.async_set_auto(True))
            elif pick == 4:
                give("manual", dev.async_set_auto(False))
            elif pick == 5:
                give("feed", dev.async_feed())
            elif pick == 6:
                give("curve", dev.async_set_curve(rng.choice(points), True))
            elif pick == 7:
                give("curve_only", dev.async_set_curve(rng.choice(points), False))
            elif pick == 8:
                give("week", dev.async_set_weekday_schedule([{**WEEK, "sunrise": 540, "sunset": 1140}]))
            elif pick == 9:
                give("setting", dev.async_set_setting("acclim_on", rng.random() < 0.5))
            elif pick == 10:
                bt.vanish(dev.address)
                bt.advertise(dev.address)
            elif pick == 11:
                await reload()
            elif pick >= 14:
                use_app()
            elif pick == 12 and seed % 2:
                give("sun", dev.async_set_setting("sun_on", rng.random() < 0.7))
            else:
                dev._nightly(None)
            if running and rng.random() < 0.2:
                await spin(rng.randrange(40))
                await reload()
            await pause(rng.choice([0, 0, 0, 1, 30, 301, 1000]))
        # The radio is fine again.
        lamp.trouble = 0.0
        while running:
            await pause(1)
        dev = entry.runtime_data
        for _ in range(110):  # a transition takes one of its up to 100 steps per tick
            await pause(15)
        for _ in range(50):
            await pause(301)
            await spin(200)
        await hass.async_block_till_done()

        assert dev._feed_restore is None and dev._fade_goal is None and dev._pending == 0
        assert lamp.wrong == []
        assert dev._sun_due is False or dev._hold
        assert not dev._schedule_waiting and dev._light_due is False and dev._sync_retry is None
        factor = dev._device_levels
        used_app = any(n == "app" for n, _ in outcome)
        if lamp.app:
            assert lamp.curve == lamp.app
        elif dev._hold:  # cannot be read and not finished in time: the user knows
            shown = ir.async_get(hass).async_get_issue(DOMAIN, f"schedule_{entry.entry_id}")
            assert (shown is not None) is (dev._attempt is not None)
        elif dev.curve:
            wanted = {(ch, *divmod(t, 60)): factor(lv)[ch] for t, lv in dev.curve for ch in range(3)}
            wire = {(dev.model.wire[ch], h, m): v for (ch, h, m), v in wanted.items()}
            assert dev._schedule_open is False
            assert lamp.curve == wire and lamp.weekdays == 0
        elif dev.weekday_settings and dev.auto:
            assert lamp.weekdays == 1 and lamp.curve == {}
        # Mode and channels: certain unless the last command that touches them was reported as failed.
        light_commands = [(n, ok) for n, ok in outcome if n in ("levels", "auto", "manual", "curve", "week")]
        with_sun = any(n == "sun" for n, _ in outcome)  # switches to auto on its own, also at night
        if light_commands and light_commands[-1][1] and not with_sun and not used_app:
            assert dev.auto is (light_commands[-1][0] in ("auto", "curve", "week"))
            assert lamp.auto is dev.auto
            if not dev.auto:
                assert lamp.levels == dict(zip(dev.model.wire, factor(dev.levels), strict=True))
        # Settled: nothing is written any more.
        before = lamp.erased
        for _ in range(60):
            await pause(60)
            await spin(50)
        assert lamp.erased == before
        await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


def async_fire(hass: HomeAssistant) -> None:
    from pytest_homeassistant_custom_component.common import async_fire_time_changed

    async_fire_time_changed(hass)
