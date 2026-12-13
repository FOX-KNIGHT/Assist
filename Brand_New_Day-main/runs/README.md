# `runs/` — thermal-probe results

Output from `tools/thermal_probe.py` (THERMAL-01). CSV, one row per sample.

| File | What it recorded |
|---|---|
| `baseline.csv` | Before the sensor-rate fix |
| `after_sensorfix.csv` | After it |

## Columns

```
t_s, ap_c, skin_c, bat_c, battery_c, battery_level, thermal_status, cpu_pct, ports
```

| Column | Meaning |
|---|---|
| `t_s` | Seconds since the probe started |
| `ap_c` | Application-processor temperature, °C |
| `skin_c` | Skin temperature, °C — the one that matters for a **worn** device |
| `bat_c` / `battery_c` | Battery temperature, °C |
| `battery_level` | Percent |
| `thermal_status` | Android's `PowerManager` thermal status: 0 = NONE, rising to 6 = SHUTDOWN |
| `cpu_pct` | CPU utilisation |
| `ports` | Which forwards were active — e.g. `sensor+audio` |

## Reading them

`cpu_temp_c` is **NaN on the S23 FE** — the sysfs thermal zones are not readable by apps — so this
probe works from battery and skin temperature plus Android's own thermal status. That is a device
limitation, not a bug, and the wire protocol permits NaN for exactly this reason.

`skin_c` is the number to watch: this device is worn against a body for the length of a walk, and
thermal throttling is what turns a 30 fps capture into a 12 fps one halfway through a session.
`thermal_status` crossing 0 is the moment Android itself starts intervening.

## Regenerating

```powershell
python tools\thermal_probe.py --minutes 20 --label after-change --csv runs\after-change.csv
```

Run the same duration and the same port configuration as the baseline you intend to compare
against, or the comparison means nothing.
