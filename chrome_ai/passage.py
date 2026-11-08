"""Review-only adult fish-passage acquisition from Fish Passage Center exports.

Bonneville (BON) and Willamette Falls (WFA) are distinct subbasins.
DART calls Willamette Falls WFF: site identifiers are provider-specific.

FPC query/CSV links are dynamically generated and may change. A changed
response or unexpected schema is an auditable failure, not a zero fish count.
No data fetched here is automatically approved as a forecast feature.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, timezone
import hashlib
from io import BytesIO
import json
from pathlib import Path
import re
import ssl
from urllib.parse import urlencode, urljoin, urlparse
from urllib.request import Request, urlopen

from bs4 import BeautifulSoup
import pandas as pd
import truststore

FPC_ENDPOINT = "https://www.fpc.org/web/apps/adultsalmon/R_adultcount_dataquery_results.php"
SITES = {
    "bonneville": {"fpc_code": "BON", "dart_code": "BON", "river": "Columbia"},
    "willamette_falls": {"fpc_code": "WFA", "dart_code": "WFF", "river": "Willamette"},
}
SPECIES = {"chinook": "ChinookAdult", "coho": "CohoAdult"}
MAX_YEAR = 2026
MAX_BYTES = 8_000_000


class PassageFormatError(ValueError):
    """Unrecognized report data requiring human review."""


def fpc_request(site: str, species: str, year: int) -> tuple[str, bytes]:
    if site not in SITES or species not in SPECIES:
        raise ValueError("Unknown FPC site or species")
    if not 2014 <= year <= MAX_YEAR:
        raise ValueError("Passage backfill restricted to 2014–2026")
    body = urlencode({
        "dam": SITES[site]["fpc_code"],
        "species": species,
        "sdate": f"{year}-01-01",
        "edate": f"{year}-12-31",
        "datatype": "daily",
    }).encode("ascii")
    return FPC_ENDPOINT, body


def verified_download(url: str, *, data: bytes | None = None) -> bytes:
    """Download with native trusted roots, hostname checking, and size limits."""
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in {"www.fpc.org", "fpc.org"}:
        raise PassageFormatError("Passage export must be on HTTPS fpc.org")
    req = Request(url, data=data, headers={
        "User-Agent": "ChromeAIResearch/0.3 (https://github.com/bezzantsam/chrome-ai)",
        "Accept": "text/html,text/csv,text/plain,*/*;q=0.1",
    })
    context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    with urlopen(req, timeout=45, context=context) as response:
        # Reject unexpected redirects to third-party domains.
        final = urlparse(response.geturl())
        if final.scheme != "https" or final.hostname not in {"www.fpc.org", "fpc.org"}:
            raise PassageFormatError("FPC redirected outside the expected host")
        content = response.read(MAX_BYTES + 1)
    if not content.strip() or len(content) > MAX_BYTES:
        raise PassageFormatError("Empty or oversized FPC response")
    return content


def find_csv_export(html: bytes) -> str:
    soup = BeautifulSoup(html, "html.parser")
    urls = []
    for link in soup.find_all("a", href=True):
        href = link["href"]
        if re.search(r"\.csv(?:[?#]|$)", href, re.I):
            resolved = urljoin(FPC_ENDPOINT, href)
            parsed = urlparse(resolved)
            if parsed.scheme == "https" and parsed.hostname in {"www.fpc.org", "fpc.org"}:
                urls.append(resolved)
    urls = list(dict.fromkeys(urls))
    if len(urls) != 1:
        raise PassageFormatError(f"Expected one FPC CSV export link, got {len(urls)}")
    return urls[0]


def parse_fpc_csv(raw: bytes, *, site: str, species: str, year: int) -> pd.DataFrame:
    """Parse exact adult-series columns; unrecognized source schemas fail."""
    if site not in SITES or species not in SPECIES:
        raise ValueError("Unknown FPC site or species")
    frame = pd.read_csv(BytesIO(raw), dtype=str)
    frame.columns = frame.columns.str.strip()
    label = SPECIES[species]
    if "Date" not in frame or label not in frame:
        raise PassageFormatError(f"Missing Date or {label}: {frame.columns.tolist()}")
    dates = pd.to_datetime(frame["Date"], format="%m/%d/%Y", errors="coerce")
    valid_dates = dates.notna()
    # Historic FPC exports sometimes append footer/meta rows without dates.
    if not valid_dates.any():
        raise PassageFormatError("No parseable FPC observation dates")
    dates = dates.loc[valid_dates]
    if (dates.dt.year != year).any() or dates.dt.normalize().duplicated().any():
        raise PassageFormatError("Out-of-year or duplicate FPC observation dates")
    counts_raw = frame.loc[valid_dates, label].str.replace(",", "", regex=False).str.strip()
    missing = counts_raw.isna() | counts_raw.eq("") | counts_raw.str.lower().isin(["na", "n/a", "-", "nr"])
    parsed = pd.to_numeric(counts_raw.where(~missing), errors="coerce")
    # Historic FPC exports can contain negative count values. Their meaning
    # is not verified. Preserve the published values for review without
    # treating them as physically negative migrating fish.
    malformed = ~missing & parsed.isna()
    if malformed.any():
        examples = [
            f"{day.date().isoformat()}={value!r}"
            for day, value in zip(dates.loc[malformed].head(5), counts_raw.loc[malformed].head(5))
        ]
        raise PassageFormatError(f"Unrecognized FPC adult count tokens: {examples}")
    if ((parsed.dropna() % 1) != 0).any():
        examples = counts_raw.loc[parsed.notna() & (parsed % 1 != 0)].head(5).tolist()
        raise PassageFormatError(f"Non-integer adult passage counts: {examples}")
    negative = parsed < 0
    status = [
        ("not_reported" if pd.isna(value) else
         "negative_source_value_requires_review" if value < 0 else
         "reported")
        for value in parsed.to_numpy()
    ]
    result = pd.DataFrame({
        "date": dates.dt.strftime("%Y-%m-%d").to_numpy(),
        "site": site,
        "fpc_site_code": SITES[site]["fpc_code"],
        "species": species,
        "adult_count": parsed.mask(negative).to_numpy(),
        "adult_count_source_value": parsed.to_numpy(),
        "adult_count_source_text": frame.loc[valid_dates, label].to_numpy(),
        "observation_status": status,
        "source_system": "FPC",
    })
    return result.sort_values("date").reset_index(drop=True)


def snapshot_passage(
    output_dir: Path, *, site: str = "bonneville",
    species: str = "chinook", year: int = 2025,
    download=verified_download,
) -> dict:
    """Collect raw source + parsed observations for manual review, fail closed."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    endpoint, request_body = fpc_request(site, species, year)
    stem = f"fpc_{SITES[site]['fpc_code'].lower()}_{species}_{year}"
    report = {
        "site": site, "site_code": SITES[site]["fpc_code"],
        "species": species, "year": year,
        "retrieved_utc": datetime.now(timezone.utc).isoformat(),
        "source_query": endpoint, "source_query_parameters": {
            "site": SITES[site]["fpc_code"], "species": species, "year": year,
        },
        "review_required": True, "approved_for_training": False,
        "eligible_for_forecast": False, "status": "failed",
    }
    try:
        html = download(endpoint, data=request_body)
        html_path = output_dir / f"{stem}_response.html"
        html_path.write_bytes(html)
        report["response_sha256"] = hashlib.sha256(html).hexdigest()
        csv_url = find_csv_export(html)
        raw_csv = download(csv_url)
        (output_dir / f"{stem}_raw.csv").write_bytes(raw_csv)
        frame = parse_fpc_csv(raw_csv, site=site, species=species, year=year)
        staged_path = output_dir / f"{stem}_staged.csv"
        frame.to_csv(staged_path, index=False)
        flagged = frame.loc[
            frame["observation_status"] == "negative_source_value_requires_review"
        ].copy()
        flags_path = output_dir / f"{stem}_quality_flags.csv"
        flagged.to_csv(flags_path, index=False)
        august = frame.loc[frame["date"].str.slice(5, 7) == "08"].copy()
        report.update({
            "status": "needs_review" if len(flagged) else "staged_needs_review",
            "csv_url": csv_url,
            "csv_sha256": hashlib.sha256(raw_csv).hexdigest(),
            "staged_sha256": hashlib.sha256(staged_path.read_bytes()).hexdigest(),
            "quality_flags_sha256": hashlib.sha256(flags_path.read_bytes()).hexdigest(),
            "observation_rows": len(frame),
            "august_observation_rows": len(august),
            "august_negative_source_count_rows": int(
                (august.observation_status == "negative_source_value_requires_review").sum()
            ),
            "missing_count_rows": int((frame.observation_status == "not_reported").sum()),
            "negative_source_count_rows": len(flagged),
            "negative_source_count_examples": flagged[
                ["date", "adult_count_source_value"]
            ].head(5).to_dict("records"),
            "first_observation": frame.date.min(),
            "last_observation": frame.date.max(),
        })
        if len(flagged):
            report["warning"] = (
                "Negative source values need agency clarification. Raw values "
                "are preserved; nonnegative adult_count is missing for those "
                "dates and no training/forecast use is authorized."
            )
        if year == date.today().year:
            report["warning"] = (
                "Recent zero counts may mean 'not yet reported' per FPC. "
                "Publication time and reporting completeness must be audited."
            )
    except Exception as exc:
        report["error"] = f"{type(exc).__name__}: {exc}"
    (output_dir / f"{stem}_manifest.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--site", choices=sorted(SITES), default="bonneville")
    parser.add_argument("--species", choices=sorted(SPECIES), default="chinook")
    parser.add_argument("--year", type=int, default=2025)
    parser.add_argument("--output-dir", type=Path, default=Path("artifacts/passage"))
    args = parser.parse_args(argv)
    report = snapshot_passage(args.output_dir, site=args.site,
                              species=args.species, year=args.year)
    print(json.dumps(report, indent=2))
    if report["status"] == "failed":
        raise SystemExit("FPC feed unavailable or unrecognized; nothing promoted")


if __name__ == "__main__":
    main()
