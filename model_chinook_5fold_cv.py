import pandas as pd
import numpy as np

from sklearn.model_selection import KFold, cross_validate
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler
from sklearn.linear_model import LinearRegression
from sklearn.ensemble import RandomForestRegressor

FILE = "chrome/data/processed/buoy10_model_table.csv"

df = pd.read_csv(FILE)
df["date"] = pd.to_datetime(df["date"])

# Comparable August fishery
df = df[df["date"].dt.month == 8].copy()
df["august_day"] = df["date"].dt.day

target = "chinook_encounter_cpue"

environment = [
    "tide_high_ft",
    "tide_low_ft",
    "river_discharge_mean_cfs",
    "river_discharge_range_cfs",
    "river_turbidity_mean",
]

feature_sets = {
    "Season only": [
        "august_day"
    ],

    "Environment only": environment,

    "Season + environment": [
        "august_day"
    ] + environment,
}

# Same rows for every comparison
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

print("\n=== MIXED-YEAR 5-FOLD CROSS-VALIDATION ===")
print("ROWS:", len(data))

print("\nROWS BY YEAR:")
print(data["year"].value_counts().sort_index().to_string())

# Randomly mix days from all years, then create 5 folds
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

        fold_mae = -scores["test_mae"]
        fold_rmse = -scores["test_rmse"]
        fold_r2 = scores["test_r2"]

        results.append({
            "model": model_name,
            "features": feature_name,
            "MAE_mean": fold_mae.mean(),
            "MAE_std": fold_mae.std(),
            "RMSE_mean": fold_rmse.mean(),
            "RMSE_std": fold_rmse.std(),
            "R2_mean": fold_r2.mean(),
            "R2_std": fold_r2.std(),
        })

        print(
            f"\n=== {model_name}: {feature_name} ==="
        )

        for i in range(5):
            print(
                f"Fold {i+1}: "
                f"MAE={fold_mae[i]:.4f}  "
                f"RMSE={fold_rmse[i]:.4f}  "
                f"R2={fold_r2[i]:.4f}"
            )

summary = pd.DataFrame(results)

print("\n=== 5-FOLD SUMMARY ===")

print(
    summary.to_string(
        index=False,
        formatters={
            "MAE_mean": "{:.4f}".format,
            "MAE_std": "{:.4f}".format,
            "RMSE_mean": "{:.4f}".format,
            "RMSE_std": "{:.4f}".format,
            "R2_mean": "{:.4f}".format,
            "R2_std": "{:.4f}".format,
        }
    )
)
