import pandas as pd

from sklearn.linear_model import LinearRegression
from sklearn.ensemble import RandomForestRegressor
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score

FILE = "chrome/data/processed/buoy10_model_table.csv"

df = pd.read_csv(FILE)
df["date"] = pd.to_datetime(df["date"])

# August only
df = df[df["date"].dt.month == 8].copy()

target = "chinook_encounter_cpue"

mean_flow = "river_discharge_mean_cfs"
min_flow = "river_discharge_min_cfs"
max_flow = "river_discharge_max_cfs"
flow_range = "river_discharge_range_cfs"

feature_sets = {
    "Mean flow":
        [mean_flow],

    "Minimum flow":
        [min_flow],

    "Maximum flow":
        [max_flow],

    "Flow range":
        [flow_range],

    "Mean + range":
        [mean_flow, flow_range],

    "Min + max":
        [min_flow, max_flow],

    "Mean + min":
        [mean_flow, min_flow],

    "Mean + max":
        [mean_flow, max_flow],

    "Min + range":
        [min_flow, flow_range],

    "Max + range":
        [max_flow, flow_range],

    "All flow":
        [mean_flow, min_flow, max_flow, flow_range],
}

all_features = [
    mean_flow,
    min_flow,
    max_flow,
    flow_range,
]

data = df.dropna(
    subset=all_features + [target]
).copy()

train = data[data["year"] < 2026].copy()
test = data[data["year"] == 2026].copy()

print("\n=== FLOW ABLATION ===")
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
