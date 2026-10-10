import pandas as pd
import requests
import certifi
from bs4 import BeautifulSoup
from io import StringIO
from pathlib import Path


RESULTS_URL = (
    "https://www.fpc.org/web/apps/adultsalmon/"
    "R_adultcount_dataquery_results.php"
)

BASE_URL = "https://www.fpc.org"

OUTPUT_DIR = Path("chrome/data/processed")
OUTPUT_DIR.mkdir(parents=True, exist_ok=True)


def get_fpc_data(year, species):
    payload = {
        "dam": "BON",
        "species": species,
        "sdate": f"{year}-01-01",
        "edate": f"{year}-12-31",
        "datatype": "daily"
    }

    response = requests.post(
        RESULTS_URL,
        data=payload,
        verify=certifi.where()
    )
    response.raise_for_status()

    soup = BeautifulSoup(response.text, "html.parser")

    csv_link = None

    for link in soup.find_all("a", href=True):
        if link["href"].endswith(".csv"):
            csv_link = link["href"]
            break

    if csv_link is None:
        raise ValueError(f"No CSV found for {species} {year}")

    csv_response = requests.get(
        BASE_URL + csv_link,
        verify=certifi.where()
    )
    csv_response.raise_for_status()

    df = pd.read_csv(StringIO(csv_response.text))

    # FPC puts two metadata/footer rows at the bottom.
    # They do not contain valid dates, so remove them.
    df["Date"] = pd.to_datetime(
        df["Date"],
        format="%m/%d/%Y",
        errors="coerce"
    )

    df = df[df["Date"].notna()].copy()

    df["year"] = year

    print(
        year,
        species,
        "rows:",
        len(df)
    )

    return df


chinook_years = []
coho_years = []


for year in range(2014, 2027):
    chinook_years.append(
        get_fpc_data(year, "chinook")
    )

    coho_years.append(
        get_fpc_data(year, "coho")
    )


chinook = pd.concat(
    chinook_years,
    ignore_index=True
)

coho = pd.concat(
    coho_years,
    ignore_index=True
)


# Rename before merging so the source fields remain obvious.
chinook = chinook.rename(
    columns={
        "Date": "date",
        "ChinookAdult": "bonneville_chinook_adult",
        "ChinookJack": "bonneville_chinook_jack"
    }
)

coho = coho.rename(
    columns={
        "Date": "date",
        "CohoAdult": "bonneville_coho_adult",
        "CohoJack": "bonneville_coho_jack"
    }
)


chinook = chinook[
    [
        "date",
        "bonneville_chinook_adult",
        "bonneville_chinook_jack"
    ]
].copy()

coho = coho[
    [
        "date",
        "bonneville_coho_adult",
        "bonneville_coho_jack"
    ]
].copy()


bonneville = pd.merge(
    chinook,
    coho,
    on="date",
    how="outer"
)

bonneville = bonneville.sort_values("date").reset_index(drop=True)


output_path = OUTPUT_DIR / "bonneville_daily_2014_2026.csv"

bonneville.to_csv(
    output_path,
    index=False
)


print("\nDONE")
print("ROWS:", len(bonneville))
print("START:", bonneville["date"].min())
print("END:", bonneville["date"].max())
print("DUPLICATE DATES:", bonneville["date"].duplicated().sum())

print("\nNEGATIVE VALUES PRESERVED:")
for column in [
    "bonneville_chinook_adult",
    "bonneville_chinook_jack",
    "bonneville_coho_adult",
    "bonneville_coho_jack"
]:
    print(
        column,
        (bonneville[column] < 0).sum()
    )

print("\nSAVED:")
print(output_path)