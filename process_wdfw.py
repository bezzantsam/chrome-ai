import pandas as pd

# Import the scraped WDFW dataframe from the existing script.
# chrome_buoy10.py creates `combined`.
from chrome_buoy10 import combined

df = combined.copy()

df["date"] = pd.to_datetime(df["date"], errors="coerce")

# Known source anomaly:
# WDFW 2025-08-27 reports 124 boats, 5 anglers, and 141 Coho kept.
# This produces an implausible 28.2 retained Coho per sampled angler and
# appears internally inconsistent. Preserve the source row in the scraper,
# but exclude this date from species CPUE modeling rather than guessing a fix.
known_bad = df["date"].eq(pd.Timestamp("2025-08-27"))
df.loc[known_bad, ["chinook_kept", "coho_kept", "anglers"]] = pd.NA

# Preserve whether a usable species-specific observation exists.
df["chinook_valid"] = (
    df["anglers"].notna()
    & df["chinook_kept"].notna()
    & (df["anglers"] > 0)
)

df["coho_valid"] = (
    df["anglers"].notna()
    & df["coho_kept"].notna()
    & (df["anglers"] > 0)
)

# Species-specific denominator.
# This matters because a species may be closed/missing while another
# species still has valid observations on the same date.
df["chinook_anglers"] = df["anglers"].where(df["chinook_valid"])
df["coho_anglers"] = df["anglers"].where(df["coho_valid"])

df["chinook_catch"] = df["chinook_kept"].where(df["chinook_valid"])
df["coho_catch"] = df["coho_kept"].where(df["coho_valid"])

# Aggregate sampling strata BEFORE calculating CPUE.
daily = (
    df.groupby("date", as_index=False)
      .agg(
          chinook_kept=("chinook_catch", "sum"),
          chinook_anglers=("chinook_anglers", "sum"),
          coho_kept=("coho_catch", "sum"),
          coho_anglers=("coho_anglers", "sum"),
          source_rows=("date", "size"),
          chinook_valid_rows=("chinook_valid", "sum"),
          coho_valid_rows=("coho_valid", "sum"),
      )
)

# groupby sum returns 0 when every value was missing.
# Convert those dates back to missing rather than inventing zero catch.
daily.loc[daily["chinook_valid_rows"] == 0,
          ["chinook_kept", "chinook_anglers"]] = pd.NA

daily.loc[daily["coho_valid_rows"] == 0,
          ["coho_kept", "coho_anglers"]] = pd.NA

daily["chinook_cpue"] = (
    daily["chinook_kept"] / daily["chinook_anglers"]
)

daily["coho_cpue"] = (
    daily["coho_kept"] / daily["coho_anglers"]
)

daily["year"] = daily["date"].dt.year

daily = daily.sort_values("date").reset_index(drop=True)

out = "data/processed/wdfw_buoy10_daily_2014_2026.csv"
daily.to_csv(out, index=False)

print("\nSAVED:", out)
print("DAILY ROWS:", len(daily))
print("DATE RANGE:", daily["date"].min(), "to", daily["date"].max())

print("\nROWS BY YEAR:")
print(daily.groupby("year").size())

print("\nCHINOOK CPUE:")
print(daily["chinook_cpue"].describe())

print("\nCOHO CPUE:")
print(daily["coho_cpue"].describe())

print("\nMULTI-STRATA DATES:")
print(daily["source_rows"].value_counts().sort_index())

print("\nHIGHEST CHINOOK DAYS:")
print(
    daily[
        ["date", "chinook_anglers", "chinook_kept",
         "chinook_cpue", "source_rows"]
    ]
    .sort_values("chinook_cpue", ascending=False)
    .head(10)
    .to_string(index=False)
)

print("\nHIGHEST COHO DAYS:")
print(
    daily[
        ["date", "coho_anglers", "coho_kept",
         "coho_cpue", "source_rows"]
    ]
    .sort_values("coho_cpue", ascending=False)
    .head(15)
    .to_string(index=False)
)
