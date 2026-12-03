# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

`custom_components/nous` is the Home Assistant custom integration **NOUS (local)** (domain `nous`). It controls NOUS Tuya-based devices over the LAN only
(TinyTuya 1.21.2, protocol 3.3, TCP 6668): the **A1 smart socket** (category `cz`) and the **P4 E14 bulb** (category `dj`). It was developed in a
separate, private proof-of-concept repository. This repository holds only the integration, its tests and its docs.

Docs: `docs/install.md` (user guide), `docs/devices/a1-socket.md` and `docs/devices/p4-bulb.md` (data points with CONFIRMED / LIKELY / UNKNOWN
evidence), `docs/edge-cases.md` (the **edge-case register E1–E37**: every observed quirk, its handling and its test; the code cites these IDs).

## Architecture

- `protocol.py` (pure, no HA imports): status parsing, partial-push merge, error classification (`classify`, `probe_tcp`), scaling, energy
  integration, and the bulb codecs (`parse_hsv`/`format_hsv`, brightness and Kelvin maps, `BulbState`, `bulb_turn_on_command`).
- `devices.py` (pure): one `DeviceProfile` per type (`SOCKET_A1`, `BULB_P4`): category, product IDs, model, required DPs, platforms, local sessions.
  A config entry's `device_type` picks it (none = socket); the platforms forwarded follow it.
- `connection.py`: `NousConnection`, one daemon thread that owns the only TinyTuya socket (status → receive/heartbeat loop, 60 s resync, watchdog,
  backoff, classification after closing). It reports through callbacks. Writes: `set_dps({dp: value}) -> Future` queues for the worker thread;
  everything queued is coalesced into **one** message (`set_value` for one DP, `set_multiple_values` for several, `nowait=True`). State changes only on
  the device's confirmation pushes (values compared), with a status resync after 5 s. A probe reading RST or EOF means no free session and wins over
  904 (E28). TinyTuya swallows heartbeat acks, so the watchdog verifies silence with `status()` (E7, E24).
- `coordinator.py`: a push `DataUpdateCoordinator` (merge, availability, socket energy, reauth trigger, busy repair issue); thread callbacks reach the
  loop via `call_soon_threadsafe`.
- `config_flow.py` + `cloud.py`: user menu (cloud | manual), reauth menu (cloud | manual), reconfigure (host, version). Validation is
  `connection.validate_device`: one status read that must contain the type's `required_dps`, else `unsupported_device`. The cloud lookup
  (`cloud.fetch_devices`) lists categories `cz` and `dj` and marks products not in a profile as "untested"; cloud credentials are never stored, and
  TinyTuya must never fall back to `tinytuya.json`. Entries store `device_type`; the title is `NOUS <model> (<host>)`.
- Entities: `switch.py`, `sensor.py` (power, voltage, current, `RestoreSensor` energy), `binary_sensor.py` (over-current, diagnostic), `light.py`
  (COLOR_TEMP + HS, 2700–6500 K; one write per turn_on, only changed DPs, the mode DP only when it changes; E29, E31, E35, E37), `diagnostics.py`
  (redacts the key and device ID). Unique IDs are `<device_id>_<key>`.
- Texts are in `strings.json`, copied verbatim to `translations/en.json` (a test checks they match). hassfest rejects URLs in `strings.json`; pass them
  as description placeholders.

## Commands

```bash
python3 -m venv .venv-ha && .venv-ha/bin/pip install -r requirements-ha-dev.txt   # pytest-homeassistant-custom-component 0.13.375 → HA 2026.10.4
.venv-ha/bin/python -m pytest tests_ha -q                                         # single test: -k name
docker run --rm --platform linux/amd64 -v "$PWD:/github/workspace:ro" ghcr.io/home-assistant/hassfest
docker compose -f dev/docker-compose.yml up -d                                    # live-test HA on http://localhost:8123
```

Tests: the HA pytest plugin blocks sockets and fails on leftover threads, so use `@pytest.mark.usefixtures("socket_enabled")` and join any threads.
`tests_ha/fakes.py` has a scripted `FakeClient` that records every write call, so tests can assert there were none. `tests_ha/test_repo_hygiene.py` checks
that every doc and E-ID the code cites exists (no bare or `§` citations to missing docs), that README links are absolute (HACS renders the README inside HA), and that no private LAN address is in any file git would publish.

CI (`.github/workflows/validate.yml`): hassfest, the HACS action (public repos only) and the tests. Bump the manifest `version` on user-visible changes.

## Hard rules

- **Live device writes need the owner's approval at the time.** That includes relay switching and every bulb command. Approval doesn't carry over to a
  new session or task. Never reset, re-pair or reflash a device.
- **Secrets.** Never hardcode, print, log or commit a Local Key, device ID or Tuya cloud credentials. Never ask the owner to paste them into the
  conversation. `python -m tinytuya wizard` is run by the owner only. Diagnostics and logs must keep redacting them.
- **Nothing private in the repo.** No addresses of the owner's network, device names, room names, router or hypervisor details. Examples use
  documentation addresses (`192.0.2.0/24`) and invented names.
- **Network scope.** Probe only device IPs the owner gives. Bounded timeouts, delays between reconnects. Never change router or firewall settings.
- **No fabrication.** Device facts come from evidence; label them CONFIRMED / LIKELY / UNKNOWN in `docs/devices/`. Every new quirk gets a row in
  `docs/edge-cases.md` **before** the code works around it, with its handling and test.
- **Dependencies.** Runtime: `tinytuya` (pinned) only.
- Electrical experiments and offline tests need the owner to act physically: give precise instructions and wait.
- Work on a branch and merge through a PR. Changing the repository's visibility is the owner's decision.
