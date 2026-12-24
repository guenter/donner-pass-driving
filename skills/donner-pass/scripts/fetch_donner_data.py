#!/usr/bin/env python3
"""Fetch public, unauthenticated data for a Donner Pass (I-80) driving recommendation.

Sources (all open, no API key or login):
  - NWS hourly forecast (DWML) for Donner Summit   forecast.weather.gov
  - NWS active alerts for the summit               api.weather.gov
  - Caltrans District 3 chain control              cwwp2.dot.ca.gov
  - Caltrans District 3 lane closures              cwwp2.dot.ca.gov
  - Caltrans District 3 changeable message signs   cwwp2.dot.ca.gov

Prints one JSON document to stdout. A source that fails is reported under "errors"
and left empty; the script still exits 0 so the rest of the data can be used.
Standard library only.

Usage: fetch_donner_data.py [--hours 48]
"""
import argparse
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

PACIFIC = ZoneInfo("America/Los_Angeles")
USER_AGENT = "donner-pass-skill/1.0 (public data client)"

LAT, LON = 39.34, -120.34
FORECAST_URL = f"https://forecast.weather.gov/MapClick.php?lat={LAT}&lon={LON}&FcstType=digitalDWML"
ALERTS_URL = f"https://api.weather.gov/alerts/active?point={LAT},{LON}"
CALTRANS = "https://cwwp2.dot.ca.gov/data/d3"
CHAIN_URL = f"{CALTRANS}/cc/ccStatusD03.json"
CLOSURES_URL = f"{CALTRANS}/lcs/lcsStatusD03.json"
SIGNS_URL = f"{CALTRANS}/cms/cmsStatusD03.json"

ROUTE = "I-80"
# I-80 mileposts for the stretch of interest: Auburn (~120) to past Truckee (~200)
MILEPOST_RANGE = (120.0, 200.0)


def http_get(url: str, timeout: int = 25) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


# --------------------------------------------------------------------------- forecast

def _values(parameter, cast=float):
    out = []
    for v in parameter.findall("value"):
        text = (v.text or "").strip()
        out.append(cast(text) if text else None)
    return out


def parse_forecast(xml_bytes: bytes, hours: int) -> dict:
    root = ET.fromstring(xml_bytes)
    location = root.find("data/location")
    parameters = root.find("data/parameters")
    layout = root.find("data/time-layout")
    if parameters is None or layout is None:
        raise ValueError("unexpected DWML structure")

    def series(tag, type_=None):
        for p in parameters.findall(tag):
            if type_ is None or p.get("type") == type_:
                return _values(p)
        return []

    starts = [t.text for t in layout.findall("start-valid-time")]
    temp, chill = series("temperature", "hourly"), series("temperature", "wind chill")
    pop, wind, gust = series("probability-of-precipitation"), series("wind-speed", "sustained"), series("wind-speed", "gust")
    cloud, qpf = series("cloud-amount"), series("hourly-qpf")

    conditions = []
    weather = parameters.find("weather")
    if weather is not None:
        for wc in weather.findall("weather-conditions"):
            items = []
            for v in wc.findall("value"):
                kind = v.get("weather-type")
                if not kind:
                    continue
                label = " ".join(p for p in (v.get("intensity"), kind) if p and p != "none")
                coverage = v.get("coverage")
                items.append(f"{label} ({coverage})" if coverage else label)
            conditions.append(items)

    def at(seq, i):
        return seq[i] if i < len(seq) else None

    rows = []
    for i in range(min(hours, len(starts))):
        rows.append({
            "start": starts[i],
            "temp_f": at(temp, i),
            "wind_chill_f": at(chill, i),
            "precip_chance_pct": at(pop, i),
            "liquid_precip_in": at(qpf, i),
            "wind_mph": at(wind, i),
            "gust_mph": at(gust, i),
            "cloud_pct": at(cloud, i),
            "weather": at(conditions, i) or [],
        })
    height = location.findtext("height") if location is not None else None
    return {
        "location": (location.findtext("description") if location is not None else None) or "Donner Summit",
        "elevation_ft": int(height) if height else None,
        "units": "temp F, wind mph, precipitation inches of liquid water (snow is roughly 10x)",
        "hourly": rows,
    }


def fetch_forecast(hours: int) -> dict:
    return parse_forecast(http_get(FORECAST_URL), hours)


def fetch_alerts() -> list:
    data = json.loads(http_get(ALERTS_URL))
    return [
        {
            "event": f["properties"].get("event"),
            "severity": f["properties"].get("severity"),
            "headline": f["properties"].get("headline"),
            "onset": f["properties"].get("onset") or f["properties"].get("effective"),
            "ends": f["properties"].get("ends") or f["properties"].get("expires"),
            "description": (f["properties"].get("description") or "")[:1200],
        }
        for f in data.get("features", [])
    ]


# --------------------------------------------------------------------------- Caltrans

def _f(value, default=None):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def fetch_chain_control() -> dict:
    rows = json.loads(http_get(CHAIN_URL))["data"]
    by_direction: dict = {}
    for r in rows:
        cc = r["cc"]
        loc = cc["location"]
        if loc.get("route") != ROUTE or cc.get("inService") != "true":
            continue
        by_direction.setdefault(loc["direction"], {}).setdefault(loc["locationName"], (cc, loc))

    result = {}
    for direction, locations in sorted(by_direction.items()):
        ordered = sorted(locations.values(), key=lambda t: _f(t[1].get("milepost"), 0.0))
        if direction == "West":
            ordered.reverse()  # list in direction of travel
        controlled = [
            {
                "location": loc["locationName"],
                "milepost": _f(loc.get("milepost")),
                "elevation_ft": _f(loc.get("elevation")),
                "status": cc["statusData"]["status"],
                "description": cc["statusData"]["statusDescription"],
                "since": f'{cc["statusData"]["statusTimestamp"]["statusDate"]} {cc["statusData"]["statusTimestamp"]["statusTime"]}',
            }
            for cc, loc in ordered
            if cc["statusData"]["status"] != "R-0"
        ]
        result[direction] = {
            "chain_control_in_effect": bool(controlled),
            "controlled_locations": controlled,
            "checkpoints_reporting": len(ordered),
        }
    if not result:
        raise ValueError("no I-80 chain control records found")
    return result


def _in_range(milepost) -> bool:
    mp = _f(milepost)
    return mp is not None and MILEPOST_RANGE[0] <= mp <= MILEPOST_RANGE[1]


def fetch_closures(hours: int) -> list:
    rows = json.loads(http_get(CLOSURES_URL))["data"]
    now = datetime.now(PACIFIC)
    horizon = now + timedelta(hours=hours)
    out = []
    for r in rows:
        lcs = r["lcs"]
        begin, end = lcs["location"]["begin"], lcs["location"]["end"]
        if begin.get("beginRoute") != ROUTE or not _in_range(begin.get("beginMilepost")):
            continue
        c = lcs["closure"]
        if c.get("facility") == "Surface Street":
            continue  # local road, not I-80 itself
        t = c["closureTimestamp"]
        try:
            start = datetime.fromtimestamp(int(t["closureStartEpoch"]), PACIFIC)
            stop = datetime.fromtimestamp(int(t["closureEndEpoch"]), PACIFIC)
        except (KeyError, ValueError):
            continue
        if stop < now or start > horizon:
            continue  # already over, or starts after the forecast window
        out.append({
            "direction": lcs["location"].get("travelFlowDirection"),
            "from": begin.get("beginLocationName"),
            "to": end.get("endLocationName"),
            "milepost": _f(begin.get("beginMilepost")),
            "type": c.get("typeOfClosure"),
            "work": c.get("typeOfWork"),
            "facility": c.get("facility"),
            "lanes_closed": c.get("lanesClosed"),
            "total_lanes": c.get("totalExistingLanes"),
            "estimated_delay": c.get("estimatedDelay"),
            "start": start.isoformat(timespec="minutes"),
            "end": stop.isoformat(timespec="minutes"),
            "active_now": start <= now <= stop,
        })
    out.sort(key=lambda x: (not x["active_now"], x["start"]))
    return out


def fetch_signs() -> list:
    rows = json.loads(http_get(SIGNS_URL))["data"]
    out = []
    for r in rows:
        cms = r["cms"]
        loc = cms["location"]
        if loc.get("route") != ROUTE or not _in_range(loc.get("milepost")):
            continue
        msg = cms.get("message", {})
        lines = []
        for phase in ("phase1", "phase2"):
            p = msg.get(phase, {})
            text = " ".join(p.get(f"{phase}Line{n}", "").strip() for n in (1, 2, 3)).strip()
            if text:
                lines.append(text)
        if not lines:
            continue  # blank sign
        out.append({
            "sign": loc.get("locationName"),
            "direction": loc.get("direction"),
            "milepost": _f(loc.get("milepost")),
            "message": " | ".join(lines),
            "posted": f'{msg.get("messageTimestamp", {}).get("messageDate", "")} {msg.get("messageTimestamp", {}).get("messageTime", "")}'.strip(),
        })
    out.sort(key=lambda x: (x["direction"] or "", x["milepost"] or 0))
    return out


# --------------------------------------------------------------------------- main

def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--hours", type=int, default=48, help="forecast/closure window in hours (default 48)")
    args = ap.parse_args()

    jobs = {
        "forecast": lambda: fetch_forecast(args.hours),
        "alerts": fetch_alerts,
        "chain_control": fetch_chain_control,
        "lane_closures": lambda: fetch_closures(args.hours),
        "message_signs": fetch_signs,
    }
    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        futures = {name: pool.submit(fn) for name, fn in jobs.items()}

    output: dict = {
        "current_time": datetime.now(PACIFIC).strftime("%A %Y-%m-%d %H:%M %Z"),
        "route": f"{ROUTE} Donner Pass (Auburn - Truckee)",
        "errors": {},
    }
    for name, future in futures.items():
        try:
            output[name] = future.result()
        except Exception as e:  # one broken source must not lose the others
            output[name] = None
            output["errors"][name] = f"{type(e).__name__}: {e}"
    json.dump(output, sys.stdout, indent=1)
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
