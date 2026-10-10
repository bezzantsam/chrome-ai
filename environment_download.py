from pathlib import Path
import requests
import certifi
import time


RAW = Path("chrome/data/raw")

WIND_DIR = RAW / "noaa_46029"
TIDE_DIR = RAW / "noaa_tides_astoria"
USGS_DIR = RAW / "usgs_columbia"

WIND_DIR.mkdir(parents=True, exist_ok=True)
TIDE_DIR.mkdir(parents=True, exist_ok=True)
USGS_DIR.mkdir(parents=True, exist_ok=True)


def download(url, path, params=None):
    if path.exists() and path.stat().st_size > 0:
        print("EXISTS:", path)
        return

    print("DOWNLOADING:", path)

    response = requests.get(
        url,
        params=params,
        verify=certifi.where(),
        timeout=120
    )

    response.raise_for_status()

    path.write_bytes(response.content)

    print(
        "SAVED:",
        path,
        "bytes:",
        len(response.content)
    )

    time.sleep(1)


# --------------------------------------------------
# 1. NOAA COLUMBIA RIVER BAR WIND / WEATHER
# Station 46029
# Historical annual files: 2014-2025
# --------------------------------------------------

print("\n=== NOAA 46029 WIND / WEATHER ===")

for year in range(2014, 2026):

    url = (
        "https://www.ndbc.noaa.gov/data/historical/stdmet/"
        f"46029h{year}.txt.gz"
    )

    path = WIND_DIR / f"46029h{year}.txt.gz"

    download(url, path)


# --------------------------------------------------
# 2. NOAA ASTORIA HIGH / LOW TIDE PREDICTIONS
# Station 9439040
# One request per year
# --------------------------------------------------

print("\n=== ASTORIA TIDES ===")

tide_url = (
    "https://api.tidesandcurrents.noaa.gov/api/prod/datagetter"
)

for year in range(2014, 2027):

    path = TIDE_DIR / f"astoria_tides_{year}.csv"

    params = {
        "product": "predictions",
        "application": "chrome_fishing_project",
        "begin_date": f"{year}0101",
        "end_date": f"{year}1231",
        "datum": "MLLW",
        "station": "9439040",
        "time_zone": "lst_ldt",
        "units": "english",
        "interval": "hilo",
        "format": "csv"
    }

    download(
        tide_url,
        path,
        params=params
    )


# --------------------------------------------------
# 3. USGS COLUMBIA RIVER
# Station 14246900
#
# 00060 = discharge
# 00010 = water temperature
# 63680 = turbidity
#
# Request instantaneous values.
# --------------------------------------------------

print("\n=== USGS COLUMBIA RIVER ===")

usgs_url = (
    "https://waterservices.usgs.gov/nwis/iv/"
)

params = {
    "format": "rdb",
    "sites": "14246900",
    "startDT": "2014-01-01",
    "endDT": "2026-09-20",
    "parameterCd": "00060,00010,63680",
    "siteStatus": "all"
}

download(
    usgs_url,
    USGS_DIR / "columbia_2014_2026.rdb",
    params=params
)


print("\n==============================")
print("ENVIRONMENT DOWNLOAD COMPLETE")
print("==============================")