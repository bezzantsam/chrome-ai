from pathlib import Path
import pandas as pd

PROCESSED = Path("chrome/data/processed")

# ODFW fishing outcomes
odfw = pd.read_csv(PROCESSED / "odfw_buoy10_daily.csv")
odfw["date"] = pd.to_datetime(odfw["date"])

odfw["chinook_encounter_cpue"] = (
    odfw["chinook_kept"] + odfw["chinook_released"]
) / odfw["angler_trips"]

odfw["coho_encounter_cpue"] = (
    odfw["coho_kept"] + odfw["coho_released"]
) / odfw["angler_trips"]

print("=== ODFW FISHING OUTCOMES ===")
print("ROWS:", len(odfw))
print("DATE RANGE:", odfw["date"].min(), "to", odfw["date"].max())

print("\nCHINOOK ENCOUNTER CPUE:")
print(odfw["chinook_encounter_cpue"].describe())

print("\nCOHO ENCOUNTER CPUE:")
print(odfw["coho_encounter_cpue"].describe())

# Bonneville passage
bonneville = pd.read_csv(
    PROCESSED / "bonneville_daily_2014_2026.csv"
)
bonneville["date"] = pd.to_datetime(bonneville["date"])

print("\n=== BONNEVILLE PASSAGE ===")
print("ROWS:", len(bonneville))
print(
    "DATE RANGE:",
    bonneville["date"].min(),
    "to",
    bonneville["date"].max()
)

# Join fishing outcomes to passage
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

# ==================================================
# ASTORIA TIDES
# ==================================================

tides = pd.read_csv(
    PROCESSED / "astoria_tides_daily_2014_2026.csv"
)

tides["date"] = pd.to_datetime(tides["date"])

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
print(model["tide_range_ft"].describe())

# ==================================================
# CLATSOP SPIT OCEAN CONDITIONS
# ==================================================

ocean = pd.read_csv(
    PROCESSED / "clatsop_ocean_daily_2014_2025.csv"
)

ocean["date"] = pd.to_datetime(ocean["date"])

model = model.merge(
    ocean,
    on="date",
    how="left"
)

print("\n=== CLATSOP OCEAN CONDITIONS ===")
print("MODEL ROWS:", len(model))

ocean_columns = [
    "ocean_wave_height_mean_m",
    "ocean_wave_height_max_m",
    "ocean_dominant_period_mean_s",
    "ocean_average_period_mean_s",
    "ocean_wave_direction_mean_deg",
    "ocean_temp_mean_c"
]

print("\nOCEAN COVERAGE:")
print(model[ocean_columns].notna().sum())

print("\nCOVERAGE BY YEAR:")
print(
    model.groupby(model["date"].dt.year)[
        "ocean_wave_height_mean_m"
    ].count()
)

# ==================================================
# LOWER COLUMBIA RIVER
# ==================================================

river = pd.read_csv(
    PROCESSED / "columbia_river_daily_2014_2026.csv"
)

river["date"] = pd.to_datetime(river["date"])

model = model.merge(
    river,
    on="date",
    how="left"
)

print("\n=== LOWER COLUMBIA RIVER ===")
print("MODEL ROWS:", len(model))

river_columns = [
    "river_discharge_mean_cfs",
    "river_discharge_min_cfs",
    "river_discharge_max_cfs",
    "river_discharge_range_cfs",
    "river_turbidity_mean",
    "river_turbidity_max"
]

print("\nRIVER COVERAGE:")
print(model[river_columns].notna().sum())

print("\nCOVERAGE BY YEAR:")
print(
    model.groupby(model["date"].dt.year)[
        [
            "river_discharge_mean_cfs",
            "river_turbidity_mean"
        ]
    ].count()
)

# ==================================================
# BONNEVILLE WATER TEMPERATURE
# ==================================================

water_temp = pd.read_csv(
    PROCESSED / "bonneville_temp_daily_2014_2026.csv"
)

water_temp["date"] = pd.to_datetime(water_temp["date"])

model = model.merge(
    water_temp,
    on="date",
    how="left"
)

print("\n=== BONNEVILLE WATER TEMPERATURE ===")
print("MODEL ROWS:", len(model))

temp_columns = [
    "bonneville_temp_mean_c",
    "bonneville_temp_min_c",
    "bonneville_temp_max_c",
    "bonneville_temp_change_1d_c"
]

print("\nTEMPERATURE COVERAGE:")
print(model[temp_columns].notna().sum())

print("\nCOVERAGE BY YEAR:")
print(
    model.groupby(model["date"].dt.year)[
        "bonneville_temp_mean_c"
    ].count()
)

# ==================================================
# NOAA 46029 WIND / WEATHER
# ==================================================

weather = pd.read_csv(
    PROCESSED / "noaa_46029_daily_2014_2025.csv"
)

weather["date"] = pd.to_datetime(weather["date"])

model = model.merge(
    weather,
    on="date",
    how="left"
)

print("\n=== NOAA 46029 WIND / WEATHER ===")
print("MODEL ROWS:", len(model))

weather_columns = [
    "wind_speed_mean_ms",
    "wind_speed_max_ms",
    "wind_gust_max_ms",
    "wind_direction_mean_deg",
    "pressure_mean_hpa",
    "weather_water_temp_mean_c"
]

print("\nWEATHER COVERAGE:")
print(model[weather_columns].notna().sum())

print("\nCOVERAGE BY YEAR:")
print(
    model.groupby(model["date"].dt.year)[
        [
            "wind_speed_mean_ms",
            "pressure_mean_hpa",
            "weather_water_temp_mean_c"
        ]
    ].count()
)

# ==================================================
# SAVE ASSEMBLED MODEL TABLE
# ==================================================

output = PROCESSED / "buoy10_model_table.csv"

model.to_csv(
    output,
    index=False
)

print("\n=== FINAL MODEL TABLE ===")
print("ROWS:", len(model))
print("COLUMNS:", len(model.columns))
print("SAVED:", output)
