# HA-Annahmen

<!-- Vorlage aus repo-vorlagen/vorlagen/ha-annahmen.md. Liegt im Repo als docs/ha-annahmen.md.
     Der HA-Beta-Bericht (repo-vorlagen/ha-beta-bericht.md) gleicht diese Liste jeden Monat mit den
     Neuerungen der HA-Beta ab. Nur festhalten, was bei einer Änderung in HA still kaputtginge. -->

Worauf sich dieses Repo bei Home Assistant verlässt. Bei jeder Änderung am Code mitpflegen.

**Getestet mit:** HA 2026.9.3 (`requirements_test.txt`) · **Mindestversion:** 2026.9.0 (`hacs.json`)

## Annahmen

| Annahme | Wo im Code | Abgesichert durch |
|---|---|---|
| Bluetooth-Entdeckung startet den Flow allein über `local_name`-Präfixe aus `manifest.json`; `BluetoothServiceInfoBleak.name` ist der Gerätename, `.address` die MAC (unter Linux/ESPHome-Proxys im Format `AA:BB:…`) | `manifest.json` `bluetooth`, `config_flow.py` `async_step_bluetooth`, `models.py` `name_matches_address` | `tests/test_doser.py::test_config_flow_bluetooth_and_user`, `tests/test_models.py::test_name_matches_address` (Matcher selbst: hassfest in CI) |
| Ein Proxy kann einen zwischengespeicherten Namen mit einer fremden Adresse melden (Geister-Entdeckung); dagegen hilft der MAC-Abgleich Name ↔ Adresse | `config_flow.py` `async_step_bluetooth`, `async_step_user` | `tests/test_doser.py::test_config_flow_bluetooth_and_user` |
| `async_discovered_service_info(hass, connectable=True)` liefert die gesehenen Geräte für die manuelle Auswahl | `config_flow.py` `async_step_user` | `tests/test_doser.py::test_config_flow_bluetooth_and_user` (gemockt) |
| `bluetooth.async_ble_device_from_address(…, connectable=True)` liefert ein BLEDevice über lokale Adapter oder Proxys, `establish_connection` (bleak-retry-connector) baut darüber auf; abgebrochener Aufbau über ESPHome-Proxys kann eine verwaiste Verbindung hinterlassen | `ble.py` `_connect` | `tests/test_ble.py` (gemockt), Proxy-Verhalten ungetestet |
| Notify-Rückrufe von bleak kommen im Event-Loop (kein Thread-Wechsel nötig) | `coordinator.py` `_on_frame`, `ble.py` `_notified` | ungetestet |
| `async_register_callback` mit `BluetoothCallbackMatcher(address=…)` (PASSIVE) und `async_track_unavailable` melden Werbepakete bzw. Verschwinden eines Geräts; `async_address_present` beim Start | `coordinator.py` `async_start`, `_on_advertisement`, `_on_unavailable` | `tests/test_background.py::test_advertisements_update_only_on_change`, `tests/test_light.py::test_restore_after_power_loss` (über `FakeBluetooth`) |
| Beim Entladen ruft HA zuerst `async_unload_entry` und bricht danach die Hintergrundaufgaben des Eintrags ab (`entry.async_create_background_task`); ein dabei abgebrochenes `send()` muss die Verbindung selbst trennen. `async_stop` wartet vorher begrenzt auf den laufenden Transfer und bricht ihn sonst selbst ab; Befehle aus Diensten sind keine Aufgaben des Eintrags und laufen sonst weiter. Auch der Push „Behälter fast leer“ läuft so und wird beim Entladen abgebrochen | `__init__.py` `async_unload_entry`, `coordinator.py` `_background`, `_maybe_notify`, `ble.py` `send` | `tests/test_background.py::test_unload_cancels_background_work`, `tests/test_background.py::test_low_container_push_is_cancelled_on_unload`, `tests/test_ble.py::test_cancelled_send_disconnects`, `tests/test_interrupted.py::test_reload_during_a_curve`, `::test_reload_during_a_command_that_hangs`, `::test_nothing_after_unloading` |
| `hass.data` überlebt das Neuladen eines Eintrags; dort liegt je Adresse ein Lock, das der neue Koordinator vor dem Laden des Speichers nimmt. Dauert das zu lange, `ConfigEntryNotReady` (HA versucht es selbst erneut) | `coordinator.py` `DEVICE_LOCKS`, `async_start`, `async_stop` | `tests/test_interrupted.py::test_reload_during_a_dose`, `::test_setup_waits_for_the_previous_coordinator` |
| Entity-IDs entstehen aus `has_entity_name` + `translation_key` in der Systemsprache (Tests auf Deutsch: `sensor.<name>_pumpe_1_gesamt`); bestehende Registry-Einträge des Originals behalten ihre Entity-ID über die unique_id `<MAC>_<key>` | `entity.py` `ChihirosEntity` | `tests/test_light.py::test_keeps_production_entity_ids` |
| Einheiten zeigt HA als Symbol (`UnitOfTime.WEEKS` = „w“), und übersetzte Einheiten (`unit_of_measurement` in den Übersetzungen) nimmt HA immer aus der englischen Datei, nicht aus der Systemsprache; deshalb steht „Wochen“ im Namen der Eingewöhnungsdauer und sie hat keine Einheit | `number.py` `acclim_weeks`, `translations/*.json` | `tests/test_extras.py::test_acclimatization_duration_says_weeks` |
| Gerät wird über `CONNECTION_BLUETOOTH` + Adresse zugeordnet; `sw_version` lässt sich nachträglich per `async_update_device` setzen | `entity.py`, `coordinator.py` `_update_device_registry` | `tests/test_doser.py::test_counters_from_pump` |
| `Store` (Version `STORAGE_VERSION`, Schlüssel `chihiros.<entry_id>`) hält Zähler, Füllstand und ein laufendes Fütterungslicht (Rückweg + Ende) und einen laufenden Übergang (Ziel + Ende) und was die Lampe noch nicht sicher hat (`schedule_open`, `attempt`, `lamp_red`, `sun_due`, `light_due`, `maybe_auto`, bei der Pumpe `plan_open`) über Neustarts; `async_save` schreibt sofort, vor dem ersten Rahmen, `async_delay_save` erst nach 2 s | `coordinator.py` | `tests/test_state.py::test_feeding_ends_after_restart`, `::test_fade_continues_after_restart`, `::test_erased_schedule_is_written_again`, `tests/test_overlap.py::test_stopped_in_the_pause_after_erasing`, `tests/test_extras.py::test_remaining_anchors_when_counter_arrives_later`, `tests/test_light.py::test_state_survives_restart` |
| Reparatur-Hinweise (`issue_registry`; nach einem Neustart weg und vom Code neu angelegt): `schedule_<entry_id>` und `plan_<entry_id>_<n>` für einen vielleicht unvollständigen Ablauf bzw. Dosierplan, `container_<entry_id>_<n>` für „Behälter fast leer“; ohne Reichweiten-Schätzung mit eigenem `translation_key` `container_low_no_days` (ein erneutes `async_create_issue` mit gleicher ID ersetzt Schlüssel und Platzhalter); beim Löschen bzw. Verkleinern werden sie entfernt | `coordinator.py` `_notice`, `_check_containers`, `__init__.py` `async_remove_entry`, `config_flow.py` `_remove_unused_pumps` | `tests/test_extras.py::test_container_level_and_warning`, `tests/test_extras.py::test_container_warning_without_estimate`, `tests/test_quality.py::test_remove_entry_deletes_issues`, `tests/test_interrupted.py::test_unreadable_lamp_is_left_alone`, `::test_broken_off_plan_is_not_shown`, `::test_notice_goes_with_the_entry`, `tests/test_quality.py::test_reconfigure_pump_count` |
| Push über einen beliebigen `notify.<dienst>` mit den Feldern `title` und `message`; Optionen listen `hass.services.async_services_for_domain("notify")` | `coordinator.py` `_push`, `config_flow.py` `DoserOptionsFlow` | `tests/test_extras.py::test_set_container_remaining_and_push`, `tests/test_extras.py::test_doser_options_flow` |
| Push-Texte kommen aus den eigenen Übersetzungen (Kategorie `exceptions`, Schlüssel `push_low_*`) über `translation.async_get_translations(hass, hass.config.language, "exceptions", [DOMAIN])`, Schlüssel `component.chihiros.exceptions.<key>.message`; fehlt die Sprache, liefert HA Englisch. Sprachdateien heißen wie HAs Sprachcodes (`zh-Hans.json`, nicht `zh.json`) | `coordinator.py` `_push_low`, `translations/*.json` | `tests/test_extras.py::test_set_container_remaining_and_push` (Deutsch und Englisch), `tests/test_extras.py::test_push_in_every_language` |
| Gerätefeld der Pumpen-Aktionen filtert per `filter: {integration, model}` auf das Modell `Dosing Pump` (= `ChihirosDoser.model_name`, kommt über `DeviceInfo.model` in die Device-Registry); Auswahllisten übersetzt HA über `translation_key` im Selektor und `selector.<key>.options` in den Übersetzungen | `services.yaml`, `entity.py`, `strings.json` | `tests/test_quality.py::test_services_yaml_matches_code` (Selektor-Schema über `selector.validate_selector`, Übersetzungs-Schlüssel: hassfest in CI) |
| Dienste finden das Gerät über `device_id` → Device-Registry → `config_entries` → `runtime_data` | `__init__.py` | `tests/test_doser.py::test_services` |
| `runtime_data` gibt es nur bei `ConfigEntryState.LOADED`; ein deaktivierter oder gescheiterter Eintrag meldet `not_loaded`. Falsche Eingaben als `ServiceValidationError` (HA loggt dann keinen Stacktrace), Gerätefehler als `HomeAssistantError` | `__init__.py` `runtime_of`, `coordinator.py`, `light.py` | `tests/test_doser.py::test_service_on_unloaded_pump`, `tests/test_doser.py::test_services` |
| Reconfigure-Flow über `_get_reconfigure_entry()` | `config_flow.py` `async_step_reconfigure` | `tests/test_quality.py::test_reconfigure_pump_count` |
| Reconfigure lädt den Eintrag per `async_update_reload_and_abort` neu; das geht ohne Warnung, solange der Eintrag keinen Update-Listener hat (seit HA 2026.12 warnt HA sonst „should use it for scheduling a reload“). Optionen (Push) liest der Code live aus `entry.options`, daher kein Listener | `config_flow.py` `async_step_reconfigure`, `__init__.py` `async_setup_entry` | `tests/test_quality.py::test_reconfigure_pump_count` |
| Zeitplaner `async_call_later`, `async_track_time_change`, `async_track_time_interval` laufen mit dem eingefrorenen Testzeitgeber (Tests springen per `freezer`) | `coordinator.py` | alle Tests mit `freezer` |

## Fremde Integrationen

Integrationen, deren Entitäten oder Attribute dieses Repo liest (Domain, was genau, wo):

- `bluetooth` / `bluetooth_adapters` (Abhängigkeit in `manifest.json`): Geräte, Werbepakete, Verbindungen, siehe oben.
- `notify`: nur Dienstaufruf für den Push, kein Lesen von Entitäten.

## Prüfbefehl

Befehl, der die Annahmen gegen eine bestimmte HA-Version prüft (`HA_VERSION=beta` o. ä.), oder „keiner“:

```sh
gh workflow run pruefung.yml   # Job „Tests gegen neueste HA (Frühwarnung)“: neueste HA inkl. Beta über pytest-homeassistant
```

Lokal dasselbe: die Schritte dieses Jobs aus `.github/workflows/pruefung.yml` in einem eigenen venv
(zuletzt am 03.12.2026 gegen HA 2026.12.0 grün, nur Warnungen aus aiohttp/backoff).
