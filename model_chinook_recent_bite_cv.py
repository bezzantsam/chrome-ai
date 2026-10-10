import pandas as pd

from sklearn.model_selection import KFold, cross_validate
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.linear_model import LinearRegression
from sklearn.ensemble import RandomForestRegressor

FILE = "chrome/data/processed/buoy10_model_table.csv"

df = pd.read_csv(FILE)
df["date"] = pd.to_datetime(df["date"])
df = df.sort_values(["year", "date"]).copy()

target = "chinook_encounter_cpue"

# --------------------------------------------------
# LEAKAGE-SAFE RECENT BITE FEATURES
#
# shift(1) means today's CPUE is never used
# to predict today's CPUE.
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

# Keep comparable August fishery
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
    "Season + environment":
        ["august_day"] + environment,

    "Recent bite only":
        recent_bite,

    "Season + recent bite":
        ["august_day"] + recent_bite,

    "Season + environment + recent bite":
        ["august_day"] + environment + recent_bite,
}

# Make every model use exactly the same observations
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

print("\n=== RECENT-BITE MIXED-YEAR 5-FOLD CV ===")
print("ROWS:", len(data))

print("\nROWS BY YEAR:")
print(
    data["year"]
    .value_counts()
    .sort_index()
    .to_string()
)

cv = KFold(
    n_splits=5,
    shuffle=True,
    random_state=42
)

models = {
    "Linear": Pipeline([
        ("scale", StandardScaler()),
        ("model", LinearRegression())
    ]),

    "Random Forest": RandomForestRegressor(
        n_estimators=1000,
        max_depth=4,
        min_samples_leaf=4,
        max_features=0.75,
        random_state=42
    )
}

scoring = {
    "mae": "neg_mean_absolute_error",
    "rmse": "neg_root_mean_squared_error",
    "r2": "r2",
}

results = []

for feature_name, features in feature_sets.items():

    X = data[features]
    y = data[target]

    for model_name, model in models.items():

        scores = cross_validate(
            model,
            X,
            y,
            cv=cv,
            scoring=scoring
        )

        mae = -scores["test_mae"]
        rmse = -scores["test_rmse"]
        r2 = scores["test_r2"]

        print(
            f"\n=== {model_name}: {feature_name} ==="
        )

        for i in range(5):
            print(
                f"Fold {i+1}: "
                f"MAE={mae[i]:.4f}  "
                f"RMSE={rmse[i]:.4f}  "
                f"R2={r2[i]:.4f}"
            )

        results.append({
            "model": model_name,
            "features": feature_name,
            "MAE_mean": mae.mean(),
            "RMSE_mean": rmse.mean(),
            "R2_mean": r2.mean(),
            "R2_std": r2.std(),
        })

summary = (
    pd.DataFrame(results)
    .sort_values("R2_mean", ascending=False)
)

print("\n=== SUMMARY: BEST TO WORST ===")

print(
    summary.to_string(
        index=False,
        formatters={
            "MAE_mean": "{:.4f}".format,
            "RMSE_mean": "{:.4f}".format,
            "R2_mean": "{:.4f}".format,
            "R2_std": "{:.4f}".format,
        }
    )
)
