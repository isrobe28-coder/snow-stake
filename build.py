"""Fetch live mountain weather and bake it into the Snow Stake page.

Sources: Open-Meteo (HRRR/NBM/GFS blend, elevation-corrected for base and
summit) and the National Weather Service point forecasts.
Usage: python3 build.py   -> writes snow-stake.html next to this file.
"""
import json, os, re, sys, urllib.request, datetime as dt
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
UA = {"User-Agent": "snow-stake-ski-weather (personal use)", "Accept": "application/geo+json"}

RESORTS = [
    dict(id="copper", name="Copper Mountain", state="CO", lat=39.5022, lon=-106.1497, base=9712, summit=12313,
         report="https://www.coppercolorado.com/the-mountain/conditions-weather/snow-report"),
    dict(id="willamette", name="Willamette Pass", state="OR", lat=43.6012, lon=-122.0336, base=5120, summit=6683,
         report="https://www.willamettepass.ski/weather-conditions-webcams/"),
    dict(id="stevens", name="Stevens Pass", state="WA", lat=47.7448, lon=-121.0890, base=4061, summit=5845,
         report="https://www.stevenspass.com/the-mountain/mountain-conditions/weather-report.aspx"),
    dict(id="bachelor", name="Mt. Bachelor", state="OR", lat=43.9792, lon=-121.6886, base=6300, summit=9065,
         report="https://www.mtbachelor.com/the-mountain/mountain-report/"),
    dict(id="crystal", name="Crystal Mountain", state="WA", lat=46.9310, lon=-121.4900, base=4400, summit=7012,
         report="https://www.crystalmountainresort.com/the-mountain/mountain-report-and-webcams"),
]
FT = 0.3048
SNOTEL = {"copper": ("415:CO:SNTL", "Copper Mountain", 10500, "1.5 mi from the lifts"),
          "willamette": ("388:OR:SNTL", "Cascade Summit", 5100, "1.5 mi from the lifts"),
          "stevens": ("791:WA:SNTL", "Stevens Pass", 3940, "next to the lifts"),
          "crystal": ("642:WA:SNTL", "Morse Lake", 5400, "2 mi from the lifts")}

def get(url, headers=None):
    req = urllib.request.Request(url, headers=headers or UA)
    with urllib.request.urlopen(req, timeout=25) as r:
        return json.load(r)

def open_meteo():
    pts = [(r, "base") for r in RESORTS] + [(r, "summit") for r in RESORTS]
    q = {
        "latitude": ",".join(str(r["lat"]) for r, _ in pts),
        "longitude": ",".join(str(r["lon"]) for r, _ in pts),
        "elevation": ",".join(str(round(r[k] * FT)) for r, k in pts),
        "current": "temperature_2m,apparent_temperature,weather_code,wind_speed_10m,wind_gusts_10m,wind_direction_10m",
        "hourly": "temperature_2m,snowfall,rain,weather_code,wind_gusts_10m,freezing_level_height",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,snowfall_sum,rain_sum,wind_gusts_10m_max,sunrise,sunset",
        "past_days": 3, "forecast_days": 7, "timezone": "auto",
        "temperature_unit": "fahrenheit", "wind_speed_unit": "mph", "precipitation_unit": "inch",
    }
    url = "https://api.open-meteo.com/v1/forecast?" + "&".join(f"{k}={v}" for k, v in q.items())
    data = get(url, {"User-Agent": UA["User-Agent"]})
    return {(r["id"], k): d for (r, k), d in zip(pts, data)}

def snow_change(values):
    """Measured new snow from hourly depth: depth now minus the lowest depth in the window (3-h rolling median)."""
    v = [x for x in values if x and x.get("value") is not None]
    if len(v) < 6: return None
    t = [dt.datetime.fromisoformat(x["date"].replace(" ", "T")) for x in v]
    d = [x["value"] for x in v]
    med = [sorted(d[max(0, k - 1):k + 2])[len(d[max(0, k - 1):k + 2]) // 2] for k in range(len(d))]
    cur = med[-1]
    fell = lambda h: max(0, cur - min(m for m, tt in zip(med, t) if tt >= t[-1] - dt.timedelta(hours=h)))
    return dict(depth=cur, h24=fell(24), h72=fell(72), asOf=v[-1]["date"].replace(" ", "T"))

def snotel():
    try:
        today = dt.date.today()
        url = ("https://wcc.sc.egov.usda.gov/awdbRestApi/services/v1/data?stationTriplets="
               + ",".join(x[0] for x in SNOTEL.values()) + "&elements=SNWD&duration=HOURLY"
               + f"&beginDate={today - dt.timedelta(days=4)}%2000:00&endDate={today + dt.timedelta(days=1)}%2000:00")
        out = {}
        for st in get(url, {"User-Agent": UA["User-Agent"]}):
            rid = next((k for k, x in SNOTEL.items() if x[0] == st["stationTriplet"]), None)
            if rid and st.get("data"):
                c = snow_change(st["data"][0]["values"])
                if c: out[rid] = dict(c, name=SNOTEL[rid][1], elev=SNOTEL[rid][2], dist=SNOTEL[rid][3])
        return out
    except Exception:
        return {}

def iso_hours(dur):
    """'PT6H' / 'P1D' / 'P1DT3H' -> hours."""
    m = re.fullmatch(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?)?", dur)
    return int(m.group(1) or 0) * 24 + int(m.group(2) or 0) if m else 1

def nws_snow(grid):
    """NWS gridded snowfall (forecaster-edited NDFD) totals for the next 24/72/168 h, inches."""
    now = dt.datetime.now(dt.timezone.utc).replace(minute=0, second=0, microsecond=0)
    hourly = {}
    for v in grid["snowfallAmount"]["values"]:
        start, dur = v["validTime"].split("/")
        t0 = dt.datetime.fromisoformat(start); n = iso_hours(dur)
        for k in range(n):
            hourly[t0 + dt.timedelta(hours=k)] = (v["value"] or 0) / n / 25.4
    def tot(h): return round(sum(x for t, x in hourly.items() if now <= t < now + dt.timedelta(hours=h)), 1)
    return dict(h24=tot(24), h72=tot(72), d7=tot(168), elev=round(grid["elevation"]["value"] / FT))

POINTS_FILE = os.path.join(HERE, "nws_points.json")
try: POINTS = json.load(open(POINTS_FILE))
except Exception: POINTS = {}

def nws(r):
    url = f"https://forecast.weather.gov/MapClick.php?lat={r['lat']}&lon={r['lon']}"
    try:
        if r["id"] not in POINTS:
            pp = get(f"https://api.weather.gov/points/{r['lat']},{r['lon']}")["properties"]
            POINTS[r["id"]] = {"forecast": pp["forecast"], "forecastGridData": pp["forecastGridData"]}
        p = POINTS[r["id"]]
        with ThreadPoolExecutor(2) as ex:  # text forecast and grid in parallel
            ff, gf = ex.submit(get, p["forecast"]), ex.submit(get, p["forecastGridData"])
            periods = ff.result()["properties"]["periods"][:6]
            try: snow = nws_snow(gf.result()["properties"])
            except Exception: snow = None
        return {"periods": [{"name": x["name"], "text": x["detailedForecast"], "temp": x["temperature"]} for x in periods],
                "snow": snow, "url": url}
    except Exception as e:  # NWS is a bonus; the page works on model data alone
        return {"periods": [], "snow": None, "error": str(e), "url": url}

r1 = lambda x: None if x is None else round(x, 1)
r0 = lambda x: None if x is None else round(x)

def shape(r, om):
    b, s = om[(r["id"], "base")], om[(r["id"], "summit")]
    now = s["current"]["time"][:13] + ":00"
    H = s["hourly"]; times = H["time"]
    i = times.index(now) if now in times else 0
    def tot(h, a, z, key="snowfall"):
        return round(sum(v or 0 for v in h[key][max(a, 0):max(z, 0)]), 1)
    def cur(d):
        c = d["current"]
        return dict(t=r0(c["temperature_2m"]), feels=r0(c["apparent_temperature"]), code=c["weather_code"],
                    wind=r0(c["wind_speed_10m"]), gust=r0(c["wind_gusts_10m"]), dir=r0(c["wind_direction_10m"]))
    fl_ft = 1 if s["hourly_units"]["freezing_level_height"] in ("ft", "feet") else 1 / FT
    hours = []
    for j in range(i, min(i + 48, len(times))):
        hours.append([times[j], r0(H["temperature_2m"][j]), r1(H["snowfall"][j]), r1(H["rain"][j]),
                      H["weather_code"][j], r0(H["wind_gusts_10m"][j]),
                      r0((H["freezing_level_height"][j] or 0) * fl_ft), r0(b["hourly"]["temperature_2m"][j])])
    def daily(d):
        D = d["daily"]
        return [[D["time"][k], D["weather_code"][k], r0(D["temperature_2m_max"][k]), r0(D["temperature_2m_min"][k]),
                 r1(D["snowfall_sum"][k]), r1(D["rain_sum"][k]), r0(D["wind_gusts_10m_max"][k])]
                for k in range(len(D["time"]))]
    # Overnight snow per forecast morning: 4pm the day before to 9am, summit
    mornings = []
    for k, day in enumerate(s["daily"]["time"]):
        t9 = f"{day}T09:00"
        if t9 not in times: continue
        z = times.index(t9) + 1
        if z - 17 < 0 or z <= i: continue
        mornings.append([day, tot(H, z - 17, z), tot(b["hourly"], z - 17, z)])
    return dict(**{k: r[k] for k in ("id", "name", "state", "base", "summit", "report")}, now=s["current"]["time"],
                cur=dict(base=cur(b), summit=cur(s)),
                past=dict(h24=tot(H, i - 24, i), h72=tot(H, i - 72, i), b24=tot(b["hourly"], i - 24, i), b72=tot(b["hourly"], i - 72, i)),
                next=dict(h24=tot(H, i, i + 24), h72=tot(H, i, i + 72), d7=tot(H, i, len(times)),
                          b24=tot(b["hourly"], i, i + 24), b72=tot(b["hourly"], i, i + 72), b7=tot(b["hourly"], i, len(times)),
                          rain72=tot(b["hourly"], i, i + 72, "rain")),
                hours=hours, daily=dict(base=daily(b), summit=daily(s)), mornings=mornings)

def main():
    with ThreadPoolExecutor(8) as ex:  # all sources in parallel
        om_f = ex.submit(open_meteo)
        obs_f = ex.submit(snotel)
        nws_f = [ex.submit(nws, r) for r in RESORTS]
        om = om_f.result()
        obs = obs_f.result()
        out = [dict(shape(r, om), nws=f.result(), **({"obs": obs[r["id"]]} if r["id"] in obs else {})) for r, f in zip(RESORTS, nws_f)]
    now = dt.datetime.now(dt.timezone.utc)
    payload = dict(built=now.strftime("%Y-%m-%dT%H:%MZ"), builtMs=int(now.timestamp() * 1000), resorts=out)
    if len(sys.argv) > 2 and sys.argv[1] == "--json":  # hourly GitHub job: just write the data file
        open(sys.argv[2], "w").write(json.dumps(payload, separators=(",", ":")))
        print("wrote", sys.argv[2]); return
    js = json.dumps(payload, separators=(",", ":")).replace("<", "\\u003c")
    tpl = open(os.path.join(HERE, "template.html")).read()
    tpl = re.sub(r"\n[ \t]+", "\n", tpl)  # indentation only; safe for this page's CSS/JS
    open(os.path.join(HERE, "snow-stake.html"), "w").write(tpl.replace("/*__DATA__*/null", js))
    if POINTS: json.dump(POINTS, open(POINTS_FILE, "w"), indent=1)
    open(os.path.join(HERE, "data.json"), "w").write(json.dumps(payload, indent=1))
    print("built", payload["built"], len(js), "bytes of data")

if __name__ == "__main__":
    main()
