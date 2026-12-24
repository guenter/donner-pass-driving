---
name: donner-pass
description: Driving recommendation for Donner Pass (I-80 between Auburn and Truckee, CA) from the live NWS forecast, NWS alerts, Caltrans chain control, lane closures and highway sign messages. Use when the user asks whether or when to drive over Donner Pass, I-80 to or from Tahoe/Truckee, if chains are required, or what snow or wind will do to the Sierra crossing in the next 48 hours.
allowed-tools: Bash(python3 *fetch_donner_data.py*)
---

# Donner Pass driving recommendation

Give a practical go / wait / avoid recommendation for crossing Donner Pass (I-80, Auburn to
Truckee) over the next 48 hours, using only public data that needs no API key or login.

## 1. Fetch the data

Run the bundled script. It uses only the Python standard library and takes about a second:

```bash
python3 "${CLAUDE_SKILL_DIR}/scripts/fetch_donner_data.py"
```

If `CLAUDE_SKILL_DIR` is empty, use the path to `scripts/fetch_donner_data.py` next to this file.
`--hours N` changes the forecast window (default 48).

It prints one JSON document with these sources (all public, unauthenticated):

| Key | Source | Contents |
|---|---|---|
| `forecast` | `forecast.weather.gov` digital DWML, Donner Summit (39.34, -120.34) | 48 hourly rows: temp, wind chill, precip chance, liquid precip, wind, gusts, cloud, weather type |
| `alerts` | `api.weather.gov/alerts/active` for the summit | Winter Storm Warnings, Wind Advisories, etc. |
| `chain_control` | Caltrans District 3 `cwwp2.dot.ca.gov` | I-80 East and West: controlled checkpoints with status (R-1/R-2/R-3) |
| `lane_closures` | Caltrans District 3 lane closure feed | I-80 mileposts 120-200, active now or starting inside the window |
| `message_signs` | Caltrans District 3 changeable message signs | Non-blank I-80 signs, including live travel-time signs |

`errors` lists any source that failed; its value is then `null`. Do not retry in a loop: one retry is
enough. If a source stays down, say so in the answer and work from the rest.

## 2. Interpret

Use only what the data shows. Never invent conditions, and say plainly when something is missing.

- **Chain control levels:** R-0 none. R-1 chains, traction devices or snow-tread tires required on
  the drive axle of all vehicles, except 4WD with snow-tread tires on all four wheels. R-2 chains or
  traction devices required on the drive axle of all vehicles, except 4WD with snow-tread tires on all
  four wheels (4WD must still carry chains). R-3 chains or traction devices required on all vehicles,
  no exceptions. HT/RC means the road is closed or restricted: treat it as `avoid`. Everyone should
  carry chains whenever a control is possible. Quote the `since` timestamp so the user knows how fresh the status is.
- **Travel time:** there is no live travel-time API without a key. Use the `message_signs`: signs
  such as `MINUTES TO: 20 JCT 14 TRUCKEE 36` give live minutes to the next landmarks. Quote them with
  the sign location and `posted` time. If no sign has one, say travel time is unavailable and do not
  estimate a delay. Auburn to Truckee takes about 1h 10min in clear conditions.
- **Closures:** `active_now` closures on the mainline with an `estimated_delay` matter most.
  Ramp closures matter only if they are the user's exit. Scheduled work usually ends by late afternoon.
- **Weather:** snow is roughly 10x the liquid precipitation shown. Gusts above about 35 mph on the
  summit mean blowing snow and poor visibility. Wind chill and temperatures at or below freezing
  mean ice, including after precipitation has stopped. An active Winter Storm Warning outweighs a
  mild-looking hourly row.
- **Chain control lags weather:** controls are often imposed after snow starts and lifted hours after
  it stops. Use the forecast to say when they are likely to go on or come off, and mark that as a
  prediction, not data.

## 3. Answer

Lead with the verdict, then the reasons. Keep the whole answer under about 250 words unless the user
asks for more. Use this structure:

**Rating: `go` | `caution` | `delay` | `avoid`**: one line headline (under 80 characters).
- `go` good conditions; `caution` drivable but prepare for chains or delays; `delay` better to wait for a
  window if flexible; `avoid` closure or dangerous conditions.

Then:

1. **Summary:** at most 80 words: current chain control, travel-time signs, and the main weather driver.
2. **Best and worst times:** specific hours in Pacific time, such as "1-5 PM Wednesday".
3. **Chain advice:** what is required now, per direction, and what to expect later.
4. **Hazards:** short bullet list (wind, ice, closures, alerts).
5. **Phases:** 3-8 consecutive, non-overlapping phases covering the whole window, each with a start
   and end on the hour, a rating and a short summary:

   ```
   Tue 8 AM - 4 PM    caution  Trace snow early, light wind, R-2 active
   Tue 4 PM - 7 PM    caution  Dry, gusts rising to 29 mph
   Tue 7 PM - Wed 7 AM caution Gusts 31-38 mph, 31 F, ice risk
   Wed 10 AM - 7 PM   go       Clear and mild, light wind
   ```

   Each phase `end` is exclusive: the start of the next phase, and one hour after the last forecast
   hour for the final phase.

End with the data timestamps (`current_time` is when the data was fetched; chain control entries
carry their own `since` time; signs carry `posted`) and a pointer to Caltrans QuickMap (https://quickmap.dot.ca.gov) for the
live map, since this skill does not include camera or incident data.

## Notes

- Caltrans District 3 covers the whole Auburn-Truckee stretch of I-80. The data is open and
  needs no key (`https://cwwp2.dot.ca.gov/data/d3/`).
- NWS requests send a generic User-Agent; no personal details are sent to any service.
- To use another point or route, edit the constants at the top of `scripts/fetch_donner_data.py`
  (`LAT`, `LON`, `ROUTE`, `MILEPOST_RANGE`).
