from pathlib import Path
import pandas as pd


RAW = Path("chrome/data/raw/noaa_tides_astoria")
PROCESSED = Path("chrome/data/processed")


# ==================================================
# LOAD ALL TIDE YEARS
# ==================================================

files = sorted(RAW.glob("astoria_tides_*.csv"))

frames = []

for file in files:
    df = pd.read_csv(file)

    # NOAA CSV headers contain leading spaces
    df.columns = df.columns.str.strip()

    frames.append(df)

tides = pd.concat(
    frames,
    ignore_index=True
)

tides["datetime"] = pd.to_datetime(
    tides["Date Time"]
)

tides["Prediction"] = pd.to_numeric(
    tides["Prediction"],
    errors="coerce"
)

tides["date"] = tides["datetime"].dt.normalize()


# ==================================================
# DAILY HIGH / LOW FEATURES
# ==================================================

highs = (
    tides[tides["Type"] == "H"]
    .groupby("date")
    .agg(
        tide_high_ft=("Prediction", "max"),
        tide_high_count=("Prediction", "count"),
    )
)

lows = (
    tides[tides["Type"] == "L"]
    .groupby("date")
    .agg(
        tide_low_ft=("Prediction", "min"),
        tide_low_count=("Prediction", "count"),
    )
)

daily = highs.join(
    lows,
    how="outer"
)

# Total vertical tidal range for the day
daily["tide_range_ft"] = (
    daily["tide_high_ft"] -
    daily["tide_low_ft"]
)

daily = daily.reset_index()


# ==================================================
# SAVE
# ==================================================

output = (
    PROCESSED /
    "astoria_tides_daily_2014_2026.csv"
)

daily.to_csv(
    output,
    index=False
)


# ==================================================
# CHECK
# ==================================================

print("RAW TIDE EVENTS:", len(tides))
print("DAILY ROWS:", len(daily))

print(
    "DATE RANGE:",
    daily["date"].min(),
    "to",
    daily["date"].max()
)

print("\nMISSING VALUES:")
print(daily.isna().sum())

print("\nTIDE RANGE:")
print(daily["tide_range_ft"].describe())

print("\nFIRST 10 DAYS:")
print(daily.head(10))

print("\nSAVED:")
print(output)
# ==================================================
# 4. ASTORIA TIDES
# ==================================================

tides = pd.read_csv(
    PROCESSED / "astoria_tides_daily_2014_2026.csv"
)

tides["date"] = pd.to_datetime(
    tides["date"]
)

model = model.merge(
    tides,
    on="date",
    how="left"
)

print("\n=== ASTORIA TIDES ===")

print("MODEL ROWS:", len(model))

print("\nTIDE COVERAGE:")
print(
    model[
        [
            "tide_high_ft",
            "tide_low_ft",
            "tide_range_ft"
        ]
    ].notna().sum()
)

print("\nFISHING-DAY TIDE RANGE:")
print(
    model["tide_range_ft"].describe()
)