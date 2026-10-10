import pandas as pd
import requests
from io import StringIO
from bs4 import BeautifulSoup

url = "https://wdfw.wa.gov/fishing/reports/creel/buoy10"

response = requests.get(url)

tables = pd.read_html(StringIO(response.text))

soup = BeautifulSoup(response.text, "html.parser")

years = []

for heading in soup.find_all("h2"):
    text = heading.get_text(strip=True)

    if text.isdigit() and len(text) == 4:
        years.append(int(text))

print("Tables found:", len(tables))
print("Years found:", years)
print("Number of years:", len(years))

all_years = []

for year, table in zip(years, tables):

    table = table.copy()

    table.columns = [
        "date",
        "boats",
        "anglers",
        "chinook_kept",
        "coho_kept",
        "comments"
    ]

    table["year"] = year

    all_years.append(table)

combined = pd.concat(all_years, ignore_index=True)

print("Total rows:", len(combined))
print("Columns:", list(combined.columns))
print()
print(combined.head())
combined["date_raw"] = combined["date"]

combined["date"] = (
    combined["date"]
    .astype(str)
    .str.replace(".", "", regex=False)
    .str.strip()
)

combined["date"] = pd.to_datetime(
    combined["date"] + "-" + combined["year"].astype(str),
    format="mixed",
    dayfirst=False
)

print(combined[["date_raw", "year", "date"]].head(10))
print()
print("Missing dates:", combined["date"].isna().sum())
for column in ["boats", "anglers", "chinook_kept", "coho_kept"]:
    numeric = pd.to_numeric(combined[column], errors="coerce")

    bad_values = combined.loc[
        numeric.isna() & combined[column].notna(),
        column
    ].unique()

    print(f"\nNon-numeric values in {column}:")
    print(bad_values)

for column in ["boats", "anglers", "chinook_kept", "coho_kept"]:
    combined[column] = combined[column].astype(str)
    combined[column] = combined[column].str.replace("*", "", regex=False)
    combined[column] = combined[column].replace(
        ["No Sample", "Retention closed", "CLOSED", "nan"],
        None
    )
    combined[column] = pd.to_numeric(combined[column], errors="coerce")

print("\nDATA TYPES:")
print(combined[["boats", "anglers", "chinook_kept", "coho_kept"]].dtypes)

print("\nMISSING VALUES:")
print(combined[["boats", "anglers", "chinook_kept", "coho_kept"]].isna().sum())

combined["chinook_cpue"] = combined["chinook_kept"] / combined["anglers"]
combined["coho_cpue"] = combined["coho_kept"] / combined["anglers"]

print("\nCPUE SAMPLE:")
print(
    combined[
        ["date", "anglers", "chinook_kept", "chinook_cpue",
         "coho_kept", "coho_cpue"]
    ].head(10)
)
print("\nZERO ANGLER ROWS:")
print(combined[combined["anglers"] == 0][
    ["date", "year", "anglers", "chinook_kept", "coho_kept", "comments"]
])

print("\nCPUE RANGES:")


print("\nHIGHEST COHO CPUE:")
print(
    combined[
        ["date", "year", "boats", "anglers",
         "coho_kept", "coho_cpue", "comments"]
    ]
    .sort_values("coho_cpue", ascending=False)
    .head(15)
)

print("\nHIGHEST CHINOOK CPUE:")
print(
    combined[
        ["date", "year", "boats", "anglers",
         "chinook_kept", "chinook_cpue", "comments"]
    ]
    .sort_values("chinook_cpue", ascending=False)
    .head(15)
)
combined.loc[combined["coho_cpue"] > 3, "coho_cpue"] = float("nan")

print("\nCOHO CPUE AFTER FILTER:")
print(combined["coho_cpue"].describe())