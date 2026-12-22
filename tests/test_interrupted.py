"""A command is cut off by a reload or the radio, and somebody may use the app before Home Assistant looks again."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
import contextlib
from typing import Any
from unittest.mock import AsyncMock, patch

from bleak.exc import BleakError
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import issue_registry as ir
import pytest

from custom_components.chihiros import async_remove_entry, ble
from custom_components.chihiros.ble import ChihirosUnavailable
from custom_components.chihiros.const import DOMAIN
from custom_components.chihiros.coordinator import DEVICE_LOCKS, ChihirosDevice

from .conftest import DOSER_ADDR, LIGHT_ADDR, FakeDevices
from .test_ble import link, make_client  # noqa: F401
from .test_extras import LIGHT, LNAME, PNAME, call, curve, levels, tick
from .test_overlap import ACCLIM, AUTO, FEED, MANUAL, P1, WEEK, auto, mode, reds, spin  # noqa: F401

NEW = [(720, (0, 0, 0)), (780, (30, 30, 30)), (960, (0, 0, 0))]
APP = [(8, 0, 0), (8, 20, 77), (20, 0, 0)]
LONG = [(60 * h, (h, h, h)) for h in range(1, 11)]


REAL_SEND = ble.ChihirosLink.send  # before the `devices` fixture replaces it


def is_erase(frames: Sequence[bytes]) -> bool:
    return frames[0][0] == 0x5A and frames[0][5:7] == b"\x05\x05"


def is_level(frames: Sequence[bytes]) -> bool:
    return any(f[0] == 0x5A and f[5] == 7 for f in frames)


def hold(dev: ChihirosDevice, match: Callable[[Sequence[bytes]], bool]) -> tuple[asyncio.Event, asyncio.Event]:
    """The first matching transfer hangs until `go`, then it arrives."""
    go, started, real = asyncio.Event(), asyncio.Event(), dev.link.send

    async def send(frames: Sequence[bytes], wait: float = 0.5, *, retry: bool = True) -> None:
        if not started.is_set() and match(frames):
            started.set()
            await go.wait()
        await real(frames, wait, retry=retry)

    dev.link.send = send
    return go, started


async def reload_during(hass: HomeAssistant, entry: Any, commands: list[Any], started: asyncio.Event, end: Any) -> Any:
    """Reload while the first command is on air. `end` lets the transfer finish or the time run out."""
    old = entry.runtime_data
    tasks = [hass.async_create_background_task(c, "command") for c in commands]
    await started.wait()
    await spin(5)
    reload = hass.async_create_background_task(hass.config_entries.async_reload(entry.entry_id), "reload")
    await spin(50)
    assert not reload.done()  # waits for the transfer
    end()
    assert await reload
    results = await asyncio.gather(*tasks, return_exceptions=True)
    await spin()
    assert entry.runtime_data is not old and old._stopping
    return results


def cut(dev: ChihirosDevice, after: int) -> Callable[[], None]:
    """The connection drops after `after` transfers."""
    real, sent = dev.link.send, 0

    async def send(frames: Sequence[bytes], wait: float = 0.5, *, retry: bool = True) -> None:
        nonlocal sent
        sent += 1
        if sent > after:
            raise ChihirosUnavailable("gone")
        await real(frames, wait, retry=retry)

    dev.link.send = send

    def repair() -> None:
        dev.link.send = real

    return repair


def out_of_reach(dev: ChihirosDevice) -> Callable[[], None]:
    """No proxy sees the device: certainly nothing is sent."""
    real = dev.link.send

    async def send(*_args: Any, **_kwargs: Any) -> None:
        err = ChihirosUnavailable("no Bluetooth adapter or proxy sees the device")
        err.untouched = True
        raise err

    dev.link.send = send

    def back() -> None:
        dev.link.send = real

    return back


def notices(hass: HomeAssistant) -> set[str]:
    return {i.translation_key for i in ir.async_get(hass).issues.values() if i.domain == DOMAIN}


# --- reload in the middle of a command -------------------------------------------------------------


async def test_reload_during_a_curve(hass: HomeAssistant, light, auto, devices: FakeDevices, freezer):  # noqa: F811
    """The command reports that it was broken off, and the schedule from before comes back."""
    go, started = hold(auto, is_erase)
    [result] = await reload_during(hass, light, [auto.async_set_curve(NEW, True)], started, go.set)
    assert isinstance(result, HomeAssistantError) and result.translation_key == "reloading"
    assert devices.red_curve == []
    await tick(hass, freezer, 91)
    assert max(reds(devices)) == 60 and mode(devices) == 3
    assert light.runtime_data._schedule_open is False


async def test_reload_during_a_command_that_hangs(hass: HomeAssistant, light, auto, devices: FakeDevices, freezer):  # noqa: F811
    """Unloading does not wait for ever, and the lock is free again."""
    _, started = hold(auto, is_erase)
    [result] = await reload_during(hass, light, [auto.async_set_curve(NEW, True)], started, lambda: freezer.tick(11))
    assert isinstance(result, HomeAssistantError) and result.translation_key == "reloading"
    assert not hass.data[DEVICE_LOCKS][LIGHT_ADDR].locked()
    await call(hass, DOMAIN, "set_channels", MANUAL)
    assert levels(devices) == {0: 70, 1: 60, 2: 50}


async def test_reload_at_the_start_of_a_fade(hass: HomeAssistant, light, devices: FakeDevices, freezer):
    """The old coordinator does not go on fading against the new one."""
    await call(hass, DOMAIN, "set_channels", MANUAL)
    dev = light.runtime_data
    go, started = hold(dev, is_level)
    await reload_during(hass, light, [dev.async_set_levels((0, 0, 0), 600)], started, go.set)
    await call(hass, DOMAIN, "set_channels", {"entity_id": LIGHT, "red": 90, "green": 90, "blue": 90})
    for _ in range(80):
        await tick(hass, freezer, 15)
    assert levels(devices)[0] == 90 and light.runtime_data.levels == (90, 90, 90)


async def test_reload_during_off(hass: HomeAssistant, light, devices: FakeDevices, freezer):
    """A command that got through is in the state the next coordinator loads."""
    await call(hass, DOMAIN, "set_channels", MANUAL)
    dev = light.runtime_data
    go, started = hold(dev, is_level)
    [result] = await reload_during(hass, light, [dev.async_set_levels((0, 0, 0))], started, go.set)
    assert result is None and levels(devices)[0] == 0 and light.runtime_data.levels == (0, 0, 0)


async def test_reload_with_a_feeding_light_waiting(hass: HomeAssistant, light, auto, devices: FakeDevices, freezer):  # noqa: F811
    """The waiting command does not start on the old coordinator: nobody would end the feeding light."""
    go, started = hold(auto, lambda frames: frames[0][5:7] == b"\x05\x03")
    first, second = await reload_during(hass, light, [auto.async_set_auto(True), auto.async_feed()], started, go.set)
    assert first is None and isinstance(second, HomeAssistantError)
    for _ in range(8):
        await tick(hass, freezer, 900)
    assert mode(devices) == 3 and light.runtime_data.feeding_until is None


async def test_reload_during_a_dose(hass: HomeAssistant, doser, devices: FakeDevices):
    dev = doser.runtime_data
    go, started = hold(dev, lambda frames: any(f[0] == 0xA5 and f[5] == 27 for f in frames))
    [result] = await reload_during(hass, doser, [dev.async_dose(1, 5.0)], started, go.set)
    assert result is None and len([f for f in devices.frames(PNAME) if f[5] == 27]) == 1
    assert doser.runtime_data.pumps[0].total_ml == 5.0 and dev._recheck is None


async def test_nothing_after_unloading(hass: HomeAssistant, light, auto, devices: FakeDevices, hass_storage):  # noqa: F811
    assert await hass.config_entries.async_unload(light.entry_id)
    devices.clear()
    stored = dict(hass_storage[f"{DOMAIN}.{light.entry_id}"]["data"])
    auto.auto = False
    auto.save()
    auto._sync_again(None)
    auto._arm_contact(1)
    auto._arm_fade_resume(1)
    auto._arm_feed_end(1)
    auto._settle()
    with pytest.raises(HomeAssistantError):
        await auto.async_set_levels((1, 1, 1))
    with pytest.raises(ChihirosUnavailable):
        await auto.async_refresh()
    await hass.async_block_till_done(wait_background_tasks=True)
    assert devices.sent == [] and hass_storage[f"{DOMAIN}.{light.entry_id}"]["data"] == stored
    assert auto._contact_timer is auto._fade_resume is auto._feed_cancel is auto._sync_retry is None
    assert not light._background_tasks and not hass.data[DEVICE_LOCKS][LIGHT_ADDR].locked()


async def test_setup_waits_for_the_previous_coordinator(hass: HomeAssistant, doser, devices: FakeDevices, freezer):
    """Should the lock ever be held for longer, setup is tried again later instead of hanging."""
    assert await hass.config_entries.async_unload(doser.entry_id)
    lock = hass.data[DEVICE_LOCKS][DOSER_ADDR]
    await lock.acquire()
    setup = hass.async_create_background_task(hass.config_entries.async_setup(doser.entry_id), "setup")
    await spin()
    assert not setup.done()
    freezer.tick(91)
    assert await setup is False
    lock.release()
    await tick(hass, freezer, 10)
    assert doser.runtime_data._stopping is False


# --- changes made in the app -----------------------------------------------------------------------


async def test_app_change_after_a_failed_command(hass: HomeAssistant, auto, devices: FakeDevices, freezer):  # noqa: F811
    repair = cut(auto, 1)
    with pytest.raises(HomeAssistantError):
        await auto.async_set_curve(NEW, True)
    repair()
    devices.red_curve = list(APP)
    for _ in range(3):
        await tick(hass, freezer, 86400)
    assert devices.red_curve == APP and auto._schedule_open is False and notices(hass) == set()


async def test_app_change_after_an_unconfirmed_write(hass: HomeAssistant, auto, devices: FakeDevices, freezer):  # noqa: F811
    devices.drop_after_reset = 10**6
    await auto.async_set_curve(NEW, True)
    devices.drop_after_reset = devices._dropping = 0
    devices.red_curve = list(APP)
    await tick(hass, freezer, 3601)
    assert devices.red_curve == APP and auto._schedule_open is False


@pytest.mark.parametrize("left", [[], [(12, 0, 0)], [(9, 0, 0), (10, 0, 60), (19, 0, 0)]])
async def test_own_leftovers_are_replaced(hass: HomeAssistant, auto, devices: FakeDevices, freezer, left: list):  # noqa: F811
    """Empty, half of the new schedule, or the old one because the erase command never arrived."""
    repair = cut(auto, 0 if len(left) == 3 else 1)
    with pytest.raises(HomeAssistantError):
        await auto.async_set_curve(NEW, True)
    repair()
    devices.red_curve = list(left)
    await tick(hass, freezer, 301)
    assert devices.red_curve == [(9, 0, 0), (10, 0, 60), (19, 0, 0)] and auto._schedule_open is False


async def test_half_schedule_survives_a_second_failure(hass: HomeAssistant, auto, devices: FakeDevices, freezer):  # noqa: F811
    """The rewrite fails too, before it erased anything: the half schedule is still our own, not one from the app."""
    await break_off(auto, "curve", 1)
    devices.red_curve = [(12, 0, 0)]
    repair = cut(auto, 1)  # the look at the lamp works, erasing does not
    await tick(hass, freezer, 301)
    repair()
    assert devices.red_curve == [(12, 0, 0)] and auto._schedule_open is True
    await tick(hass, freezer, 301)
    assert max(reds(devices)) == 60 and auto._schedule_open is False


async def test_nightly_calculation_missed_then_app_change(hass: HomeAssistant, auto, devices: FakeDevices, freezer):  # noqa: F811
    await call(hass, "switch", "turn_on", ACCLIM)
    devices.offline = True
    await tick(hass, freezer, 86400)
    devices.offline = False
    devices.red_curve = list(APP)
    await tick(hass, freezer, 301)
    assert devices.red_curve == APP


async def test_dropped_right_after_the_last_point(hass: HomeAssistant, auto, devices: FakeDevices, freezer):  # noqa: F811
    """Everything went out, only the answer is missing: looking is enough, nothing is erased again."""
    repair = cut(auto, 3)
    await auto.async_set_curve(NEW, True)
    repair()
    assert auto._schedule_open is True
    devices.clear()
    await tick(hass, freezer, 301)
    assert auto._schedule_open is False and curve(devices) == [] and max(reds(devices)) == 30


async def test_setting_changed_before_the_last_write_was_checked(hass: HomeAssistant, auto, devices, freezer):  # noqa: F811
    """What the lamp confirms afterwards is the schedule from before the change, not the wanted one."""
    repair = cut(auto, 3)
    await auto.async_set_curve(NEW, True)
    repair()
    back = out_of_reach(auto)
    with pytest.raises(HomeAssistantError):
        await auto.async_set_setting("acclim_on", True)
    back()
    await tick(hass, freezer, 31 * 60)
    assert reds(devices) == {0, 15} and auto._schedule_open is False


@pytest.mark.parametrize("kind", ["curve", "weekday"])
async def test_setting_changed_while_a_schedule_is_written(hass: HomeAssistant, auto, devices, kind: str):  # noqa: F811
    """The running write still has the old brightness, so the schedule is written once more."""
    go, started = hold(
        auto, lambda frames: frames[0][0] == (0x5A if kind == "curve" else 0xA5) and len(frames) in (9, 1)
    )
    points = NEW if kind == "curve" else None
    if points:
        command = auto.async_set_curve(points, True)
    else:
        command = auto.async_set_weekday_schedule([{**WEEK, "sunrise": 540, "sunset": 1140}])
    first = hass.async_create_background_task(command, "command")
    await started.wait()
    second = hass.async_create_background_task(auto.async_set_setting("acclim_on", True), "setting")
    await spin()
    devices.clear()
    go.set()
    await asyncio.gather(first, second)
    if points:
        assert reds(devices) == {0, 15}
    else:
        assert len([f for f in devices.frames(LNAME) if f[0] == 0xA5 and f[5] == 25]) == 2
    assert auto._schedule_open is False and auto._sync_retry is None


async def test_reload_after_a_setting_changed_meanwhile(hass: HomeAssistant, light, auto, devices, freezer):  # noqa: F811
    """The setting is stored, its command is broken off: the lamp still has to get it."""
    go, started = hold(auto, lambda frames: frames[0][5:7] == b"\x05\x03")  # the last transfer
    week = [{**WEEK, "sunrise": 540, "sunset": 1140}]
    commands = [auto.async_set_weekday_schedule(week), auto.async_set_setting("acclim_on", True)]
    first, second = await reload_during(hass, light, commands, started, go.set)
    assert first is None and isinstance(second, HomeAssistantError)
    assert light.runtime_data.settings.acclim_on is True and light.runtime_data._schedule_open is True


# --- lamps that cannot be read ---------------------------------------------------------------------


async def break_off(dev: Any, kind: str, after: int) -> None:
    repair = cut(dev, after)
    if kind == "weekday":
        command = dev.async_set_weekday_schedule([{**WEEK, "sunrise": 540, "sunset": 1140}])
    else:
        command = dev.async_set_curve(LONG if kind == "long" else NEW, True)
    with pytest.raises(HomeAssistantError):
        await command
    repair()


@pytest.mark.parametrize("kind", ["weekday", "long", "older"])
async def test_unreadable_lamp_is_finished_soon(hass: HomeAssistant, auto, devices: FakeDevices, freezer, kind: str):  # noqa: F811
    if kind == "older":
        auto.model = type("Old", (), {"sea_led": False, **{n: getattr(auto.model, n) for n in OLD}})()
    await break_off(auto, kind, 1)
    devices.clear()
    await tick(hass, freezer, 301)
    assert len(curve(devices)) == 9 and len(devices.red_curve) == 3
    assert auto._schedule_open is False and notices(hass) == set()


OLD = ("wire", "layout", "channel_names", "fan", "name")


@pytest.mark.parametrize("kind", ["weekday", "long"])
@pytest.mark.parametrize("why", ["late", "erase not confirmed"])
async def test_unreadable_lamp_is_left_alone(
    hass: HomeAssistant,
    light,
    auto,  # noqa: F811
    devices: FakeDevices,
    freezer,
    kind: str,
    why: str,
):
    """Too late or unclear: a repair notice instead of a write, until the user sends the schedule."""
    await break_off(auto, kind, 1 if why == "late" else 0)
    if why == "late":
        devices.offline = True
        await tick(hass, freezer, 31 * 60)
        devices.offline = False
    devices.clear()
    for _ in range(3):
        await tick(hass, freezer, 301)
    assert notices(hass) == {"schedule_incomplete"} and curve(devices) == []
    for _ in range(2):
        await tick(hass, freezer, 86400)
    assert await hass.config_entries.async_reload(light.entry_id)
    await tick(hass, freezer, 91)
    assert notices(hass) == {"schedule_incomplete"} and curve(devices) == []
    await call(hass, "switch", "turn_on", AUTO)
    assert max(reds(devices)) == 60 and notices(hass) == set()
    assert light.runtime_data._schedule_open is False


async def test_setting_does_not_switch_to_auto(hass: HomeAssistant, light, devices: FakeDevices):
    """A weekday schedule broke off, then manual: a setting must not write it, that would switch auto mode on."""
    dev = light.runtime_data
    await call(hass, DOMAIN, "set_weekday_schedule", {"entity_id": LIGHT, "settings": [WEEK]})
    await break_off(dev, "weekday", 0)
    await call(hass, DOMAIN, "set_channels", MANUAL)
    await call(hass, "switch", "turn_on", ACCLIM)
    assert dev.auto is False and mode(devices) == 11


async def test_setting_during_feeding_on_an_unreadable_lamp(hass: HomeAssistant, auto, devices: FakeDevices, freezer):  # noqa: F811
    """Postponed is not failed: the schedule is written after the feeding light."""
    await auto.async_set_curve(LONG, True)
    await call(hass, "button", "press", FEED)
    await call(hass, "switch", "turn_on", ACCLIM)
    devices.clear()
    await tick(hass, freezer, 15 * 60 + 1)
    assert auto.auto is True and auto._schedule_open is False and max(reds(devices)) == 5


async def test_first_channel_complete_the_others_unknown(hass: HomeAssistant, auto, devices: FakeDevices, freezer):  # noqa: F811
    """The lamp reports only its first channel: complete there says nothing about the rest."""
    await break_off(auto, "curve", 1)
    devices.red_curve = [(12, 0, 0), (13, 0, 30), (16, 0, 0)]
    devices.offline = True
    await tick(hass, freezer, 31 * 60)
    devices.offline = False
    await tick(hass, freezer, 301)
    assert notices(hass) == {"schedule_incomplete"} and max(reds(devices)) == 30


async def test_notice_goes_with_the_entry(hass: HomeAssistant, light, auto, devices: FakeDevices, freezer):  # noqa: F811
    await break_off(auto, "long", 0)
    await tick(hass, freezer, 301)
    assert notices(hass) == {"schedule_incomplete"}
    await async_remove_entry(hass, light)
    assert notices(hass) == set()


async def test_out_of_reach_is_not_a_broken_schedule(hass: HomeAssistant, auto, devices: FakeDevices, freezer):  # noqa: F811
    """No proxy sees the lamp: nothing was sent, so there is nothing to repair."""
    back = out_of_reach(auto)
    with pytest.raises(HomeAssistantError):
        await auto.async_set_curve(LONG, True)
    back()
    assert auto._schedule_open is False and auto._attempt is None and auto._sync_retry is None


async def test_lite_controller_out_of_reach_after_a_power_cut(hass: HomeAssistant, auto, devices, bt, freezer):  # noqa: F811
    """Its schedule only runs when it is written again, also if that takes more than one attempt."""
    auto.lite = True
    auto._lamp_red = None  # stored by an older version
    devices.clear()
    bt.vanish(LIGHT_ADDR)
    back = out_of_reach(auto)
    bt.advertise(LIGHT_ADDR)
    await hass.async_block_till_done(wait_background_tasks=True)
    back()
    await tick(hass, freezer, 301)
    assert len(curve(devices)) == 9


# --- giving up and starting again ------------------------------------------------------------------


async def test_goes_on_at_night(hass: HomeAssistant, auto, devices: FakeDevices, freezer):  # noqa: F811
    devices.drop_after_reset = 10**6
    await auto.async_set_curve(NEW, True)
    for _ in range(4):
        await tick(hass, freezer, 7200)
    devices.drop_after_reset = devices._dropping = 0
    for _ in range(26):
        await tick(hass, freezer, 3600)
    assert max(reds(devices)) == 30 and auto._schedule_open is False


async def test_a_new_command_resets_the_waiting_time(hass: HomeAssistant, auto, devices: FakeDevices, freezer):  # noqa: F811
    devices.drop_after_reset = 10**6
    await auto.async_set_curve(NEW, True)
    await tick(hass, freezer, 3601)
    devices.drop_after_reset = devices._dropping = 0
    await break_off(auto, "curve", 1)
    await tick(hass, freezer, 301)
    assert len(devices.red_curve or []) == 3


# --- dosing pump and connection --------------------------------------------------------------------


async def test_raw_dose_is_never_sent_twice(hass: HomeAssistant, doser, link):  # noqa: F811
    lk, _ = link
    client, doses = make_client(), []

    async def write(_char: Any, frame: bytes, _response: bool) -> None:
        if frame[0] == 0xA5 and len(frame) > 6 and frame[5] == 27:
            doses.append(frame)
            raise BleakError("gone")

    client.write_gatt_char.side_effect = write
    doser.runtime_data.link = lk
    connected = patch.object(ble, "establish_connection", AsyncMock(return_value=client))
    with connected, patch.object(ble.ChihirosLink, "send", REAL_SEND), pytest.raises(HomeAssistantError):
        await doser.runtime_data.async_send_raw([(0xA5, 27, [0, 0, 0, 0, 50])], 0)
    assert len(doses) == 1


@pytest.mark.parametrize("command", ["set", "clear"])
async def test_broken_off_plan_is_not_shown(hass: HomeAssistant, doser, devices: FakeDevices, freezer, command: str):
    dev = doser.runtime_data
    await dev.async_plan(1, "daily", doses=[(480, 1.0)])
    sensor = next(s for s in hass.states.async_all("sensor") if s.attributes.get("mode") == "daily").entity_id
    repair = cut(dev, 0)
    change = dev.async_plan(1, "daily", doses=[(600, 2.0)]) if command == "set" else dev.async_clear_program(1)
    with pytest.raises(HomeAssistantError):
        await change
    repair()
    devices.clear()
    assert dev.pumps[0].plan is None and notices(hass) == {"plan_incomplete"}
    assert hass.states.get(sensor).state == "unknown" and hass.states.get(sensor).attributes["incomplete"] is True
    assert await hass.config_entries.async_reload(doser.entry_id)
    for _ in range(30):
        await tick(hass, freezer, 3600)
    assert notices(hass) == {"plan_incomplete"}
    assert {f[5] for f in devices.frames(PNAME)} == {4}  # only the counters are read
    await doser.runtime_data.async_plan(1, "daily", doses=[(600, 2.0)])
    assert notices(hass) == set() and hass.states.get(sensor).state == "daily"


async def test_hanging_disconnect_does_not_block_the_next_command(hass: HomeAssistant, link):  # noqa: F811
    lk, _ = link
    broken, fine = make_client(), make_client()
    broken.write_gatt_char.side_effect = BleakError("gone")

    async def never() -> None:
        await asyncio.Event().wait()

    broken.disconnect.side_effect = never
    with (
        patch.object(ble, "DROP_TIMEOUT", 0.01),
        patch.object(ble, "establish_connection", AsyncMock(side_effect=[broken, fine])),
    ):
        async with asyncio.timeout(5):
            with contextlib.suppress(ChihirosUnavailable):
                await lk.send([b"one"], wait=0, retry=False)
            await lk.send([b"two"], wait=0)
    assert fine.write_gatt_char.call_args_list[-1].args[1] == b"two" and not lk._lock.locked()


async def test_untouched_only_before_the_first_frame(hass: HomeAssistant, link):  # noqa: F811
    lk, _ = link
    client = make_client()
    no_slot = patch.object(ble, "establish_connection", AsyncMock(side_effect=BleakError("no slot")))
    with no_slot, pytest.raises(ChihirosUnavailable) as before:
        await lk.send([b"one"], wait=0)
    client.write_gatt_char.side_effect = [None, None, None, None, BleakError("gone")]
    connected = patch.object(ble, "establish_connection", AsyncMock(return_value=client))
    with connected, pytest.raises(ChihirosUnavailable) as after:
        await lk.send([b"one"], wait=0, retry=False)
    assert before.value.untouched is True and after.value.untouched is False
