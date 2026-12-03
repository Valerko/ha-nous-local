# NOUS (local) — Home Assistant integration

A Home Assistant custom integration that controls NOUS (Tuya-based) devices **over the local network only**
(TinyTuya, protocol 3.3, TCP 6668). The device ID and Local Key are needed once, at setup; after that, nothing goes through the cloud.

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-41BDF5.svg)](https://hacs.xyz/docs/faq/custom_repositories/)

> Status: 0.3.0, first public release. Install it with HACS as a custom repository, or by hand.

## Supported devices

| Device | Tuya category | Home Assistant entities |
|---|---|---|
| NOUS A1 smart socket | `cz` | switch, power, voltage, current, energy (integrated locally), over-current alarm |
| NOUS P4 E14 bulb | `dj` | light: on/off, brightness, colour temperature 2700–6500 K, HS colour |

Limits:
- The A1 serves **one** local client at a time: while Home Assistant is connected, the Tuya app's LAN control can't connect, and the other way round.
- The P4 serves up to **three**. Its scenes, music mode, countdown and power-on behaviour aren't exposed.

## Installation

See **[docs/install.md](https://github.com/Valerko/ha-nous-local/blob/main/docs/install.md)**: prerequisites, getting the Local Key, installing with HACS or by hand,
adding devices, and troubleshooting by error.

## Documentation

- [docs/install.md](https://github.com/Valerko/ha-nous-local/blob/main/docs/install.md): installation and troubleshooting
- [docs/devices/a1-socket.md](https://github.com/Valerko/ha-nous-local/blob/main/docs/devices/a1-socket.md), [docs/devices/p4-bulb.md](https://github.com/Valerko/ha-nous-local/blob/main/docs/devices/p4-bulb.md): the devices' data points, with evidence
- [docs/edge-cases.md](https://github.com/Valerko/ha-nous-local/blob/main/docs/edge-cases.md): every observed device quirk (E1–E37), how it is handled and where it is tested

## Development

```bash
python3 -m venv .venv-ha && .venv-ha/bin/pip install -r requirements-ha-dev.txt
.venv-ha/bin/python -m pytest tests_ha
docker run --rm --platform linux/amd64 -v "$PWD:/github/workspace:ro" ghcr.io/home-assistant/hassfest
```

`dev/docker-compose.yml` starts a local Home Assistant with the integration mounted, for live tests.
