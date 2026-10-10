from pathlib import Path
import pandas as pd

RAW = Path("chrome/data/raw/noaa_46029")
PROCESSED = Path("chrome/data/processed")

files = sorted(RAW.glob("46029h*.txt.gz"))
frames = []

for file in files:
    df = pd.read_csv(
        file,
        sep=r"\s+",
        skiprows=[1],
        compression="gzip"
    )

    df = df.rename(columns={"#YY": "year"})
    frames.append(df)

weather = pd.concat(frames, ignore_index=True)

# ==================================================
# CLEAN NUMERIC VARIABLES
# ==================================================

columns = ["WDIR", "WSPD", "GST", "PRES", "WTMP"]

for col in columns:
    weather[col] = pd.to_numeric(
        weather[col],
        errors="coerce"
    )

# NDBC missing-value sentinels
weather.loc[weather["WDIR"] >= 999, "WDIR"] = pd.NA
weather.loc[weather["WSPD"] >= 99, "WSPD"] = pd.NA
weather.loc[weather["GST"] >= 99, "GST"] = pd.NA
weather.loc[weather["PRES"] >= 9999, "PRES"] = pd.NA
weather.loc[weather["WTMP"] >= 999, "WTMP"] = pd.NA

# ==================================================
# TIME
# ==================================================

weather["datetime_utc"] = pd.to_datetime(
    dict(
        year=weather["year"],
        month=weather["MM"],
        day=weather["DD"],
        hour=weather["hh"],
        minute=weather["mm"]
    ),
    errors="coerce",
    utc=True
)

weather["datetime_local"] = (
    weather["datetime_utc"]
    .dt.tz_convert("America/Los_Angeles")
)

weather["date"] = (
    weather["datetime_local"]
    .dt.tz_localize(None)
    .dt.normalize()
)

# ==================================================
# DAILY FEATURES
# ==================================================

daily = (
    weather
    .groupby("date")
    .agg(
        wind_speed_mean_ms=("WSPD", "mean"),
        wind_speed_max_ms=("WSPD", "max"),
        wind_gust_max_ms=("GST", "max"),
        wind_direction_mean_deg=("WDIR", "mean"),
        pressure_mean_hpa=("PRES", "mean"),
        weather_water_temp_mean_c=("WTMP", "mean"),
        weather_observations=("WSPD", "count")
    )
    .reset_index()
)

# ==================================================
# SAVE
# ==================================================

output = PROCESSED / "noaa_46029_daily_2014_2025.csv"

daily.to_csv(output, index=False)

# ==================================================
# CHECK
# ==================================================

print("FILES:", len(files))
print("RAW OBSERVATIONS:", len(weather))
print("DAILY ROWS:", len(daily))

print(
    "DATE RANGE:",
    daily["date"].min(),
    "to",
    daily["date"].max()
)

print("\nMISSING VALUES:")
print(daily.isna().sum())

print("\nWIND SPEED:")
print(daily["wind_speed_mean_ms"].describe())

print("\nMAXIMUM GUST:")
print(daily["wind_gust_max_ms"].describe())

print("\nPRESSURE:")
print(daily["pressure_mean_hpa"].describe())

print("\nWATER TEMPERATURE:")
print(daily["weather_water_temp_mean_c"].describe())

print("\nSAVED:")
print(output)
