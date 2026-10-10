import pandas as pd
import numpy as np

from sklearn.linear_model import LinearRegression
from sklearn.ensemble import RandomForestRegressor
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score

FILE = "chrome/data/processed/buoy10_model_table.csv"

df = pd.read_csv(FILE)
df["date"] = pd.to_datetime(df["date"])

df = df[df["date"].dt.month == 8].copy()

target = "chinook_encounter_cpue"

mn = "river_discharge_min_cfs"
mx = "river_discharge_max_cfs"

# --------------------------------------------------
# ENGINEER TIDAL-FLOW FEATURES
# --------------------------------------------------

df["flow_swing"] = df[mx] - df[mn]

df["flow_midpoint"] = (
    df[mx] + df[mn]
) / 2

# Positive number representing strength of reverse flow
df["reverse_flow_magnitude"] = (
    -df[mn]
).clip(lower=0)

# Forward-flow magnitude
df["forward_flow_magnitude"] = (
    df[mx]
).clip(lower=0)

# Positive = forward flow dominates
# Negative = reverse flow dominates
df["flow_balance"] = (
    df["forward_flow_magnitude"]
    - df["reverse_flow_magnitude"]
)

# Relative balance scaled by total movement
denominator = (
    df["forward_flow_magnitude"]
    + df["reverse_flow_magnitude"]
)

df["flow_balance_ratio"] = np.where(
    denominator > 0,
    df["flow_balance"] / denominator,
    np.nan
)

feature_sets = {
    "Min + max":
        [mn, mx],

    "Flow swing":
        ["flow_swing"],

    "Flow midpoint":
        ["flow_midpoint"],

    "Reverse magnitude":
        ["reverse_flow_magnitude"],

    "Forward magnitude":
        ["forward_flow_magnitude"],

    "Flow balance":
        ["flow_balance"],

    "Balance ratio":
        ["flow_balance_ratio"],

    "Swing + midpoint":
        ["flow_swing", "flow_midpoint"],

    "Forward + reverse":
        [
            "forward_flow_magnitude",
            "reverse_flow_magnitude"
        ],

    "Swing + balance":
        [
            "flow_swing",
            "flow_balance"
        ],

    "Swing + balance ratio":
        [
            "flow_swing",
            "flow_balance_ratio"
        ],

    "All engineered":
        [
            "flow_swing",
            "flow_midpoint",
            "reverse_flow_magnitude",
            "forward_flow_magnitude",
            "flow_balance",
            "flow_balance_ratio"
        ],
}

all_features = list(
    dict.fromkeys(
        feature
        for features in feature_sets.values()
        for feature in features
    )
)

data = df.dropna(
    subset=all_features + [target]
).copy()

train = data[data["year"] < 2026].copy()
test = data[data["year"] == 2026].copy()

print("\n=== ENGINEERED FLOW TEST ===")
print("TRAIN: 2023-2025")
print("TEST: 2026")
print("TRAIN ROWS:", len(train))
print("TEST ROWS:", len(test))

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
    ),
}

results = []

for feature_name, features in feature_sets.items():

    X_train = train[features]
    y_train = train[target]

    X_test = test[features]
    y_test = test[target]

    for model_name, make_model in models.items():

        model = make_model()
        model.fit(X_train, y_train)

        pred = model.predict(X_test)

        mae = mean_absolute_error(y_test, pred)
        rmse = mean_squared_error(y_test, pred) ** 0.5
        r2 = r2_score(y_test, pred)

        results.append({
            "model": model_name,
            "features": feature_name,
            "n_features": len(features),
            "MAE": mae,
            "RMSE": rmse,
            "R2": r2,
        })

summary = (
    pd.DataFrame(results)
    .sort_values("R2", ascending=False)
)

print("\n=== 2026 HOLDOUT: BEST TO WORST ===")

print(
    summary.to_string(
        index=False,
        formatters={
            "MAE": "{:.4f}".format,
            "RMSE": "{:.4f}".format,
            "R2": "{:.4f}".format,
        }
    )
)
