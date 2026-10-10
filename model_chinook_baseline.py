import pandas as pd
from sklearn.linear_model import LinearRegression
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score

DATA = "chrome/data/processed/buoy10_model_table.csv"

df = pd.read_csv(DATA)
df["date"] = pd.to_datetime(df["date"])

# Day of year captures seasonal run timing
df["day_of_year"] = df["date"].dt.dayofyear

features = [
    "day_of_year",
    "tide_high_ft",
    "tide_low_ft",
    "tide_range_ft",
    "river_discharge_mean_cfs",
    "river_discharge_min_cfs",
    "river_discharge_max_cfs",
    "river_discharge_range_cfs",
    "river_turbidity_mean",
    "river_turbidity_max",
]

target = "chinook_encounter_cpue"

# Train on previous seasons
train = df[df["year"] < 2026].copy()

# Completely unseen season
test = df[df["year"] == 2026].copy()

X_train = train[features]
y_train = train[target]

X_test = test[features]
y_test = test[target]


# ==================================================
# DUMB BASELINE
# Predict every 2026 day as the training-set mean
# ==================================================

baseline_prediction = y_train.mean()

baseline_predictions = [
    baseline_prediction
] * len(y_test)

baseline_mae = mean_absolute_error(
    y_test,
    baseline_predictions
)

baseline_rmse = mean_squared_error(
    y_test,
    baseline_predictions
) ** 0.5


# ==================================================
# LINEAR REGRESSION
# ==================================================

model = LinearRegression()

model.fit(
    X_train,
    y_train
)

predictions = model.predict(X_test)

mae = mean_absolute_error(
    y_test,
    predictions
)

rmse = mean_squared_error(
    y_test,
    predictions
) ** 0.5

r2 = r2_score(
    y_test,
    predictions
)


# ==================================================
# RESULTS
# ==================================================

print("=== DATA SPLIT ===")
print("TRAIN ROWS:", len(train))
print("TEST ROWS:", len(test))
print(
    "TRAIN YEARS:",
    sorted(train["year"].unique())
)
print(
    "TEST YEARS:",
    sorted(test["year"].unique())
)

print("\n=== DUMB BASELINE ===")
print(
    "PREDICTED CPUE EVERY DAY:",
    round(baseline_prediction, 4)
)
print(
    "MAE:",
    round(baseline_mae, 4)
)
print(
    "RMSE:",
    round(baseline_rmse, 4)
)

print("\n=== LINEAR REGRESSION ===")
print(
    "MAE:",
    round(mae, 4)
)
print(
    "RMSE:",
    round(rmse, 4)
)
print(
    "R2:",
    round(r2, 4)
)

results = test[
    [
        "date",
        target
    ]
].copy()

results["predicted_chinook_cpue"] = predictions

print("\n=== FIRST 15 PREDICTIONS ===")
print(
    results.head(15).to_string(
        index=False
    )
)

# ==================================================
# STANDARDIZED COEFFICIENTS
# ==================================================

from sklearn.preprocessing import StandardScaler

scaler = StandardScaler()

X_train_scaled = scaler.fit_transform(X_train)
X_test_scaled = scaler.transform(X_test)

standardized_model = LinearRegression()

standardized_model.fit(
    X_train_scaled,
    y_train
)

coefficients = pd.DataFrame({
    "feature": features,
    "coefficient": standardized_model.coef_
})

coefficients["absolute_effect"] = (
    coefficients["coefficient"].abs()
)

coefficients = coefficients.sort_values(
    "absolute_effect",
    ascending=False
)

print("\n=== STANDARDIZED FEATURE EFFECTS ===")
print(
    coefficients[
        ["feature", "coefficient"]
    ].to_string(index=False)
)

# ==================================================
# SEASONALITY VS ENVIRONMENT EXPERIMENT
# ==================================================

season_features = [
    "day_of_year"
]

environment_features = [
    "tide_high_ft",
    "tide_low_ft",
    "river_discharge_mean_cfs",
    "river_discharge_min_cfs",
    "river_discharge_max_cfs",
    "river_turbidity_mean",
    "river_turbidity_max",
]

combined_features = (
    season_features
    + environment_features
)


def evaluate_model(name, feature_list):

    X_train_exp = train[feature_list]
    X_test_exp = test[feature_list]

    experiment_model = LinearRegression()

    experiment_model.fit(
        X_train_exp,
        y_train
    )

    experiment_predictions = (
        experiment_model.predict(X_test_exp)
    )

    experiment_mae = mean_absolute_error(
        y_test,
        experiment_predictions
    )

    experiment_rmse = mean_squared_error(
        y_test,
        experiment_predictions
    ) ** 0.5

    experiment_r2 = r2_score(
        y_test,
        experiment_predictions
    )

    return {
        "model": name,
        "features": len(feature_list),
        "MAE": experiment_mae,
        "RMSE": experiment_rmse,
        "R2": experiment_r2
    }


comparison = pd.DataFrame([
    evaluate_model(
        "Season only",
        season_features
    ),
    evaluate_model(
        "Environment only",
        environment_features
    ),
    evaluate_model(
        "Season + environment",
        combined_features
    )
])

print(
    "\n=== SEASON VS ENVIRONMENT ==="
)

print(
    comparison.to_string(
        index=False,
        formatters={
            "MAE": "{:.4f}".format,
            "RMSE": "{:.4f}".format,
            "R2": "{:.4f}".format
        }
    )
)
