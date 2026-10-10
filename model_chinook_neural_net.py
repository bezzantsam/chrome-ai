import pandas as pd

from sklearn.neural_network import MLPRegressor
from sklearn.preprocessing import StandardScaler
from sklearn.pipeline import Pipeline
from sklearn.metrics import (
    mean_absolute_error,
    mean_squared_error,
    r2_score
)

DATA = "chrome/data/processed/buoy10_model_table.csv"

df = pd.read_csv(DATA)
df["date"] = pd.to_datetime(df["date"])
df["day_of_year"] = df["date"].dt.dayofyear

features = [
    "day_of_year",
    "tide_high_ft",
    "tide_low_ft",
    "river_discharge_mean_cfs",
    "river_discharge_min_cfs",
    "river_discharge_max_cfs",
    "river_turbidity_mean",
    "river_turbidity_max",
]

target = "chinook_encounter_cpue"

# Same exact split as linear model
train = df[df["year"] < 2026].copy()
test = df[df["year"] == 2026].copy()

X_train = train[features]
y_train = train[target]

X_test = test[features]
y_test = test[target]


# ==================================================
# NEURAL NETWORK
# 8 -> 16 -> 8 -> 1
# ==================================================

model = Pipeline([
    (
        "scaler",
        StandardScaler()
    ),
    (
        "network",
        MLPRegressor(
            hidden_layer_sizes=(16, 8),
            activation="relu",
            solver="adam",
            alpha=0.01,
            learning_rate_init=0.001,
            max_iter=5000,
            early_stopping=True,
            validation_fraction=0.20,
            n_iter_no_change=100,
            random_state=42
        )
    )
])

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

network = model.named_steps["network"]


print("=== NEURAL NETWORK ===")
print("ARCHITECTURE: 8 -> 16 -> 8 -> 1")
print("TRAIN ROWS:", len(train))
print("TEST ROWS:", len(test))
print("EPOCHS:", network.n_iter_)

print("\n=== TEST PERFORMANCE ===")
print("MAE:", round(mae, 4))
print("RMSE:", round(rmse, 4))
print("R2:", round(r2, 4))

print("\n=== BENCHMARK TO BEAT ===")
print("LINEAR MAE:  0.1969")
print("LINEAR RMSE: 0.2523")
print("LINEAR R2:   0.3499")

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
