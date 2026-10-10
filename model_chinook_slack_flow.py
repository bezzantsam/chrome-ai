import pandas as pd
from pathlib import Path
from datetime import datetime
from math import sin, cos, tan, acos, asin, atan, radians, degrees, floor

from sklearn.ensemble import RandomForestRegressor
from sklearn.linear_model import LinearRegression
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score

LAT = 46.1879
LON = -123.8313
TARGET = "chinook_encounter_cpue"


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
        date.year, date.month, date.day,
        hour, minute
    )


# -------------------------
# BUILD FROZEN SLACK FEATURE
# -------------------------

parts = []

for file in sorted(
    Path("chrome/data/raw/noaa_tides_astoria")
    .glob("astoria_tides_*.csv")
):
    x = pd.read_csv(file)
    x.columns = x.columns.str.strip()

    x["datetime"] = pd.to_datetime(x["Date Time"])
    x["type"] = x["Type"].astype(str).str.strip()

    parts.append(x[["datetime", "type"]])

tides = pd.concat(parts, ignore_index=True)
tides["date"] = tides["datetime"].dt.normalize()

rows = []

for date, day in tides.groupby("date"):

    sunrise = sunrise_local(date.to_pydatetime())

    highs = day[day["type"] == "H"].copy()

    highs["minutes"] = (
        highs["datetime"] - sunrise
    ).dt.total_seconds() / 60

    nearest = highs.loc[
        highs["minutes"].abs().idxmin(),
        "minutes"
    ]

    rows.append({
        "date": date,
        "high_slack_minutes_from_sunrise": nearest,
        "high_slack_abs_minutes": abs(nearest),
        "high_slack_near_sunrise": int(abs(nearest) <= 150)
    })

slack = pd.DataFrame(rows)


# -------------------------
# MODEL DATA
# -------------------------

df = pd.read_csv(
    "chrome/data/processed/buoy10_model_table.csv"
)

df["date"] = pd.to_datetime(df["date"])

df = df[
    df["date"].dt.month == 8
].copy()

df = df.merge(
    slack,
    on="date",
    how="left"
)

feature_sets = {
    "Slack only": [
        "high_slack_near_sunrise"
    ],

    "Flow min + max": [
        "river_discharge_min_cfs",
        "river_discharge_max_cfs"
    ],

    "Slack + flow": [
        "high_slack_near_sunrise",
        "river_discharge_min_cfs",
        "river_discharge_max_cfs"
    ]
}

all_features = list(
    dict.fromkeys(
        f
        for fs in feature_sets.values()
        for f in fs
    )
)

data = df.dropna(
    subset=all_features + [TARGET]
).copy()

train = data[data["year"] < 2026]
test = data[data["year"] == 2026]

print("\nTRAIN:", len(train))
print("TEST:", len(test))


models = {
    "Linear": lambda: Pipeline([
        ("scale", StandardScaler()),
        ("model", LinearRegression())
    ]),

    "Random Forest": lambda: RandomForestRegressor(
        n_estimators=1000,
        max_depth=4,
        min_samples_leaf=4,
        max_features=1.0,
        random_state=42
    )
}


results = []

for feature_name, features in feature_sets.items():

    for model_name, make_model in models.items():

        model = make_model()

        model.fit(
            train[features],
            train[TARGET]
        )

        pred = model.predict(
            test[features]
        )

        results.append({
            "model": model_name,
            "features": feature_name,
            "MAE": mean_absolute_error(
                test[TARGET], pred
            ),
            "RMSE": mean_squared_error(
                test[TARGET], pred
            ) ** 0.5,
            "R2": r2_score(
                test[TARGET], pred
            )
        })


result = (
    pd.DataFrame(results)
    .sort_values("R2", ascending=False)
)

print("\n=== HARD 2026 HOLDOUT ===")

print(
    result.to_string(
        index=False,
        formatters={
            "MAE": "{:.4f}".format,
            "RMSE": "{:.4f}".format,
            "R2": "{:.4f}".format
        }
    )
)
