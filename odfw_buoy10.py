import requests
import pandas as pd

url = "https://www.dfw.state.or.us/fish/OSCRP/CRM/sport_fishery_updates/columbia.asp"

response = requests.get(url)

print("Status:", response.status_code)
print("Page size:", len(response.text))
from bs4 import BeautifulSoup
from urllib.parse import urljoin

soup = BeautifulSoup(response.text, "html.parser")

for link in soup.find_all("a", href=True):
    text = link.get_text(" ", strip=True)
    href = link["href"]

    if "buoy" in text.lower() or "b10" in href.lower():
        print(text, "->", urljoin(url, href))
        import os

os.makedirs("chrome/data/raw/odfw", exist_ok=True)

for link in soup.find_all("a", href=True):
    text = link.get_text(" ", strip=True)
    href = link["href"]

    if "Oregon Buoy 10 Sample Summary" in text:
        pdf_url = urljoin(url, href)
        filename = pdf_url.split("/")[-1]
        filepath = os.path.join("chrome/data/raw/odfw", filename)

        print("Downloading:", filename)

        pdf_response = requests.get(pdf_url)
        pdf_response.raise_for_status()

        with open(filepath, "wb") as file:
            file.write(pdf_response.content)

        print("Saved:", filepath)

        import pdfplumber

pdf_path = "chrome/data/raw/odfw/B10_2026.pdf"

with pdfplumber.open(pdf_path) as pdf:
    print("\nPDF PAGES:", len(pdf.pages))

    first_page = pdf.pages[0]

    print("\nFIRST PAGE TEXT:")
    print(first_page.extract_text())

    print("\nTABLES FOUND ON FIRST PAGE:")
    tables = first_page.extract_tables()
    print(len(tables))

    if tables:
        for row in tables[0][:10]:
            print(row)

            rows = tables[0][2:]

columns = [
    "week",
    "date",
    "boats",
    "angler_trips",
    "chinook_kept",
    "coho_kept",
    "steelhead_kept",
    "total_kept",
    "chinook_cpue",
    "coho_cpue",
    "steelhead_cpue",
    "total_cpue",
    "chinook_released",
    "coho_released",
    "steelhead_released"
]

df = pd.DataFrame(rows, columns=columns)

print("\nDATAFRAME SHAPE:")
print(df.shape)

print("\nFIRST 10 ROWS:")
print(df.head(10).to_string(index=False))

# Keep daily rows only
df = df[df["date"] != "Total"].copy()

# Remove commas and convert numeric columns
numeric_columns = [
    "boats",
    "angler_trips",
    "chinook_kept",
    "coho_kept",
    "steelhead_kept",
    "total_kept",
    "chinook_cpue",
    "coho_cpue",
    "steelhead_cpue",
    "total_cpue",
    "chinook_released",
    "coho_released",
    "steelhead_released"
]

for column in numeric_columns:
    df[column] = (
        df[column]
        .astype(str)
        .str.replace(",", "", regex=False)
    )

    df[column] = pd.to_numeric(df[column], errors="coerce")

# Build real dates
df["date"] = pd.to_datetime(
    df["date"] + "-2026",
    format="%d-%b-%Y"
)

print("\nCLEAN DAILY DATA:")
print(df.head(10).to_string(index=False))

print("\nROWS AFTER REMOVING TOTALS:", len(df))

print("\nDATA TYPES:")
print(df.dtypes)

print("\nCHECKING ALL PDF TABLE SHAPES:")

for year in [2023, 2024, 2025, 2026]:
    pdf_path = f"chrome/data/raw/odfw/B10_{year}.pdf"

    with pdfplumber.open(pdf_path) as pdf:
        tables = pdf.pages[0].extract_tables()

        print(
            year,
            "pages:", len(pdf.pages),
            "tables:", len(tables),
            "rows:", len(tables[0]),
            "columns:", len(tables[0][0])
        )
        print("\n2025 TABLES BY PAGE:")

pdf_path = "chrome/data/raw/odfw/B10_2025.pdf"

with pdfplumber.open(pdf_path) as pdf:
    for page_number, page in enumerate(pdf.pages, start=1):
        tables = page.extract_tables()

        print(
            "Page:", page_number,
            "tables:", len(tables),
            "rows:", len(tables[0]) if tables else 0,
            "columns:", len(tables[0][0]) if tables else 0
        )

        all_2025_rows = []

with pdfplumber.open("chrome/data/raw/odfw/B10_2025.pdf") as pdf:
    for page in pdf.pages:
        tables = page.extract_tables()

        if tables:
            all_2025_rows.extend(tables[0])

print("\n2025 COMBINED RAW ROWS:", len(all_2025_rows))

for row in all_2025_rows[:5]:
    print(row)
    print("\n2025 HEADER-LIKE ROWS:")

for i, row in enumerate(all_2025_rows):
    if row[1] == "Date" or row[0] == "Week":
        print(i, row)


def parse_odfw_pdf(year):
    pdf_path = f"chrome/data/raw/odfw/B10_{year}.pdf"

    columns = [
        "week",
        "date",
        "boats",
        "angler_trips",
        "chinook_kept",
        "coho_kept",
        "steelhead_kept",
        "total_kept",
        "chinook_cpue",
        "coho_cpue",
        "steelhead_cpue",
        "total_cpue",
        "chinook_released",
        "coho_released",
        "steelhead_released"
    ]

    rows = []

    with pdfplumber.open(pdf_path) as pdf:
        for page in pdf.pages:
            tables = page.extract_tables()

            if tables:
                rows.extend(tables[0])

    df = pd.DataFrame(rows, columns=columns)
    # Remove blank rows created by PDF formatting
    df = df.replace(r"^\s*$", pd.NA, regex=True)
    df = df.dropna(how="all")
    # Remove repeated PDF headers and weekly totals
    df = df[
        (df["date"].notna()) &
        (df["date"] != "Date") &
        (df["date"] != "Total")
    ].copy()

    # Normalize the different hyphen characters used in the PDFs
    df["date"] = (
        df["date"]
        .str.replace("‐", "-", regex=False)
        .str.replace("–", "-", regex=False)
    )

    # Convert dates
    df["date"] = pd.to_datetime(
        df["date"] + f"-{year}",
        format="%d-%b-%Y",
        errors="coerce"
    )

    # Convert numeric columns
    numeric_columns = columns[2:]

    for column in numeric_columns:
        df[column] = (
            df[column]
            .astype(str)
            .str.replace(",", "", regex=False)
        )

        df[column] = pd.to_numeric(
            df[column],
            errors="coerce"
        )

    df["year"] = year

    return df

odfw_years = []

for year in [2023, 2024, 2025, 2026]:
    year_df = parse_odfw_pdf(year)

    print(
        year,
        "daily rows:",
        len(year_df),
        "missing dates:",
        year_df["date"].isna().sum()
    )

    odfw_years.append(year_df)

odfw_combined = pd.concat(
    odfw_years,
    ignore_index=True
)

print("\nODFW COMBINED ROWS:", len(odfw_combined))

print("\nROWS BY YEAR:")
print(odfw_combined.groupby("year").size())

print("\nDATE RANGE:")
print(odfw_combined["date"].min(), "to", odfw_combined["date"].max())

print("\n2025 BAD DATE ROWS:")

bad_2025 = odfw_combined[
    (odfw_combined["year"] == 2025) &
    (odfw_combined["date"].isna())
]

print(bad_2025.to_string(index=False))

print("\nLAST DATE WITH ANGLER TRIPS BY YEAR:")

for year in [2023, 2024, 2025, 2026]:
    year_data = odfw_combined[
        (odfw_combined["year"] == year) &
        (odfw_combined["angler_trips"] > 0)
    ]

    print(
        year,
        year_data["date"].max(),
        "rows with effort:",
        len(year_data)
    )

    odfw_model = odfw_combined[
    odfw_combined["angler_trips"] > 0
].copy()

print("\nMODEL-READY ODFW ROWS:", len(odfw_model))

print("\nMODEL ROWS BY YEAR:")
print(odfw_model.groupby("year").size())

print("\nMODEL DATE RANGE BY YEAR:")
print(
    odfw_model.groupby("year")["date"]
    .agg(["min", "max"])
)

import os

os.makedirs("chrome/data/processed", exist_ok=True)

output_path = "chrome/data/processed/odfw_buoy10_daily.csv"

odfw_model.to_csv(
    output_path,
    index=False
)

print("\nSAVED:", output_path)
print("ROWS SAVED:", len(odfw_model))