from pathlib import Path
import pandas as pd


RAW = Path("chrome/data/raw/noaa_clatsop")
PROCESSED = Path("chrome/data/processed")


# ==================================================
# LOAD ALL CLATSOP YEARS
# ==================================================

files = sorted(RAW.glob("46243h*.txt.gz"))

frames = []

for file in files:

    df = pd.read_csv(
        file,
        sep=r"\s+",
        skiprows=[1],
        compression="gzip"
    )

    # First column is "#YY"
    df = df.rename(columns={"#YY": "year"})

    frames.append(df)


clatsop = pd.concat(
    frames,
    ignore_index=True
)


# ==================================================
# CLEAN VARIABLES
# ==================================================

variables = [
    "WVHT",
    "DPD",
    "APD",
    "MWD",
    "WTMP"
]

for column in variables:
    clatsop[column] = pd.to_numeric(
        clatsop[column],
        errors="coerce"
    )


# NDBC missing-value sentinels
clatsop.loc[clatsop["WVHT"] >= 99, "WVHT"] = pd.NA
clatsop.loc[clatsop["DPD"] >= 99, "DPD"] = pd.NA
clatsop.loc[clatsop["APD"] >= 99, "APD"] = pd.NA
clatsop.loc[clatsop["MWD"] >= 999, "MWD"] = pd.NA
clatsop.loc[clatsop["WTMP"] >= 999, "WTMP"] = pd.NA


# ==================================================
# TIMESTAMP
# ==================================================

clatsop["timestamp_utc"] = pd.to_datetime(
    dict(
        year=clatsop["year"],
        month=clatsop["MM"],
        day=clatsop["DD"],
        hour=clatsop["hh"],
        minute=clatsop["mm"]
    ),
    utc=True
)

# Convert UTC observations to Oregon/Washington local time
clatsop["timestamp_local"] = (
    clatsop["timestamp_utc"]
    .dt.tz_convert("America/Los_Angeles")
)

clatsop["date"] = (
    clatsop["timestamp_local"]
    .dt.tz_localize(None)
    .dt.normalize()
)


# ==================================================
# DAILY OCEAN FEATURES
# ==================================================

daily = (
    clatsop
    .groupby("date")
    .agg(
        ocean_wave_height_mean_m=("WVHT", "mean"),
        ocean_wave_height_max_m=("WVHT", "max"),
        ocean_dominant_period_mean_s=("DPD", "mean"),
        ocean_average_period_mean_s=("APD", "mean"),
        ocean_wave_direction_mean_deg=("MWD", "mean"),
        ocean_temp_mean_c=("WTMP", "mean"),
        ocean_observations=("WVHT", "count"),
    )
    .reset_index()
)


# ==================================================
# SAVE
# ==================================================

output = (
    PROCESSED /
    "clatsop_ocean_daily_2014_2025.csv"
)

daily.to_csv(
    output,
    index=False
)


# ==================================================
# CHECK
# ==================================================

print("RAW OBSERVATIONS:", len(clatsop))
print("DAILY ROWS:", len(daily))

print(
    "DATE RANGE:",
    daily["date"].min(),
    "to",
    daily["date"].max()
)

print("\nMISSING VALUES:")
print(daily.isna().sum())

print("\nWAVE HEIGHT:")
print(
    daily["ocean_wave_height_mean_m"].describe()
)

print("\nOCEAN TEMPERATURE:")
print(
    daily["ocean_temp_mean_c"].describe()
)

print("\nFIRST 5 DAYS:")
print(daily.head())

print("\nSAVED:")
print(output)