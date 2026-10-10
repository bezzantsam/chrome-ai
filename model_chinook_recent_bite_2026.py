import pandas as pd

from sklearn.linear_model import LinearRegression
from sklearn.ensemble import RandomForestRegressor
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

FILE = "chrome/data/processed/buoy10_model_table.csv"

df = pd.read_csv(FILE)
df["date"] = pd.to_datetime(df["date"])
df = df.sort_values(["year", "date"]).copy()

target = "chinook_encounter_cpue"

# --------------------------------------------------
# LEAKAGE-SAFE RECENT BITE FEATURES
#
# Everything is shifted by one day first.
# Today's CPUE never predicts today's CPUE.
# --------------------------------------------------

df["cpue_yesterday"] = (
    df.groupby("year")[target]
    .shift(1)
)

df["cpue_prev_3d"] = (
    df.groupby("year")[target]
    .transform(
        lambda x: x.shift(1).rolling(
            window=3,
            min_periods=1
        ).mean()
    )
)

df["cpue_prev_7d"] = (
    df.groupby("year")[target]
    .transform(
        lambda x: x.shift(1).rolling(
            window=7,
            min_periods=1
        ).mean()
    )
)

# August only
df = df[df["date"].dt.month == 8].copy()
df["august_day"] = df["date"].dt.day

environment = [
    "tide_high_ft",
    "tide_low_ft",
    "river_discharge_mean_cfs",
    "river_discharge_range_cfs",
    "river_turbidity_mean",
]

recent_bite = [
    "cpue_yesterday",
    "cpue_prev_3d",
    "cpue_prev_7d",
]

feature_sets = {
    "Season only":
        ["august_day"],

    "Season + environment":
        ["august_day"] + environment,

    "Recent bite only":
        recent_bite,

    "Season + recent bite":
        ["august_day"] + recent_bite,

    "Season + environment + recent bite":
        ["august_day"] + environment + recent_bite,
}

# Use identical rows for every model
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

# --------------------------------------------------
# HARD YEAR SPLIT
# --------------------------------------------------

train = data[data["year"] < 2026].copy()
test = data[data["year"] == 2026].copy()

print("\n=== HARD 2026 HOLDOUT ===")
print("TRAIN YEARS:", sorted(train["year"].unique()))
print("TRAIN ROWS:", len(train))
print("TEST YEAR: 2026")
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
    )
}

results = []

best_r2 = float("-inf")
best_name = None
best_pred = None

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
            "MAE": mae,
            "RMSE": rmse,
            "R2": r2,
        })

        if r2 > best_r2:
            best_r2 = r2
            best_name = f"{model_name}: {feature_name}"
            best_pred = pred.copy()

summary = (
    pd.DataFrame(results)
    .sort_values("R2", ascending=False)
)

print("\n=== 2026 PERFORMANCE: BEST TO WORST ===")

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

print("\n=== BEST MODEL ===")
print(best_name)
print("R2:", round(best_r2, 4))

# --------------------------------------------------
# SHOW HOW THE BEST MODEL HANDLED THE 2026 RUN
# --------------------------------------------------

predictions = test[
    [
        "date",
        target,
        "cpue_yesterday",
        "cpue_prev_3d",
        "cpue_prev_7d",
    ]
].copy()

predictions["predicted"] = best_pred
predictions["error"] = (
    predictions[target] - predictions["predicted"]
)

print("\n=== BEST MODEL: 2026 DAILY PREDICTIONS ===")

print(
    predictions.round(3).to_string(index=False)
)
