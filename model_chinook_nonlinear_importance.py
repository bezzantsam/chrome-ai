import pandas as pd

from sklearn.ensemble import RandomForestRegressor
from sklearn.inspection import permutation_importance
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score

MODEL_FILE = "chrome/data/processed/buoy10_model_table.csv"
PASSAGE_FILE = "chrome/data/processed/bonneville_daily_2014_2026.csv"

df = pd.read_csv(MODEL_FILE)
passage = pd.read_csv(PASSAGE_FILE)

df["date"] = pd.to_datetime(df["date"])
passage["date"] = pd.to_datetime(passage["date"])

# Keep comparable August Buoy 10 fishery
df = df[df["date"].dt.month == 8].copy()
df["august_day"] = df["date"].dt.day

passage["year"] = passage["date"].dt.year

# Build normalized annual migration pulse
passage["chinook_curve"] = (
    passage["bonneville_chinook_adult"].clip(lower=0)
)

passage["annual_total"] = (
    passage.groupby("year")["chinook_curve"]
    .transform("sum")
)

passage["daily_run_fraction"] = (
    passage["chinook_curve"]
    / passage["annual_total"]
)

pulse_lookup = (
    passage.set_index("date")["daily_run_fraction"]
)

# Empirically strongest retrospective lag
future_date = df["date"] + pd.Timedelta(days=6)

df["migration_pulse_plus_6d"] = (
    future_date.map(pulse_lookup)
)

target = "chinook_encounter_cpue"

features = [
    "august_day",
    "migration_pulse_plus_6d",
    "tide_high_ft",
    "tide_low_ft",
    "tide_range_ft",
    "river_discharge_mean_cfs",
    "river_discharge_range_cfs",
    "river_turbidity_mean",
]

train = df[df["year"] < 2026].dropna(
    subset=features + [target]
).copy()

test = df[df["year"] == 2026].dropna(
    subset=features + [target]
).copy()

X_train = train[features]
y_train = train[target]

X_test = test[features]
y_test = test[target]

# Small forest because dataset is small
model = RandomForestRegressor(
    n_estimators=1000,
    max_depth=4,
    min_samples_leaf=4,
    max_features=0.75,
    random_state=42
)

model.fit(X_train, y_train)

pred = model.predict(X_test)

mae = mean_absolute_error(y_test, pred)
rmse = mean_squared_error(y_test, pred) ** 0.5
r2 = r2_score(y_test, pred)

print("\n=== NONLINEAR RETROSPECTIVE MODEL ===")
print("TRAIN ROWS:", len(train))
print("TEST ROWS:", len(test))

print("\n=== 2026 PERFORMANCE ===")
print("MAE:", round(mae, 4))
print("RMSE:", round(rmse, 4))
print("R2:", round(r2, 4))

print("\n=== REFERENCE ===")
print("August season-only R2: -0.7141")
print("August linear season + environment R2: -0.3979")

# --------------------------------------------------
# PERMUTATION IMPORTANCE ON UNSEEN 2026 DATA
#
# Shuffle one feature at a time.
# If prediction gets worse, that feature was useful.
# --------------------------------------------------

perm = permutation_importance(
    model,
    X_test,
    y_test,
    scoring="neg_mean_squared_error",
    n_repeats=100,
    random_state=42
)

importance = pd.DataFrame({
    "feature": features,
    "importance_mean": perm.importances_mean,
    "importance_std": perm.importances_std,
}).sort_values(
    "importance_mean",
    ascending=False
)

print("\n=== 2026 PERMUTATION IMPORTANCE ===")
print(importance.round(5).to_string(index=False))

# Predictions
results = test[
    ["date", target]
].copy()

results["predicted"] = pred
results["error"] = (
    results[target] - results["predicted"]
)

print("\n=== 2026 PREDICTIONS ===")
print(results.round(3).to_string(index=False))
