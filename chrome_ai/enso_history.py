"""Review-only NOAA CPC ENSO history for future salmon cohort-lag experiments.

Official NOAA uses the Relative Oceanic Niño Index (RONI, ERSSTv6) for
operational ENSO monitoring. The legacy Oceanic Niño Index (ONI, ERSSTv6)
is retained as a sensitivity comparator, never blindly pooled with RONI.

This collects historical *revised* climate indices, not historical published
vintages. A 2–5 year association with Chinook/Coho returns is a hypothesis,
not proof of a delayed fishery effect or a forecast-ready predictor.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path

import pandas as pd

from .refresh_sources import download_bytes

CLIMATE_SOURCES = {
    "roni": "https://www.cpc.ncep.noaa.gov/data/indices/RONI.ascii.txt",
    "oni": "https://www.cpc.ncep.noaa.gov/data/indices/oni.ascii.txt",
}
SEASONS = ("DJF", "JFM", "FMA", "MAM", "AMJ", "MJJ",
           "JJA", "JAS", "ASO", "SON", "OND", "NDJ")
INDEX_FIRST_YEAR = 1950
MAX_DEVELOPMENT_YEAR = 2026
PARSER = "enso-cpc-ascii/0.1"


class EnsoFormatError(ValueError):
    """Unexpected NOAA climate series layout or missing annual history."""


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def parse_cpc_ascii(raw: bytes, *, index: str) -> pd.DataFrame:
    """Strictly parse CPC's SEAS/YR/ANOM (RONI) or SEAS/YR/TOTAL/ANOM (ONI)."""
    if index not in CLIMATE_SOURCES:
        raise ValueError("Expected NOAA index roni or oni")
    try:
        lines = raw.decode("ascii").splitlines()
    except UnicodeDecodeError as exc:
        raise EnsoFormatError("CPC index is not ASCII text") from exc
    if not lines:
        raise EnsoFormatError("Empty CPC ENSO series")
    expected_header = (["SEAS", "YR", "ANOM"] if index == "roni" else
                       ["SEAS", "YR", "TOTAL", "ANOM"])
    if lines[0].strip().upper().split() != expected_header:
        raise EnsoFormatError("CPC ENSO header/schema mismatch")
    records = []
    previous = None
    for line_number, text in enumerate(lines[1:], 2):
        if not text.strip():
            continue
        cells = text.split()
        if len(cells) != len(expected_header):
            raise EnsoFormatError(f"CPC index row {line_number}: wrong field count")
        season = cells[0].upper()
        try:
            year = int(cells[1])
            value = float(cells[-1])
            # Ensure values are ordinary finite anomalies rather than sentinels.
            if not -5.0 < value < 5.0:
                raise ValueError("ENSO index outside physical range")
            if index == "oni":
                total = float(cells[2])
                if not 15.0 < total < 40.0:
                    raise ValueError("ONI absolute SST outside plausible range")
        except ValueError as exc:
            raise EnsoFormatError(
                f"CPC index row {line_number}: invalid numeric observations"
            ) from exc
        if season not in SEASONS or not INDEX_FIRST_YEAR <= year <= MAX_DEVELOPMENT_YEAR:
            raise EnsoFormatError(f"CPC index row {line_number}: invalid year or season")
        key = (year, SEASONS.index(season))
        if previous is not None and key <= previous:
            raise EnsoFormatError(f"CPC index row {line_number}: out of order or repeated")
        previous = key
        records.append({"year": year, "season": season, f"{index}_anomaly_c": value})
    frame = pd.DataFrame(records)
    if frame.empty or frame.year.min() != INDEX_FIRST_YEAR:
        raise EnsoFormatError("Missing start of NOAA 1950 ENSO record")
    if frame.year.max() < 2025:
        raise EnsoFormatError("NOAA record does not include recent 2025 climate")
    # Every past year must contain exactly 12 seasons. NOAA's newest
    # current year is allowed to be incomplete; never fill missing future.
    for year, part in frame.groupby("year"):
        if year < frame.year.max() and len(part) != 12:
            raise EnsoFormatError(f"NOAA {index} {year}: incomplete historic year")
    return frame


def category(peak: float, trough: float) -> str:
    """Descriptive annual index bands, NOT official 5-season ENSO episodes."""
    if pd.isna(peak) or pd.isna(trough):
        return "unknown"
    if peak >= .5 and trough <= -.5:
        return "mixed_warm_and_cold"
    if peak >= 1.5:
        return "strong_warm_index"
    if peak >= .5:
        return "warm_index"
    if trough <= -1.5:
        return "strong_cold_index"
    if trough <= -.5:
        return "cold_index"
    return "neutral_index"


def yearly_summary(frame: pd.DataFrame, index: str) -> pd.DataFrame:
    col = f"{index}_anomaly_c"
    by_year = frame.groupby("year")[col].agg(
        peak_warm="max", peak_cold="min",
        mean="mean", seasonal_rows="count"
    ).reset_index()
    by_year["index_band"] = [
        category(high, low)
        for high, low in zip(by_year.peak_warm, by_year.peak_cold)
    ]
    by_year["index"] = index
    return by_year


def lagged_candidate_features(
    roni: pd.DataFrame, oni: pd.DataFrame,
    *, start_year: int = 2014, end_year: int = MAX_DEVELOPMENT_YEAR,
) -> pd.DataFrame:
    """Build only *prior* climate-year features for fishing seasons.

    At forecast year's August 1, even the entire previous calendar year's
    3-month index series (including NDJ centered in December) has ended.
    NOAA's revisions and exact original issue dates are STILL unverified;
    these values are NOT automatically forecast eligible.
    """
    if not 2014 <= start_year <= end_year <= MAX_DEVELOPMENT_YEAR:
        raise ValueError("Forecast development feature years must be 2014–2026")
    summaries = {
        "roni": yearly_summary(roni, "roni").set_index("year"),
        "oni": yearly_summary(oni, "oni").set_index("year"),
    }
    records = []
    for forecast_year in range(start_year, end_year + 1):
        record = {
            "year": forecast_year,
            "feature_availability_verified": False,
            "approved_for_modeling": False,
            "target_species": "both_chinook_and_coho",
            "index_vintage": "retrospective_revised_no_original_issue_timestamps",
        }
        for lag in range(1, 6):
            climate_year = forecast_year - lag
            for name, summary in summaries.items():
                if climate_year not in summary.index:
                    raise EnsoFormatError(
                        f"Missing {name} climate year {climate_year} for "
                        f"fishing year {forecast_year}"
                    )
                values = summary.loc[climate_year]
                if int(values["seasonal_rows"]) != 12:
                    raise EnsoFormatError(
                        f"{name} lag {lag} climate year {climate_year} incomplete"
                    )
                record[f"{name}_peak_warm_lag{lag}y"] = float(values["peak_warm"])
                record[f"{name}_peak_cold_lag{lag}y"] = float(values["peak_cold"])
                record[f"{name}_band_lag{lag}y"] = str(values["index_band"])
        # One compact research feature: strongest warm RONI across 2–5 years.
        record["roni_max_warm_2to5y"] = max(
            record[f"roni_peak_warm_lag{lag}y"] for lag in (2, 3, 4, 5)
        )
        # Strict boolean means *an index-season crossed the threshold*, not
        # an agency-confirmed, five-season ENSO event.
        record["roni_strong_warm_signal_2to5y"] = (
            record["roni_max_warm_2to5y"] >= 1.5
        )
        records.append(record)
    return pd.DataFrame(records)


def snapshot_enso(
    output_dir: Path, *, fetch=download_bytes,
    start_year: int = 2014, end_year: int = MAX_DEVELOPMENT_YEAR,
) -> dict:
    folder = Path(output_dir)
    folder.mkdir(parents=True, exist_ok=True)
    paths = {name: folder / f"cpc_{name}_raw.txt" for name in CLIMATE_SOURCES}
    audit = {
        "retrieved_utc": datetime.now(timezone.utc).isoformat(),
        "parser_version": PARSER,
        "status": "failed", "approved_for_modeling": False,
        "review_required": True, "feature_availability_verified": False,
        "auto_train": False, "auto_publish": False,
        "source_indices": {}, "source_selection": "RONI ERSSTv6 primary; ONI ERSSTv6 comparator",
        "warning": "CPC historical series are retrospectively revised; original "
                   "publication vintages for historical forecast issue dates "
                   "have not been verified. No causality implied by 2–5y lags.",
    }
    try:
        parsed = {}
        for name, url in CLIMATE_SOURCES.items():
            raw = fetch(url)
            paths[name].write_bytes(raw)
            frame = parse_cpc_ascii(raw, index=name)
            dest = folder / f"cpc_{name}_seasonal.csv"
            frame.to_csv(dest, index=False)
            parsed[name] = frame
            audit["source_indices"][name] = {
                "source_url": url,
                "raw_sha256": sha(raw),
                "seasonal_sha256": sha(dest.read_bytes()),
                "source_year_first": int(frame.year.min()),
                "source_year_last": int(frame.year.max()),
                "seasons": len(frame),
            }
        features = lagged_candidate_features(
            parsed["roni"], parsed["oni"],
            start_year=start_year, end_year=end_year,
        )
        feature_path = folder / "enso_lagged_year_candidates.csv"
        features.to_csv(feature_path, index=False)
        audit.update({
            "start_year": start_year, "end_year": end_year,
            "yearly_feature_rows": len(features),
            "features_sha256": sha(feature_path.read_bytes()),
            "status": "staged_needs_review",
        })
    except (OSError, ValueError, UnicodeError) as exc:
        audit["error"] = f"{type(exc).__name__}: {exc}"
    (folder / "enso_manifest.json").write_text(
        json.dumps(audit, indent=2) + "\n"
    )
    return audit


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--start-year", type=int, default=2014)
    p.add_argument("--end-year", type=int, default=MAX_DEVELOPMENT_YEAR)
    p.add_argument("--output-dir", type=Path, default=Path("artifacts/climate"))
    args = p.parse_args(argv)
    result = snapshot_enso(args.output_dir, start_year=args.start_year,
                           end_year=args.end_year)
    for source, record in result["source_indices"].items():
        print(f"{source.upper()}: {record['seasons']} NOAA seasonal records, "
              f"{record['source_year_first']}–{record['source_year_last']}")
    print(f"ENSO: {result['status']}, "
          f"{result.get('yearly_feature_rows', 0)} year-lag candidate rows. "
          "No training or forecasts.")
    if result["status"] != "staged_needs_review":
        raise SystemExit(f"ENSO download/parse needs review: {result.get('error')}")


if __name__ == "__main__":
    main()
