# NOUS P4 E14 smart bulb — data points

Device: NOUS Smart bulb **P4** (E14), Tuya product_id `xrwiahe1g51fxihd`, category `dj` (light). Local protocol **3.3**.
Serves up to **three** local clients at once; the 4th gets error 904, which looks like a wrong key (E27, E28).

Confidence: CONFIRMED (experimentally verified), LIKELY (consistent with observations or reference profiles, not fully verified), UNKNOWN.
"Thing model" = the product's own DP model from the Tuya cloud; it maps codes to DP numbers. For DPs 20–26 the local `status()` values were identical
to the cloud's last-known values of the thing-model codes on the same DP numbers, which confirms the numbering. Meanings were confirmed by changing
settings in the Tuya app and recording the pushes.

| DP | Function (code) | Access | Raw type | Raw example | Conversion | Confidence | Evidence |
|---|---|---|---|---|---|---|---|
| 20 | On/off (`switch_led`) | rw | bool | `false` | — | CONFIRMED | App: `true` at turn-on, `false` at turn-off; HA writes confirmed |
| 21 | Mode (`work_mode`): `white` / `colour` / `scene` / `music` | rw | str | `"colour"` | — | CONFIRMED (white/colour/scene) | Pushed when the app switched tabs; `music` not exercised. Sometimes pushed twice with the same value (E33) |
| 22 | White brightness (`bright_value_v2`) | rw | int | `550` | 10–1000 → 1–100 % | CONFIRMED | App min → 10, max → 1000 (white mode). Not changed by the colour-mode brightness slider (E31). Writing it forces white mode (E37) |
| 23 | Colour temperature (`temp_value_v2`) | rw | int | `0` | 0 = warm … 1000 = cold; **2700–6500 K** (spec, linear assumed) | CONFIRMED (direction); Kelvin mapping LIKELY | App fully warm → 0, fully cold → 1000. Kelvin range from the product specification (E32). Writing it forces white mode (E37) |
| 24 | Colour (`colour_data_v2`), HSV as 3×4 hex digits `hhhhssssvvvv` | rw | str (12 hex) | `"016403e803e8"` | h 0–360°, s 0–1000, v 0–1000 | CONFIRMED (h, v); s LIKELY | App green → h = 113, blue → h = 235 (s, v unchanged); colour brightness ~50 % → v = 470, then 500 (h, s unchanged) |
| 25 | Scene (`scene_data_v2`) | rw | str (hex) | `"000e0d0000000000000000c80000"` | Tuya v2 scene format; first byte = scene number (LIKELY) | LIKELY | Picking a scene pushed `21: scene`, then a new DP 25 value. Not exposed |
| 26 | Countdown (`countdown_1`) | rw | int | `0` | raw seconds | LIKELY | Thing model 0–86400 s; no timer set. Not exposed |
| 27 | Music sync (`music_data`) | write-only | str | — | — | LIKELY (write-only) | Thing model `wr`; never reported. Not exposed |
| 28 | Live adjust (`control_data`) | write-only | str | — | — | LIKELY (write-only) | As DP 27 |
| 30 | Biorhythm (`rhythm_mode`) | rw | raw (base64) | `"AAAAAAA="` | — | LIKELY (code), content UNKNOWN | Not in `status()`; returned on a DP refresh, pushed once right before a turn-on |
| 33 | Power-on behaviour (`power_memory`) | rw | raw (base64) | `"AAEAAAPoA+gD6AAA"` | — | LIKELY (code), content UNKNOWN | Not in `status()`; pushed once right before a turn-on |

No power or energy metering DPs.

## Push and write behaviour

- Every change (app, HA, physical power) is pushed within ~1 s as a partial update with only the changed DPs. There are no periodic pushes (E34).
- Pushes go to every connected local session.
- A written value equal to the current one gets no confirmation push (E35).
- Writing DP 22 while the bulb is off stores it, switches the mode to white and leaves the bulb off (E36).
- After a power loss the bulb shows as unavailable after ~40 s and is back within about a minute of power returning.
