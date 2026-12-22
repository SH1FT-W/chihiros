# Changelog

## Unreleased

## 26.12.5 – 22.12.2026

- **Feeding light always ends:** if Home Assistant restarted, the integration was reloaded or the lamp was out of reach at the end of the feeding light, the lamp stayed at full brightness and out of its daily schedule for good. The way back is now stored and retried until the lamp is reachable. A short loss of the Bluetooth signal during feeding no longer cancels the end either.
- **Switching on brings back the right mix:** after `light.turn_off` with a transition, the next `light.turn_on` without values brought back the last barely lit step of the fade. After the feeding light it brought back the feeding brightness. Both now bring back the mix from before.
- **Commands in auto mode start from the schedule:** brightness only, colour only and `chihiros.set_channels` changed the last manual mix instead of what the lamp shows right now, so the light jumped. They now start from the running daily schedule, like the channel sliders. A transition out of auto mode is now a transition instead of a jump.
- **Sliders during acclimatization:** moving one channel slider in auto mode dimmed the other channels a second time.
- **`chihiros.set_channels` without any channel** (for example only `transition`) is refused with a clear message. Before, it ended auto mode and froze the current colour.
- **A failed restore is tried again:** if the lamp could not be reached right after a power cut (for example no free proxy slot), or for the nightly rewrite of sun cycle and acclimatization, it kept its own state until the next command or the next night. Home Assistant now tries again every 5 minutes until it worked. Lamps that cannot be asked for their schedule get a missed nightly rewrite in the next night. A command given meanwhile wins.
- The dosing pump writes its counters to disk only when they changed, not every 30 minutes.
- **Transitions survive a restart:** if Home Assistant restarted during a long transition, for example a 60 minute sunset, the light stayed at the half dimmed step. The transition now goes on for the time left, or goes straight to its target if the time is over. A transition that should have ended more than an hour ago is dropped. The feeding light during a transition now returns to its target too.
- **The lamp gets the schedule you want, also on a bad connection:** Home Assistant notes that a schedule has to be written before it erases the old one, and clears the note only after the write went through. If the connection drops in between, Home Assistant looks at the lamp after 5 minutes, also after a restart, and writes the schedule again if the lamp is empty or has only a part of it. A schedule you changed in the app in the meantime stays. Before, the lamp could stay without a schedule.
- **Points the lamp swallowed** are now also noticed when a schedule is written with `activate: false`. If points are still missing after writing them again, Home Assistant tries again after 1 and 2 hours and then once per night, instead of only logging a warning.
- **Schedules never mix:** a new schedule given while Home Assistant was writing another one could end in a mixture of both. Commands now run one after the other, and background work makes way for them.
- **Off stays off:** switching the light off while Home Assistant was writing the schedule in the background could end with the lamp back in auto mode.
- **Acclimatization switched off outside auto mode:** the schedule in the lamp stayed dimmed when acclimatization ended in manual mode or during the feeding light. It is now brought up to date without switching to it.
- **A failed command changes nothing for good:** the feeding light still ends and a running transition goes on later. Before, a failed command during the feeding light could leave the lamp at full brightness. Switching auto mode off during the feeding light goes back to the mix from before instead of staying at full brightness.
- **Lamps that cannot be asked for their schedule** (older models, weekday schedules, more than 8 points): an interrupted schedule is only finished within 30 minutes. After that, a repair notice says that the schedule in the lamp may be incomplete and how to send it again.
- **Reloading in the middle of a command:** the integration now waits for the running transfer. A dose given at that moment is counted, and a command that could not be finished says so. Before, the old and the new instance could both send to the lamp.
- **Every dose that went out is counted:** a script stopped in the second after the pump got its command, or Home Assistant shutting down right then, left the dose out of the counters and the container level.
- **Interrupted dosing plan:** if the connection drops while a dosing plan is set or cleared, Home Assistant no longer shows the old plan. The plan sensor is unknown and a repair notice asks you to check the pump. Nothing is written or dosed again on its own.
- **`chihiros.send_raw` never sends twice:** after a lost connection a raw command with a dose could be sent a second time.
- A connection that does not close no longer blocks the next command.
- Controllers that need their schedule written again after a power cut now also get it when the power cut happened during the feeding light.

## 26.12.4 – 20.12.2026

- **Repair notice without "about ? days":** right after a refill (or after setting the container level) there is no consumption yet to estimate from. The "container almost empty" repair notice then read "about ? days". It now leaves the days out until there is an estimate.
- **Pump actions list only pumps:** in the action editor, the "Dosing pump" field of dose, calibrate, dosing program, counters and container level now offers only dosing pumps, not your lamps.
- **Readable choices in the action editor:** the type of a dosing program and the weekdays show as words in your language (for example "Daily at fixed times", "Monday") instead of `daily` or `mon`. YAML keeps the same values.
- **Clearer channel fields:** the channel fields of "Set channels" say their range and that a channel left out stays as it is, instead of a bare "%".

## 26.12.3 – 20.12.2026

- **More languages:** names, setup, actions, repairs and the low container push are now also in French, Dutch, Spanish, Italian and Simplified Chinese.
- **Diagnostics log in English:** the recent events in the diagnostics download (for example "pump 1: 2.0 ml dosed" or "no longer seen by any Bluetooth adapter or proxy") were German. They are English now, so they read the same in every bug report.
- **Low container push ends with the integration:** a push that is still being sent when the integration is unloaded or reloaded is now stopped with it instead of running on.

## 26.12.2 – 20.12.2026

- **Low container push in your language:** the push message when a pump's container runs low was always German. It now follows the language of Home Assistant (English and German; other languages get English).
- **Error reasons in English:** when a device cannot be reached or a dosing program does not fit, the reason in the error message and in the `last_error` attribute of "Reachable" was partly German (for example "kein Bluetooth-Proxy sieht das Gerät") and could carry an internal class name. It now reads in plain English, for example "no Bluetooth adapter or proxy sees the device".
- **Wrong input is reported as such:** a wrong pump channel, an unknown lamp channel, an invalid schedule or dosing program and similar mistakes now count as invalid input. Home Assistant shows the message without writing a stack trace to the log. An action on a device whose entry is disabled or failed to load now says so, instead of claiming the device is not a Chihiros device.
- **Setup explains its question:** the number of pump channels and the lamp on a Commander 1 now have a short hint below the field.

## 26.12.1 – 03.12.2026

- **Lite controllers keep their weekday schedule after a power cut:** A II, Z Light TINY (DYZSD), Terrarium Egg and Commander 1 only run their schedule after a power cut when it is written again. This already happened for a schedule set with `chihiros.set_auto_curve`; a schedule set with `chihiros.set_weekday_schedule` is now written again too.

## 26.11.2 – 05.11.2026

- **Acclimatization duration says "weeks":** the setting showed only a bare "w" as unit. Home Assistant always shows units as English symbols, so the name now reads "Acclimatization duration (weeks)" (German: "Eingewöhnung Dauer (Wochen)") and the unit is gone. The entity ID of existing installations stays the same.
- README and project page: new layout, shorter and easier to scan, with one table at the core.

## 26.11.1 – 02.11.2026

- **Container level after resetting the totals:** resetting a pump's totals (here or in the Chihiros app) no longer makes the container look full again. The level keeps counting from what was used before the reset, so the low-level warning and push still arrive.
- **No more ghost discoveries:** a Bluetooth proxy can pair the cached name of a Chihiros device with another address. Discovery now ignores a device whose name ends with a MAC that does not match its address.
- **Connection closed on unload:** if the integration is unloaded or reloaded while a command is running, the Bluetooth connection is closed instead of being left open on the proxy.

## 26.10.4 – 19.10.2026

- **Exact brightness:** channel values are sent unchanged, like the official app. Before, 90 % was sent as 89 % because the byte 0x5A was wrongly treated as reserved (only the message ID avoids it). Found in the protocol fixes of the original integration (v0.19.0).
- **Status messages on older lamps:** lamps with the HM-10 module now receive notifications on the same characteristic the app uses (FFE1). The previous characteristic is only used when FFE1 cannot notify, so nothing changes for lamps that already worked.

## 26.10.3 – 19.10.2026

- **All Chihiros LED lamps of the 0x5A family:** besides the C II RGB, the integration now supports A II, WRGB II
  (regular, Pro, Slim), WRGB VIVID III, Universal WRGB, SEA_LED, Tiny Terrarium Egg, Z Light TINY, Commander 1,
  Commander 4 and Commander X. The model is detected from the Bluetooth name; Home Assistant discovers all of them.
- The light has as many channels as the lamp (1 to 4): brightness for white and two-channel lamps, RGB for three
  colour channels, RGBW for true WRGB lamps (WRGB II Pro, VIVID III, Universal WRGB, SEA_LED, Commander 4).
- Channel sliders, `chihiros.set_channels`, `chihiros.set_auto_curve` and `chihiros.set_weekday_schedule` accept the
  channels of the lamp (`red`, `green`, `blue`, `white`, `warm`). Older lamps get their schedule points in
  30-minute steps like the app.
- Lite controllers (A II, Z Light TINY with a DYZSD name, Terrarium Egg, Commander 1) only accept a schedule for every day, and their
  schedule is written again after a power cut so that auto mode keeps running.
- Commander 1: the connected lamp (white, RGB or WRGB) is chosen during setup.
- WRGB VIVID III: fan entity (speed or automatic by temperature), fan speed and temperature sensors.
- The device page shows the detected model.
- C II RGB and dosing pump are unchanged (same entities, IDs and behaviour).
- Heaters and magnetic stirrers stay out on purpose.
- Prepared for public release: Apache 2.0 license and NOTICE (credits the original integration, MIT), English README
  with pictures in the project theme, project website (`docs/index.html`), issue template, HACS validation workflow,
  this changelog. Tests use fictitious Bluetooth addresses.

## 26.10.2 – 19.10.2026

- A late disconnect message no longer marks a working connection as broken; errors while sending a push message are
  caught.
- Tooling: GitHub checks, translation check and version tool from the shared template.

## 26.10.1 – 16.10.2026

- New version numbers: **year.month.number of the release in that month**. Home Assistant recognises `26.10.1` as
  newer than `1.0.12`. No other changes.

## 1.0.12 and earlier

- Rewrite of the integration with the same domain and the same unique IDs as TheMicDiet/chihiros-led-control for the
  C II RGB and the dosing pump: no blocking at Home Assistant start, one connection per device, dosing never
  repeated, daily schedules, weekday schedules, scenes, feeding light, sun cycle, acclimatization, dosing plans,
  calibration, container levels and push messages.
