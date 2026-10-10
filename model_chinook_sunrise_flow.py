import pandas as pd

from sklearn.ensemble import RandomForestRegressor
from sklearn.linear_model import LinearRegression
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.metrics import (
    mean_absolute_error,
    mean_squared_error,
    r2_score
)

TARGET = "chinook_encounter_cpue"

fish = pd.read_csv(
    "chrome/data/processed/buoy10_model_table.csv"
)

flow = pd.read_csv(
    "chrome/data/processed/sunrise_flow_daily.csv"
)

fish["date"] = pd.to_datetime(fish["date"])
flow["date"] = pd.to_datetime(flow["date"])

# August fishing days only
df = fish[
    fish["date"].dt.month == 8
].copy()

df = df.merge(
    flow,
    on="date",
    how="left"
)

feature_sets = {

    "Daily min + max": [
        "river_discharge_min_cfs",
        "river_discharge_max_cfs"
    ],

    "Flow at sunrise": [
        "flow_at_sunrise_cfs"
    ],

    "Sunrise min + max": [
        "sunrise_flow_min_cfs",
        "sunrise_flow_max_cfs"
    ],

    "Sunrise mean + swing": [
        "sunrise_flow_mean_cfs",
        "sunrise_flow_swing_cfs"
    ],

    "Before + after": [
        "pre_sunrise_flow_mean_cfs",
        "post_sunrise_flow_mean_cfs"
    ],

    "Change + crossing": [
        "sunrise_flow_change_cfs",
        "sunrise_zero_crossing"
    ],

    "Sunrise core": [
        "flow_at_sunrise_cfs",
        "sunrise_flow_min_cfs",
        "sunrise_flow_max_cfs",
        "sunrise_flow_change_cfs",
        "sunrise_zero_crossing"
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
    subset=all_features + [TARGET]
).copy()

train = data[data["year"] < 2026]
test = data[data["year"] == 2026]

print("\n=== DATA ===")
print("TRAIN:", len(train))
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

rows = []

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

        rows.append({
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
    pd.DataFrame(rows)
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

print("\n=== 2026 ZERO-CROSSING DESCRIPTIVE CHECK ===")

check = (
    test.groupby("sunrise_zero_crossing")[TARGET]
    .agg(["count", "mean", "median"])
)

print(
    check.to_string(
        formatters={
            "mean": "{:.3f}".format,
            "median": "{:.3f}".format
        }
    )
)
