import pandas as pd
import requests
import certifi
from io import BytesIO

url = "https://www.ndbc.noaa.gov/data/historical/stdmet/46243h2014.txt.gz"

response = requests.get(
    url,
    verify=certifi.where()
)

print("HTTP STATUS:", response.status_code)
print("BYTES:", len(response.content))

response.raise_for_status()

df = pd.read_csv(
    BytesIO(response.content),
    sep=r"\s+",
    compression="gzip"
)

print("\nSHAPE:", df.shape)

print("\nCOLUMNS:")
print(df.columns.tolist())

print("\nFIRST 10 ROWS:")
print(df.head(10).to_string(index=False)) 
print("\nCHECKING ALL YEARS:")

for year in range(2014, 2027):

    url = f"https://www.ndbc.noaa.gov/data/historical/stdmet/46243h{year}.txt.gz"

    response = requests.get(
        url,
        verify=certifi.where()
    )

    print(
        year,
        "status:", response.status_code,
        "bytes:", len(response.content)
    )
    import os

os.makedirs("chrome/data/raw/noaa_clatsop", exist_ok=True)

print("\nDOWNLOADING HISTORICAL CLATSOP DATA:")

for year in range(2014, 2026):

    url = f"https://www.ndbc.noaa.gov/data/historical/stdmet/46243h{year}.txt.gz"

    response = requests.get(
        url,
        verify=certifi.where()
    )

    response.raise_for_status()

    filepath = f"chrome/data/raw/noaa_clatsop/46243h{year}.txt.gz"

    with open(filepath, "wb") as file:
        file.write(response.content)

    print(year, "saved:", filepath)

print("\nBUILDING COMBINED CLATSOP DATA:")

all_years = []

for year in range(2014, 2026):

    filepath = f"chrome/data/raw/noaa_clatsop/46243h{year}.txt.gz"

    year_df = pd.read_csv(
        filepath,
        sep=r"\s+",
        compression="gzip",
        skiprows=[1]
    )

    all_years.append(year_df)

clatsop = pd.concat(all_years, ignore_index=True)

print("TOTAL OBSERVATIONS:", len(clatsop))
print("COLUMNS:", clatsop.columns.tolist())

print("\nROWS BY YEAR:")
print(clatsop.groupby("#YY").size())

# Convert NOAA measurement columns to numeric
measurement_columns = [
    "WDIR", "WSPD", "GST", "WVHT", "DPD", "APD",
    "MWD", "PRES", "ATMP", "WTMP", "DEWP", "VIS", "TIDE"
]

for column in measurement_columns:
    clatsop[column] = pd.to_numeric(clatsop[column], errors="coerce")

# Replace NOAA missing-value codes
missing_codes = {
    "WDIR": 999,
    "WSPD": 99.0,
    "GST": 99.0,
    "WVHT": 99.0,
    "DPD": 99.0,
    "APD": 99.0,
    "MWD": 999,
    "PRES": 9999.0,
    "ATMP": 999.0,
    "WTMP": 999.0,
    "DEWP": 999.0,
    "VIS": 99.0,
    "TIDE": 99.0
}

for column, missing_value in missing_codes.items():
    clatsop.loc[clatsop[column] == missing_value, column] = float("nan")

# Build NOAA UTC timestamp
clatsop["timestamp_utc"] = pd.to_datetime(
    {
        "year": clatsop["#YY"],
        "month": clatsop["MM"],
        "day": clatsop["DD"],
        "hour": clatsop["hh"],
        "minute": clatsop["mm"]
    },
    utc=True
)

print("\nCLEANED CLATSOP DATA:")
print("ROWS:", len(clatsop))
print("START:", clatsop["timestamp_utc"].min())
print("END:", clatsop["timestamp_utc"].max())

print("\nAVAILABLE OBSERVATIONS:")
print(clatsop[measurement_columns].count())

measurement_columns = [
    "WDIR", "WSPD", "GST", "WVHT", "DPD", "APD",
    "MWD", "PRES", "ATMP", "WTMP", "DEWP", "VIS", "TIDE"
]

for column in measurement_columns:
    clatsop[column] = pd.to_numeric(clatsop[column], errors="coerce")

missing_codes = {
    "WDIR": 999,
    "WSPD": 99.0,
    "GST": 99.0,
    "WVHT": 99.0,
    "DPD": 99.0,
    "APD": 99.0,
    "MWD": 999,
    "PRES": 9999.0,
    "ATMP": 999.0,
    "WTMP": 999.0,
    "DEWP": 999.0,
    "VIS": 99.0,
    "TIDE": 99.0
}

for column, missing_value in missing_codes.items():
    clatsop.loc[clatsop[column] == missing_value, column] = float("nan")

clatsop["timestamp_utc"] = pd.to_datetime(
    {
        "year": clatsop["#YY"],
        "month": clatsop["MM"],
        "day": clatsop["DD"],
        "hour": clatsop["hh"],
        "minute": clatsop["mm"]
    },
    utc=True
)

print("\nCLEANED CLATSOP DATA:")
print("ROWS:", len(clatsop))
print("START:", clatsop["timestamp_utc"].min())
print("END:", clatsop["timestamp_utc"].max())

print("\nAVAILABLE OBSERVATIONS:")
print(clatsop[measurement_columns].count())

import pandas as pd
import requests
import certifi

url = "https://www.fpc.org/web/apps/adultsalmon/R_adultcounts_annualsum_results.php"

response = requests.get(
    url,
    verify=certifi.where()
)

print("HTTP STATUS:", response.status_code)
print("BYTES:", len(response.content))

print("\nFIRST 1000 CHARACTERS:")
print(response.text[:1000])