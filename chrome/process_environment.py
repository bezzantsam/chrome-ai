from pathlib import Path
import pandas as pd


# ==================================================
# PATHS
# ==================================================

PROCESSED = Path("chrome/data/processed")


# ==================================================
# 1. ODFW BUOY 10 FISHING OUTCOMES
# ==================================================

odfw = pd.read_csv(
    PROCESSED / "odfw_buoy10_daily.csv"
)

odfw["date"] = pd.to_datetime(
    odfw["date"]
)

# Fishing-quality targets:
# total encounters = kept + released
# CPUE = encounters per angler trip

odfw["chinook_encounter_cpue"] = (
    odfw["chinook_kept"] +
    odfw["chinook_released"]
) / odfw["angler_trips"]

odfw["coho_encounter_cpue"] = (
    odfw["coho_kept"] +
    odfw["coho_released"]
) / odfw["angler_trips"]


print("=== ODFW FISHING OUTCOMES ===")

print("ROWS:", len(odfw))

print(
    "DATE RANGE:",
    odfw["date"].min(),
    "to",
    odfw["date"].max()
)

print("\nCHINOOK ENCOUNTER CPUE:")
print(
    odfw["chinook_encounter_cpue"].describe()
)

print("\nCOHO ENCOUNTER CPUE:")
print(
    odfw["coho_encounter_cpue"].describe()
)


# ==================================================
# 2. BONNEVILLE SALMON PASSAGE
# ==================================================

bonneville = pd.read_csv(
    PROCESSED / "bonneville_daily_2014_2026.csv"
)

bonneville["date"] = pd.to_datetime(
    bonneville["date"]
)

print("\n=== BONNEVILLE PASSAGE ===")

print("ROWS:", len(bonneville))

print(
    "DATE RANGE:",
    bonneville["date"].min(),
    "to",
    bonneville["date"].max()
)


# ==================================================
# 3. JOIN FISHING + RUN DATA
# ==================================================

model = odfw.merge(
    bonneville,
    on="date",
    how="left"
)

print("\n=== MODEL TABLE ===")

print("ROWS:", len(model))

print("\nBONNEVILLE COVERAGE:")

print(
    model[
        [
            "bonneville_chinook_adult",
            "bonneville_coho_adult"
        ]
    ].notna().sum()
)

print("\nFIRST 10 ROWS:")

print(
    model[
        [
            "date",
            "chinook_encounter_cpue",
            "coho_encounter_cpue",
            "bonneville_chinook_adult",
            "bonneville_coho_adult"
        ]
    ].head(10)
)