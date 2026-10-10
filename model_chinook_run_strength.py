import pandas as pd

from sklearn.linear_model import LinearRegression
from sklearn.metrics import mean_absolute_error, mean_squared_error, r2_score

MODEL_FILE = "chrome/data/processed/buoy10_model_table.csv"
PASSAGE_FILE = "chrome/data/processed/bonneville_daily_2014_2026.csv"

df = pd.read_csv(MODEL_FILE)
passage = pd.read_csv(PASSAGE_FILE)

df["date"] = pd.to_datetime(df["date"])
passage["date"] = pd.to_datetime(passage["date"])

# August Buoy 10 fishery
df = df[df["date"].dt.month == 8].copy()
df["august_day"] = df["date"].dt.day

# Bonneville adult Chinook lookup
chinook = passage.set_index("date")["bonneville_chinook_adult"]

# --------------------------------------------------
# RETROSPECTIVE RUN-STRENGTH FEATURE
# Fish observed at Bonneville 5-7 days after
# the Buoy 10 fishing date.
# --------------------------------------------------

for lag in [5, 6, 7]:
    df[f"passage_plus_{lag}d"] = (
        df["date"] + pd.Timedelta(days=lag)
    ).map(chinook)

df["run_strength_5_7d"] = (
    df["passage_plus_5d"]
    + df["passage_plus_6d"]
    + df["passage_plus_7d"]
)

target = "chinook_encounter_cpue"

environment = [
    "tide_high_ft",
    "tide_low_ft",
    "river_discharge_mean_cfs",
    "river_discharge_range_cfs",
    "river_turbidity_mean",
]

models = {
    "Season only":
        ["august_day"],

    "Season + run":
        ["august_day", "run_strength_5_7d"],

    "Season + environment":
        ["august_day"] + environment,

    "Season + run + environment":
        ["august_day", "run_strength_5_7d"] + environment,
}

train = df[df["year"] < 2026].copy()
test = df[df["year"] == 2026].copy()

print("\n=== DATA ===")
print("TRAIN ROWS:", len(train))
print("TEST ROWS:", len(test))

results = []

for name, features in models.items():

    train_clean = train.dropna(
        subset=features + [target]
    )

    test_clean = test.dropna(
        subset=features + [target]
    )

    model = LinearRegression()

    model.fit(
        train_clean[features],
        train_clean[target]
    )

    pred = model.predict(
        test_clean[features]
    )

    mae = mean_absolute_error(
        test_clean[target],
        pred
    )

    rmse = mean_squared_error(
        test_clean[target],
        pred
    ) ** 0.5

    r2 = r2_score(
        test_clean[target],
        pred
    )

    results.append({
        "model": name,
        "features": len(features),
        "MAE": mae,
        "RMSE": rmse,
        "R2": r2,
    })

comparison = pd.DataFrame(results)

print("\n=== 2026 AUGUST MODEL COMPARISON ===")

print(
    comparison.to_string(
        index=False,
        formatters={
            "MAE": "{:.4f}".format,
            "RMSE": "{:.4f}".format,
            "R2": "{:.4f}".format,
        }
    )
)

# --------------------------------------------------
# RUN-STRENGTH COEFFICIENT
# Standardize just for interpretable comparison
# --------------------------------------------------

from sklearn.preprocessing import StandardScaler

features = [
    "august_day",
    "run_strength_5_7d",
] + environment

train_clean = train.dropna(
    subset=features + [target]
)

scaler = StandardScaler()

X_scaled = scaler.fit_transform(
    train_clean[features]
)

standard_model = LinearRegression()

standard_model.fit(
    X_scaled,
    train_clean[target]
)

effects = pd.DataFrame({
    "feature": features,
    "standardized_coefficient":
        standard_model.coef_
}).sort_values(
    "standardized_coefficient",
    key=abs,
    ascending=False
)

print("\n=== STANDARDIZED EFFECTS: FULL MODEL ===")
print(effects.round(4).to_string(index=False))
