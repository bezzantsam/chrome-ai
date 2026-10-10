from pathlib import Path
import pandas as pd


RAW = Path(
    "chrome/data/raw/usgs_bonneville_temp/"
    "bonneville_temp_2014_2026.rdb"
)

PROCESSED = Path("chrome/data/processed")


# ==================================================
# LOAD USGS RDB
# ==================================================

temp = pd.read_csv(
    RAW,
    sep="\t",
    comment="#",
    skiprows=[1],
    dtype=str
)

temp = temp.rename(
    columns={
        "117919_00010": "bonneville_water_temp_c"
    }
)

temp["datetime"] = pd.to_datetime(
    temp["datetime"],
    format="%Y-%m-%d %H:%M",
    errors="coerce"
)

# Converts Ssn and anything else nonnumeric to NaN
temp["bonneville_water_temp_c"] = pd.to_numeric(
    temp["bonneville_water_temp_c"],
    errors="coerce"
)

temp["date"] = temp["datetime"].dt.normalize()


# ==================================================
# DAILY TEMPERATURE FEATURES
# ==================================================

daily = (
    temp
    .groupby("date")
    .agg(
        bonneville_temp_mean_c=(
            "bonneville_water_temp_c",
            "mean"
        ),
        bonneville_temp_min_c=(
            "bonneville_water_temp_c",
            "min"
        ),
        bonneville_temp_max_c=(
            "bonneville_water_temp_c",
            "max"
        ),
        bonneville_temp_observations=(
            "bonneville_water_temp_c",
            "count"
        ),
    )
    .reset_index()
)

# Change from previous available calendar day
daily["bonneville_temp_change_1d_c"] = (
    daily["bonneville_temp_mean_c"].diff()
)


# ==================================================
# SAVE
# ==================================================

output = (
    PROCESSED /
    "bonneville_temp_daily_2014_2026.csv"
)

daily.to_csv(
    output,
    index=False
)


# ==================================================
# CHECK
# ==================================================

print("RAW ROWS:", len(temp))
print("DAILY ROWS:", len(daily))

print(
    "DATE RANGE:",
    daily["date"].min(),
    "to",
    daily["date"].max()
)

print("\nTEMPERATURE COVERAGE:")
print(
    daily["bonneville_temp_mean_c"]
    .notna()
    .sum()
)

print("\nTEMPERATURE:")
print(
    daily["bonneville_temp_mean_c"]
    .describe()
)

print("\nLAST 10 DAYS:")
print(
    daily[
        [
            "date",
            "bonneville_temp_mean_c",
            "bonneville_temp_observations"
        ]
    ].tail(10)
)

print("\nSAVED:")
print(output)