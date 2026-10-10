import pandas as pd

from sklearn.linear_model import LinearRegression
from sklearn.ensemble import RandomForestRegressor
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score

FILE = "chrome/data/processed/buoy10_model_table.csv"

df = pd.read_csv(FILE)
df["date"] = pd.to_datetime(df["date"])

# August only: compare the actual Buoy 10 season directly
df = df[df["date"].dt.month == 8].copy()
df["august_day"] = df["date"].dt.day

target = "chinook_encounter_cpue"

environment_features = [
    "tide_high_ft",
    "tide_low_ft",
    "tide_range_ft",
    "river_discharge_mean_cfs",
    "river_discharge_range_cfs",
    "river_turbidity_mean",
]

train = df[df["year"] < 2026].copy()
test = df[df["year"] == 2026].copy()

# ==================================================
# STAGE 1: SEASONAL EXPECTATION
# ==================================================

season_model = LinearRegression()

season_model.fit(
    train[["august_day"]],
    train[target]
)

train["season_expected"] = season_model.predict(
    train[["august_day"]]
)

test["season_expected"] = season_model.predict(
    test[["august_day"]]
)

# Residual:
# positive = fishing better than expected for that date
# negative = fishing worse than expected
train["residual"] = (
    train[target] - train["season_expected"]
)

# ==================================================
# STAGE 2: ENVIRONMENT EXPLAINS RESIDUAL
# ==================================================

forest = RandomForestRegressor(
    n_estimators=500,
    max_depth=4,
    min_samples_leaf=5,
    random_state=42
)

forest.fit(
    train[environment_features],
    train["residual"]
)

predicted_residual = forest.predict(
    test[environment_features]
)

# Final prediction =
# seasonal expectation + environmental adjustment
test["final_prediction"] = (
    test["season_expected"] + predicted_residual
)

mae = mean_absolute_error(
    test[target],
    test["final_prediction"]
)

rmse = mean_squared_error(
    test[target],
    test["final_prediction"]
) ** 0.5

r2 = r2_score(
    test[target],
    test["final_prediction"]
)

print("\n=== TWO-STAGE CHINOOK MODEL ===")
print("Stage 1: August seasonal curve")
print("Stage 2: Random Forest predicts deviation from seasonal expectation")

print("\nTRAIN ROWS:", len(train))
print("TEST ROWS:", len(test))

print("\n=== 2026 TEST PERFORMANCE ===")
print("MAE:", round(mae, 4))
print("RMSE:", round(rmse, 4))
print("R2:", round(r2, 4))

print("\n=== PREVIOUS BENCHMARKS ===")
print("Season only R2:              0.2658")
print("Linear season + environment: 0.3499")
print("Neural network R2:           0.2400")

importance = pd.DataFrame({
    "feature": environment_features,
    "importance": forest.feature_importances_
}).sort_values(
    "importance",
    ascending=False
)

print("\n=== WHAT EXPLAINS BETTER/WORSE THAN EXPECTED FISHING? ===")
print(importance.to_string(index=False))

results = test[
    [
        "date",
        target,
        "season_expected",
    ]
].copy()

results["environment_adjustment"] = predicted_residual
results["final_prediction"] = test["final_prediction"]

print("\n=== FIRST 20 DAYS OF 2026 ===")
print(
    results.head(20).round(3).to_string(index=False)
)
