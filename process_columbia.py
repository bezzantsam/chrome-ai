from pathlib import Path
import pandas as pd


RAW = Path(
    "chrome/data/raw/usgs_columbia/"
    "columbia_2014_2026.rdb"
)

PROCESSED = Path("chrome/data/processed")


# ==================================================
# LOAD USGS RDB
# ==================================================

river = pd.read_csv(
    RAW,
    sep="\t",
    comment="#",
    skiprows=[1],
    dtype=str
)

river = river.rename(
    columns={
        "117365_00060": "discharge_cfs",
        "117367_63680": "turbidity"
    }
)

river["datetime"] = pd.to_datetime(
    river["datetime"],
    errors="coerce"
)

river["discharge_cfs"] = pd.to_numeric(
    river["discharge_cfs"],
    errors="coerce"
)

river["turbidity"] = pd.to_numeric(
    river["turbidity"],
    errors="coerce"
)

river["date"] = river["datetime"].dt.normalize()


# ==================================================
# DAILY RIVER FEATURES
# ==================================================

daily = (
    river
    .groupby("date")
    .agg(
        river_discharge_mean_cfs=("discharge_cfs", "mean"),
        river_discharge_min_cfs=("discharge_cfs", "min"),
        river_discharge_max_cfs=("discharge_cfs", "max"),
        river_turbidity_mean=("turbidity", "mean"),
        river_turbidity_max=("turbidity", "max"),
        river_observations=("discharge_cfs", "count"),
    )
    .reset_index()
)

daily["river_discharge_range_cfs"] = (
    daily["river_discharge_max_cfs"]
    - daily["river_discharge_min_cfs"]
)


# ==================================================
# SAVE
# ==================================================

output = (
    PROCESSED /
    "columbia_river_daily_2014_2026.csv"
)

daily.to_csv(
    output,
    index=False
)


# ==================================================
# CHECK
# ==================================================

print("RAW ROWS:", len(river))
print("DAILY ROWS:", len(daily))

print(
    "DATE RANGE:",
    daily["date"].min(),
    "to",
    daily["date"].max()
)

print("\nDISCHARGE COVERAGE:")
print(
    daily["river_discharge_mean_cfs"]
    .notna()
    .sum()
)

print("\nTURBIDITY COVERAGE:")
print(
    daily["river_turbidity_mean"]
    .notna()
    .sum()
)

print("\nDISCHARGE MEAN:")
print(
    daily["river_discharge_mean_cfs"]
    .describe()
)

print("\nDISCHARGE MIN:")
print(
    daily["river_discharge_min_cfs"]
    .describe()
)

print("\nDISCHARGE MAX:")
print(
    daily["river_discharge_max_cfs"]
    .describe()
)

print("\nDISCHARGE RANGE:")
print(
    daily["river_discharge_range_cfs"]
    .describe()
)

print("\nTURBIDITY:")
print(
    daily["river_turbidity_mean"]
    .describe()
)

print("\nSAVED:")
print(output)