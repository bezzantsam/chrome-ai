import pandas as pd
import numpy as np
from pathlib import Path
from datetime import datetime
from math import sin, cos, tan, acos, asin, atan, radians, degrees, floor

from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score
from sklearn.ensemble import RandomForestRegressor


# --------------------------------------------------
# SUNRISE
# --------------------------------------------------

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

    Lquadrant = floor(L / 90) * 90
    RAquadrant = floor(RA / 90) * 90

    RA += Lquadrant - RAquadrant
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

    # August = PDT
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
# LOAD TIDES
# --------------------------------------------------

files = sorted(
    Path("chrome/data/raw/noaa_tides_astoria")
    .glob("astoria_tides_*.csv")
)

parts = []

for file in files:

    x = pd.read_csv(file)
    x.columns = x.columns.str.strip()

    x["datetime"] = pd.to_datetime(x["Date Time"])

    x["tide_type"] = (
        x["Type"]
        .astype(str)
        .str.strip()
    )

    x["height"] = pd.to_numeric(
        x["Prediction"],
        errors="coerce"
    )

    parts.append(
        x[["datetime", "tide_type", "height"]]
    )

tides = pd.concat(
    parts,
    ignore_index=True
).sort_values("datetime")

tides["date"] = tides["datetime"].dt.normalize()


# --------------------------------------------------
# CALCULATE DISTANCE OF HIGH/LOW FROM SUNRISE
# --------------------------------------------------

rows = []

for date, day in tides.groupby("date"):

    sunrise = sunrise_local(
        date.to_pydatetime()
    )

    day = day.copy()

    day["minutes_from_sunrise"] = (
        day["datetime"] - sunrise
    ).dt.total_seconds() / 60

    highs = day[
        day["tide_type"] == "H"
    ].copy()

    lows = day[
        day["tide_type"] == "L"
    ].copy()

    high_idx = (
        highs["minutes_from_sunrise"]
        .abs()
        .idxmin()
    )

    low_idx = (
        lows["minutes_from_sunrise"]
        .abs()
        .idxmin()
    )

    high_minutes = highs.loc[
        high_idx,
        "minutes_from_sunrise"
    ]

    low_minutes = lows.loc[
        low_idx,
        "minutes_from_sunrise"
    ]

    row = {
        "date": date,
        "high_minutes_from_sunrise": high_minutes,
        "low_minutes_from_sunrise": low_minutes,
        "high_abs_minutes": abs(high_minutes),
        "low_abs_minutes": abs(low_minutes),
    }

    # Test multiple definitions rather than
    # choosing one arbitrary sunrise window.
    for window in [30, 60, 90, 120]:

        row[f"high_within_{window}m"] = int(
            abs(high_minutes) <= window
        )

        row[f"low_within_{window}m"] = int(
            abs(low_minutes) <= window
        )

        row[f"either_within_{window}m"] = int(
            (abs(high_minutes) <= window)
            or
            (abs(low_minutes) <= window)
        )

    rows.append(row)


timing = pd.DataFrame(rows)


# --------------------------------------------------
# FISHING DATA
# --------------------------------------------------

fish = pd.read_csv(
    "chrome/data/processed/buoy10_model_table.csv"
)

fish["date"] = pd.to_datetime(fish["date"])

fish = fish[
    fish["date"].dt.month == 8
].copy()

target = "chinook_encounter_cpue"

df = fish.merge(
    timing,
    on="date",
    how="left"
)


# --------------------------------------------------
# FIRST: PURE DESCRIPTIVE TEST
# --------------------------------------------------

print("\n=== SUNRISE SLACK DESCRIPTIVE RESULTS ===")

for window in [30, 60, 90, 120]:

    print(f"\n--- +/- {window} MINUTES ---")

    for tide_type in ["high", "low", "either"]:

        col = f"{tide_type}_within_{window}m"

        yes = df.loc[
            df[col] == 1,
            target
        ]

        no = df.loc[
            df[col] == 0,
            target
        ]

        print(
            f"{tide_type.upper():6s} "
            f"YES n={len(yes):3d} "
            f"mean={yes.mean():.3f} "
            f"median={yes.median():.3f} | "
            f"NO n={len(no):3d} "
            f"mean={no.mean():.3f} "
            f"median={no.median():.3f}"
        )


# --------------------------------------------------
# HARD 2026 HOLDOUT
# --------------------------------------------------

feature_sets = {}

for window in [30, 60, 90, 120]:

    feature_sets[f"High +/-{window}m"] = [
        f"high_within_{window}m"
    ]

    feature_sets[f"Low +/-{window}m"] = [
        f"low_within_{window}m"
    ]

    feature_sets[f"Either +/-{window}m"] = [
        f"either_within_{window}m"
    ]

feature_sets["Continuous high distance"] = [
    "high_abs_minutes"
]

feature_sets["Continuous low distance"] = [
    "low_abs_minutes"
]

feature_sets["High + low distance"] = [
    "high_abs_minutes",
    "low_abs_minutes"
]


all_features = list(
    dict.fromkeys(
        f
        for features in feature_sets.values()
        for f in features
    )
)

data = df.dropna(
    subset=all_features + [target]
).copy()

train = data[
    data["year"] < 2026
].copy()

test = data[
    data["year"] == 2026
].copy()


results = []

for name, features in feature_sets.items():

    model = RandomForestRegressor(
        n_estimators=1000,
        max_depth=3,
        min_samples_leaf=4,
        random_state=42
    )

    model.fit(
        train[features],
        train[target]
    )

    pred = model.predict(
        test[features]
    )

    results.append({
        "feature": name,
        "MAE": mean_absolute_error(
            test[target],
            pred
        ),
        "RMSE": mean_squared_error(
            test[target],
            pred
        ) ** 0.5,
        "R2": r2_score(
            test[target],
            pred
        )
    })


results = (
    pd.DataFrame(results)
    .sort_values("R2", ascending=False)
)

print("\n=== 2026 HARD HOLDOUT ===")

print(
    results.to_string(
        index=False,
        formatters={
            "MAE": "{:.4f}".format,
            "RMSE": "{:.4f}".format,
            "R2": "{:.4f}".format
        }
    )
)
