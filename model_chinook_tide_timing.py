import pandas as pd
import numpy as np
from pathlib import Path
from datetime import datetime, timedelta
from math import sin, cos, tan, acos, asin, atan, radians, degrees, floor

from sklearn.linear_model import LinearRegression
from sklearn.ensemble import RandomForestRegressor
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score


# --------------------------------------------------
# SUNRISE CALCULATION
# Astoria approximate coordinates
# --------------------------------------------------

LAT = 46.1879
LON = -123.8313


def sunrise_local(date):
    """
    Approximate NOAA-style sunrise calculation.
    Returns local Pacific clock time as datetime.
    """

    n = date.timetuple().tm_yday
    lng_hour = LON / 15.0

    t = n + ((6 - lng_hour) / 24)

    M = (0.9856 * t) - 3.289

    L = (
        M
        + (1.916 * sin(radians(M)))
        + (0.020 * sin(radians(2 * M)))
        + 282.634
    ) % 360

    RA = degrees(
        atan(
            0.91764 * tan(radians(L))
        )
    ) % 360

    Lquadrant = floor(L / 90) * 90
    RAquadrant = floor(RA / 90) * 90

    RA = RA + (Lquadrant - RAquadrant)
    RA = RA / 15

    sin_dec = 0.39782 * sin(radians(L))
    cos_dec = cos(asin(sin_dec))

    cos_h = (
        cos(radians(90.833))
        - (sin_dec * sin(radians(LAT)))
    ) / (
        cos_dec * cos(radians(LAT))
    )

    H = 360 - degrees(acos(cos_h))
    H = H / 15

    T = H + RA - (0.06571 * t) - 6.622

    UT = (T - lng_hour) % 24

    # August in Astoria = PDT = UTC - 7
    local_hour = (UT - 7) % 24

    hours = int(local_hour)
    minutes = int(round((local_hour - hours) * 60))

    if minutes == 60:
        hours += 1
        minutes = 0

    return datetime(
        date.year,
        date.month,
        date.day,
        hours,
        minutes
    )


# --------------------------------------------------
# LOAD TIDE EVENTS
# --------------------------------------------------

files = sorted(
    Path("chrome/data/raw/noaa_tides_astoria")
    .glob("astoria_tides_*.csv")
)

tides = []

for file in files:

    x = pd.read_csv(file)

    x.columns = x.columns.str.strip()

    x["datetime"] = pd.to_datetime(
        x["Date Time"]
    )

    x["tide_height_ft"] = pd.to_numeric(
        x["Prediction"],
        errors="coerce"
    )

    x["tide_type"] = (
        x["Type"]
        .astype(str)
        .str.strip()
    )

    tides.append(
        x[
            [
                "datetime",
                "tide_height_ft",
                "tide_type"
            ]
        ]
    )

tides = pd.concat(
    tides,
    ignore_index=True
).sort_values("datetime")

tides["date"] = tides["datetime"].dt.normalize()


# --------------------------------------------------
# BUILD DAILY SUNRISE / TIDE FEATURES
# --------------------------------------------------

rows = []

for date, day in tides.groupby("date"):

    date_py = date.to_pydatetime()

    sunrise = sunrise_local(date_py)

    fishing_end = sunrise.replace(
        hour=14,
        minute=0,
        second=0
    )

    day = day.copy()

    day["minutes_from_sunrise"] = (
        day["datetime"] - sunrise
    ).dt.total_seconds() / 60

    highs = day[day["tide_type"] == "H"].copy()
    lows = day[day["tide_type"] == "L"].copy()

    # Nearest high to sunrise
    if len(highs):
        idx = (
            highs["minutes_from_sunrise"]
            .abs()
            .idxmin()
        )

        high_minutes = highs.loc[
            idx,
            "minutes_from_sunrise"
        ]

        high_height = highs.loc[
            idx,
            "tide_height_ft"
        ]

    else:
        high_minutes = np.nan
        high_height = np.nan

    # Nearest low to sunrise
    if len(lows):
        idx = (
            lows["minutes_from_sunrise"]
            .abs()
            .idxmin()
        )

        low_minutes = lows.loc[
            idx,
            "minutes_from_sunrise"
        ]

        low_height = lows.loc[
            idx,
            "tide_height_ft"
        ]

    else:
        low_minutes = np.nan
        low_height = np.nan

    # Any tide event within +/- 1 hour of sunrise
    near_sunrise = day[
        day["minutes_from_sunrise"].abs() <= 60
    ]

    high_near_sunrise = int(
        (
            (near_sunrise["tide_type"] == "H")
        ).any()
    )

    low_near_sunrise = int(
        (
            (near_sunrise["tide_type"] == "L")
        ).any()
    )

    any_turn_near_sunrise = int(
        len(near_sunrise) > 0
    )

    # Tide turns occurring from sunrise through 2 PM
    fishing_window = day[
        (day["datetime"] >= sunrise)
        & (day["datetime"] <= fishing_end)
    ].copy()

    turns_before_2pm = len(fishing_window)

    highs_before_2pm = int(
        (fishing_window["tide_type"] == "H").sum()
    )

    lows_before_2pm = int(
        (fishing_window["tide_type"] == "L").sum()
    )

    two_turns_before_2pm = int(
        turns_before_2pm >= 2
    )

    # Minutes from sunrise to nearest tide turn
    if len(day):
        nearest_turn_minutes = (
            day["minutes_from_sunrise"]
            .abs()
            .min()
        )
    else:
        nearest_turn_minutes = np.nan

    rows.append({
        "date": date,

        "sunrise_hour":
            sunrise.hour + sunrise.minute / 60,

        "nearest_high_minutes":
            high_minutes,

        "nearest_low_minutes":
            low_minutes,

        "nearest_high_height_ft":
            high_height,

        "nearest_low_height_ft":
            low_height,

        "nearest_turn_abs_minutes":
            nearest_turn_minutes,

        "high_within_60m_sunrise":
            high_near_sunrise,

        "low_within_60m_sunrise":
            low_near_sunrise,

        "any_turn_within_60m_sunrise":
            any_turn_near_sunrise,

        "turns_sunrise_to_2pm":
            turns_before_2pm,

        "highs_sunrise_to_2pm":
            highs_before_2pm,

        "lows_sunrise_to_2pm":
            lows_before_2pm,

        "two_turns_before_2pm":
            two_turns_before_2pm,
    })


timing = pd.DataFrame(rows)


# --------------------------------------------------
# LOAD FISHING DATA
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
# FEATURE SETS
# --------------------------------------------------

feature_sets = {

    "Nearest turn timing": [
        "nearest_turn_abs_minutes"
    ],

    "High timing": [
        "nearest_high_minutes"
    ],

    "Low timing": [
        "nearest_low_minutes"
    ],

    "High + low timing": [
        "nearest_high_minutes",
        "nearest_low_minutes"
    ],

    "Sunrise +/-60 flags": [
        "high_within_60m_sunrise",
        "low_within_60m_sunrise"
    ],

    "Two turns before 2pm": [
        "two_turns_before_2pm"
    ],

    "Morning turn count": [
        "turns_sunrise_to_2pm"
    ],

    "Timing + turn count": [
        "nearest_high_minutes",
        "nearest_low_minutes",
        "turns_sunrise_to_2pm"
    ],

    "Full tide timing": [
        "nearest_high_minutes",
        "nearest_low_minutes",
        "nearest_turn_abs_minutes",
        "high_within_60m_sunrise",
        "low_within_60m_sunrise",
        "turns_sunrise_to_2pm",
        "two_turns_before_2pm"
    ]
}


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


print("\n=== SUNRISE / TIDE TIMING TEST ===")
print("TRAIN ROWS:", len(train))
print("TEST ROWS:", len(test))


# --------------------------------------------------
# SHOW AUGUST 18 EXAMPLE
# --------------------------------------------------

example = data[
    data["date"] == "2026-08-18"
]

print("\n=== AUGUST 18, 2026 ===")

cols = [
    "date",
    target,
    "sunrise_hour",
    "nearest_high_minutes",
    "nearest_low_minutes",
    "high_within_60m_sunrise",
    "low_within_60m_sunrise",
    "turns_sunrise_to_2pm",
    "two_turns_before_2pm"
]

print(
    example[cols]
    .round(3)
    .to_string(index=False)
)


# --------------------------------------------------
# HARD 2026 HOLDOUT
# --------------------------------------------------

models = {

    "Linear": lambda: Pipeline([
        ("scale", StandardScaler()),
        ("model", LinearRegression())
    ]),

    "Random Forest": lambda:
        RandomForestRegressor(
            n_estimators=1000,
            max_depth=4,
            min_samples_leaf=4,
            max_features=1.0,
            random_state=42
        )
}


results = []

for feature_name, features in feature_sets.items():

    X_train = train[features]
    y_train = train[target]

    X_test = test[features]
    y_test = test[target]

    for model_name, make_model in models.items():

        model = make_model()

        model.fit(
            X_train,
            y_train
        )

        pred = model.predict(
            X_test
        )

        mae = mean_absolute_error(
            y_test,
            pred
        )

        rmse = (
            mean_squared_error(
                y_test,
                pred
            ) ** 0.5
        )

        r2 = r2_score(
            y_test,
            pred
        )

        results.append({
            "model": model_name,
            "features": feature_name,
            "MAE": mae,
            "RMSE": rmse,
            "R2": r2
        })


summary = (
    pd.DataFrame(results)
    .sort_values(
        "R2",
        ascending=False
    )
)


print(
    "\n=== 2026 HOLDOUT: BEST TO WORST ==="
)

print(
    summary.to_string(
        index=False,
        formatters={
            "MAE": "{:.4f}".format,
            "RMSE": "{:.4f}".format,
            "R2": "{:.4f}".format
        }
    )
)
