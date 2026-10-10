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
df["august_day"] = df["date"].dt.day

target = "chinook_encounter_cpue"

tide = [
    "tide_high_ft",
    "tide_low_ft",
    "tide_range_ft",
]

flow = [
    "river_discharge_mean_cfs",
    "river_discharge_min_cfs",
    "river_discharge_max_cfs",
    "river_discharge_range_cfs",
]

turbidity = [
    "river_turbidity_mean",
    "river_turbidity_max",
]

feature_sets = {
    "Season only":
        ["august_day"],

    "Tide only":
        tide,

    "Flow only":
        flow,

    "Turbidity only":
        turbidity,

    "Season + tide":
        ["august_day"] + tide,

    "Season + flow":
        ["august_day"] + flow,

    "Season + turbidity":
        ["august_day"] + turbidity,

    "Season + tide + flow":
        ["august_day"] + tide + flow,

    "Season + tide + turbidity":
        ["august_day"] + tide + turbidity,

    "Season + flow + turbidity":
        ["august_day"] + flow + turbidity,

    "Season + all environment":
        ["august_day"] + tide + flow + turbidity,
}

# Force every model to use identical dates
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

print("\n=== ENVIRONMENTAL ABLATION ===")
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
        max_features=0.75,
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
