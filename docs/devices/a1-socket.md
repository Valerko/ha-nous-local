# NOUS A1 smart socket — data points

Device: NOUS A1 (Tuya product_id `m6ei1t46nqn0p0p9`, category `cz`), local protocol 3.3. Serves **one** local client at a time (E1).

Confidence: CONFIRMED (experimentally verified), LIKELY (consistent with observations or reference profiles, not fully verified), UNKNOWN.
"Thing model" = the product's own DP model from the Tuya cloud: scale 1 for DP 5/6, matching the experiments. The cloud's standard-instruction spec wrongly says scale 0 (E13).

| DP | Function (code) | Raw type | Raw example | Conversion | Unit | Confidence | Evidence |
|---|---|---|---|---|---|---|---|
| 1 | Relay state (`switch`), true = on | bool | `true` / `false` | — | — | CONFIRMED | 4 physical-button presses gave 4 matching transitions; cloud code `switch` |
| 2 | Countdown timer (`countdown`) | int | `0` | raw | s | LIKELY | Thing model: rw, 0–86400 s; constant 0 locally; not exercised (E21) |
| 3 | Energy (`add_ele`), incremental (inferred) | int | cloud: `0`, `10` | raw / 1000 | kWh | LIKELY (definition); **cloud-only** | Thing model: kWh, scale 3. Reported to the cloud during a ~118 Wh kettle run, but **never sent over the local connection** (E11) |
| 4 | Current (`cur_current`), **apparently derived** as ⌊P/V⌋ | int | `0`, `18`–`24`, `77`–`105` | raw | mA | CONFIRMED (unit) | The app shows 77–81 mA for DP4 77–81; DP4 = ⌊P/V⌋ in 54/54 polls (E9); outliers: E10 |
| 5 | Power (`cur_power`); active vs apparent unknown | int | `0`, `45`–`60`, `188`–`255` | raw / 10 | W | CONFIRMED (scale) | The app shows 19 W for DP5 188–199; cloud max 50000 fits 0.1 W |
| 6 | Voltage (`cur_voltage`) | int | `2422`–`2453` | raw / 10 | V | CONFIRMED (scale) | The app shows 242.2 V for DP6 2422; cloud max 2500 fits 0.1 V |
| 7 | Over-current alarm (`over_current_alarm`) | bool | `false` | — | — | LIKELY | Thing model (ro bool); always false; alarm behaviour not exercised (E20) |

The scales are confirmed against the Tuya app, which reads the same metering chip: units are confirmed, absolute accuracy is not (E12).
Energy is integrated locally from DP5 (E11). After the relay goes off, metering stays stale for up to ~80 s (E25).
