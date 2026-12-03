# Installing NOUS (local)

This guide works for any Home Assistant installation type (OS, Container, Supervised, Core).

## 1. Before you start

- **Home Assistant 2026.10 or newer** (Settings → About).
- **Same network.** Home Assistant must reach the devices on TCP port **6668**. A device on a guest or isolated Wi-Fi is reachable from the cloud
  but not from Home Assistant (E15).
- **Fixed IP addresses.** Give each device a DHCP reservation in your router. If an IP changes later, use **Reconfigure** (E14).
- **Free the socket's connection.** The A1 socket accepts **one** local client at a time (E1): close the Tuya Smart / Smart Life app on phones on the
  same network, and stop other tools or Home Assistant instances that talk to it locally. The P4 bulb accepts three (E27).
- **Internet for the first start.** Home Assistant installs `tinytuya==1.21.2` from the manifest. After that, everything is local.

## 2. Device ID and Local Key

The integration needs each device's **Device ID** and **Local Key**. There are two ways to get them:

- **Tuya cloud lookup in the setup form (recommended).** You need a Tuya IoT Platform cloud project linked to your Tuya Smart / Smart Life app account
  (iot.tuya.com → Cloud → your project → Devices → Link App Account). Enter the project's **Access ID** and **Access Secret** in the form; they are used
  once and **not stored**.
- **By hand.** Run `python -m tinytuya wizard` yourself (it uses the same cloud project), and type the device's ID and Local Key into the manual form.
  Keep the wizard's output files private: they contain the keys of all devices in your account.

Re-pairing a device in the Tuya app changes its Local Key (E2). Home Assistant then asks you to re-authenticate.

## 3. Install the files

### With HACS (once this repository is public)

1. **HACS → ⋮ → Custom repositories**. Repository `https://github.com/Valerko/ha-nous-local`, type **Integration** → **Add**.
2. Find **NOUS (local)** in HACS → **Download**.
3. Restart Home Assistant.

### By hand

1. Copy the folder `custom_components/nous` from this repository to **`/config/custom_components/nous`** (`manifest.json` directly inside it; leave out
   `__pycache__`). On Home Assistant OS, the *Terminal & SSH* or *Samba share* add-on gives you access to `/config`.
2. Restart Home Assistant: **Settings → System → ⋮ → Restart Home Assistant**. A full restart is needed.

After the restart, the log shows the usual warning for custom integrations (*"We found a custom integration nous which has not been tested…"*).

## 4. Add a device

**Settings → Devices & services → Add integration → NOUS (local).** Add one entry per device.

- **Get the Local Key from the Tuya cloud:** pick the data center of your app account, enter the Access ID and Secret, pick the device, then enter its
  **IP address** and protocol version **3.3**. Products that weren't tested are marked "untested".
- **I have the Device ID and Local Key:** enter the IP address, Device ID, Local Key, protocol version **3.3** and the **device type** (A1 socket or
  P4 bulb).

The entry is created only after one successful local status read with the data points the type needs (E30).

What you get:

| Device | Entities |
|---|---|
| A1 socket | Switch (relay), Power, Voltage, Current, **Energy (local)** (integrated locally from power; usable in the Energy dashboard), diagnostic Over-current alarm |
| P4 bulb | One Light: on/off, brightness, colour temperature 2700–6500 K, colour. Attribute `bulb_mode` shows `scene` or `music` when the app set one |

Notes:
- States change only when the device confirms them (E18).
- Power appears up to ~15 s after switching the socket on (its own metering cycle). While the relay is off, power and current show 0 (E25).
- An unplugged device becomes unavailable within about a minute and reconnects by itself (E4).

## 5. Troubleshooting

| Error in the form | Cause and fix |
|---|---|
| `cannot_connect`: cannot reach the device | Wrong IP, device off, or not on the same network as Home Assistant (E15). Check that port 6668 is reachable |
| `device_busy`: other local clients hold its connections | Another local client is connected: the Tuya app on the same network, a script, or another Home Assistant (E1, E27). Close it and retry. If this lasts over 10 minutes after setup, a Repairs notice appears |
| `invalid_auth`: rejected the Local Key or the protocol version | The device was re-paired (new Local Key) or the version isn't 3.3 (E2, E3). Use the cloud option again |
| `invalid_key_format` | The Local Key is exactly 16 characters |
| `unsupported_device` | Wrong device type in the manual form, or a Tuya model with a different data-point layout (E30) |
| `cloud_auth` | The Access ID or Secret is wrong |
| `cloud_connect` | Home Assistant can't reach the Tuya cloud |
| `cloud_no_devices` | Wrong data center, or the app account isn't linked to the cloud project (E26) |
| `cloud_device_not_found` | During re-authentication: the device isn't in the linked account |

More help:
- **Debug log:** the integration's page → **⋮ → Enable debug logging**, reproduce the problem, then disable it to download the log. It contains readings and
  connection events, never the Local Key.
- **Diagnostics:** device page → **⋮ → Download diagnostics** (the Local Key and Device ID are redacted).

## 6. Updating

- With HACS: update when HACS offers it, then restart.
- By hand: replace the folder, then restart.

Configuration and the socket's energy total are kept.

### From the old `nous_a1` (0.2)

The integration was renamed to `nous` in 0.3.0, and Home Assistant can't move an entry between integrations. Once:
1. Delete the **NOUS A1 (local)** integration entry.
2. Delete `/config/custom_components/nous_a1`.
3. Install `nous` and add the device again.

The entity IDs stay the same; the socket's Energy (local) total starts again from 0.

## 7. Uninstalling

Delete the integration's entries, then remove it in HACS (or delete `/config/custom_components/nous`), then restart.
