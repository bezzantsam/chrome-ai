import pandas as pd
import numpy as np
from datetime import datetime
from math import sin, cos, tan, acos, asin, atan, radians, degrees, floor

RAW = "chrome/data/raw/usgs_columbia/columbia_2014_2026.rdb"
OUT = "chrome/data/processed/sunrise_flow_daily.csv"

LAT = 46.1879
LON = -123.8313


def sunrise_local(date):
    n = date.timetuple().tm_yday
    lng_hour = LON / 15.0
    t = n + ((6 - lng_hour) / 24)

    M = (0.9856 * t) - 3.289

    L = (
        M
        + 1.916 * sin(radians(M))
        + 0.020 * sin(radians(2 * M))
        + 282.634
    ) % 360

    RA = degrees(
        atan(0.91764 * tan(radians(L)))
    ) % 360

    Lq = floor(L / 90) * 90
    RAq = floor(RA / 90) * 90

    RA += Lq - RAq
    RA /= 15

    sin_dec = 0.39782 * sin(radians(L))
    cos_dec = cos(asin(sin_dec))

    cos_h = (
        cos(radians(90.833))
        - sin_dec * sin(radians(LAT))
    ) / (
        cos_dec * cos(radians(LAT))
    )

    H = 360 - degrees(acos(cos_h))
    H /= 15

    T = H + RA - 0.06571 * t - 6.622
    UT = (T - lng_hour) % 24
    local_hour = (UT - 7) % 24

    hour = int(local_hour)
    minute = int(round((local_hour - hour) * 60))

    if minute == 60:
        hour += 1
        minute = 0

    return datetime(
        date.year,
        date.month,
        date.day,
        hour,
        minute
    )


# --------------------------------------------------
# LOAD 5-MINUTE USGS DATA
# --------------------------------------------------

df = pd.read_csv(
    RAW,
    sep="\t",
    comment="#",
    skiprows=[1],
    low_memory=False
)

df["datetime"] = pd.to_datetime(
    df["datetime"],
    format="%Y-%m-%d %H:%M",
    errors="coerce"
)

df["flow"] = pd.to_numeric(
    df["117365_00060"],
    errors="coerce"
)

df = df.dropna(
    subset=["datetime", "flow"]
).copy()

# August only — that's our current fishery
df = df[
    df["datetime"].dt.month == 8
].copy()

df["date"] = df["datetime"].dt.normalize()


# --------------------------------------------------
# SUNRISE-CENTERED FLOW FEATURES
# --------------------------------------------------

rows = []

for date, day in df.groupby("date"):

    sunrise = sunrise_local(
        date.to_pydatetime()
    )

    start = sunrise - pd.Timedelta(hours=2)
    end = sunrise + pd.Timedelta(hours=2)

    window = day[
        (day["datetime"] >= start)
        & (day["datetime"] <= end)
    ].copy()

    if len(window) == 0:
        continue

    window["minutes_from_sunrise"] = (
        window["datetime"] - sunrise
    ).dt.total_seconds() / 60

    # observation closest to sunrise
    idx = (
        window["minutes_from_sunrise"]
        .abs()
        .idxmin()
    )

    flow_at_sunrise = window.loc[idx, "flow"]

    # before and after sunrise separately
    before = window[
        window["datetime"] < sunrise
    ]

    after = window[
        window["datetime"] >= sunrise
    ]

    # Did flow cross zero in this four-hour window?
    has_positive = (window["flow"] > 0).any()
    has_negative = (window["flow"] < 0).any()

    zero_crossing = int(
        has_positive and has_negative
    )

    rows.append({
        "date": date,

        "flow_at_sunrise_cfs":
            flow_at_sunrise,

        "sunrise_flow_mean_cfs":
            window["flow"].mean(),

        "sunrise_flow_min_cfs":
            window["flow"].min(),

        "sunrise_flow_max_cfs":
            window["flow"].max(),

        "sunrise_flow_swing_cfs":
            window["flow"].max()
            - window["flow"].min(),

        "sunrise_flow_std_cfs":
            window["flow"].std(),

        "pre_sunrise_flow_mean_cfs":
            before["flow"].mean(),

        "post_sunrise_flow_mean_cfs":
            after["flow"].mean(),

        "sunrise_flow_change_cfs":
            after["flow"].mean()
            - before["flow"].mean(),

        "sunrise_zero_crossing":
            zero_crossing,

        "sunrise_window_observations":
            len(window)
    })


out = pd.DataFrame(rows)

out.to_csv(
    OUT,
    index=False
)

print("\n=== SUNRISE FLOW FEATURES ===")
print("ROWS:", len(out))
print("DATE RANGE:", out["date"].min(), "to", out["date"].max())
print("SAVED:", OUT)

print("\n=== AUGUST 18, 2026 ===")

print(
    out[
        out["date"] == pd.Timestamp("2026-08-18")
    ].to_string(index=False)
)

print("\n=== ZERO CROSSING FREQUENCY ===")

print(
    out["sunrise_zero_crossing"]
    .value_counts()
    .sort_index()
)
