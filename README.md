# NOUS (local) — Home Assistant integration

A Home Assistant custom integration that controls NOUS (Tuya-based) devices **over the local network only**
(TinyTuya, protocol 3.3, TCP 6668). The device ID and Local Key are needed once, at setup; after that, nothing goes through the cloud.

> Status: 0.3.0, private pre-release. Installation via HACS needs this repository to be public.

## Supported devices

| Device | Tuya category | Home Assistant entities |
|---|---|---|
| NOUS A1 smart socket | `cz` | switch, power, voltage, current, energy (integrated locally), over-current alarm |
| NOUS P4 E14 bulb | `dj` | light: on/off, brightness, colour temperature 2700–6500 K, HS colour |

Limits:
- The A1 serves **one** local client at a time: while Home Assistant is connected, the Tuya app's LAN control can't connect, and the other way round.
- The P4 serves up to **three**. Its scenes, music mode, countdown and power-on behaviour aren't exposed.

## Installation (manual)

1. Copy `custom_components/nous` to `/config/custom_components/nous` on your Home Assistant.
2. Restart Home Assistant.
3. **Settings → Devices & services → Add integration → NOUS (local)**, then pick one of:
   - **Tuya cloud lookup:** enter your Tuya IoT project credentials once to fetch the device ID and Local Key. The credentials aren't stored.
   - **Manual:** enter the IP, device ID, Local Key and the device type yourself.

Give the device a fixed IP (DHCP reservation). Re-pairing a device in the Tuya app changes its Local Key; Home Assistant then asks you to re-authenticate. **Reconfigure** changes the IP or protocol version.

## Development

```bash
python3 -m venv .venv-ha && .venv-ha/bin/pip install -r requirements-ha-dev.txt
.venv-ha/bin/python -m pytest tests_ha
docker run --rm --platform linux/amd64 -v "$PWD:/github/workspace:ro" ghcr.io/home-assistant/hassfest
```

`dev/docker-compose.yml` starts a local Home Assistant with the integration mounted, for live tests.
