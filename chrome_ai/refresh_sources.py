"""Scheduled, review-only snapshots of public Chrome AI source documents.

This intentionally does NOT alter validated fishery tables, model parameters,
or the frozen 2027 hypothesis. Every downloaded document is stored with SHA-256
and HTTP metadata in a workflow artifact so changed HTML/PDF formats can be
inspected before a parser or forecast is updated.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import ssl
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import truststore


def source_specs(today: date) -> dict[str, dict[str, str]]:
    next_week = today + timedelta(days=7)
    tide_params = {
        "product": "predictions", "application": "chrome_ai_research",
        "begin_date": today.strftime("%Y%m%d"),
        "end_date": next_week.strftime("%Y%m%d"),
        "datum": "MLLW", "station": "9439040", "time_zone": "lst_ldt",
        "units": "english", "interval": "hilo", "format": "csv",
    }
    return {
        "odfw_creel_index": {
            "url": "https://www.dfw.state.or.us/fish/OSCRP/CRM/sport_fishery_updates/columbia.asp",
            "filename": "odfw_creel_index.html",
            "type": "discovery_only",
        },
        "wdfw_buoy10_index": {
            "url": "https://wdfw.wa.gov/fishing/reports/creel/buoy10",
            "filename": "wdfw_buoy10_index.html",
            "type": "discovery_only",
        },
        "astoria_tide_predictions": {
            "url": "https://api.tidesandcurrents.noaa.gov/api/prod/datagetter?" + urlencode(tide_params),
            "filename": "astoria_tide_predictions.csv",
            "type": "prediction_feed",
        },
        "noaa_ndbc_46029_realtime": {
            "url": "https://www.ndbc.noaa.gov/data/realtime2/46029.txt",
            "filename": "noaa_46029_realtime.txt",
            "type": "recent_observations_not_forecast_features",
        },
    }


def download_bytes(url: str, timeout: float = 30.0, max_bytes: int = 5_000_000) -> bytes:
    req = Request(url, headers={
        "User-Agent": "ChromeAIResearch/0.2 (+https://github.com/bezzantsam/chrome-ai)",
        "Accept": "text/html,text/plain,text/csv,application/json,*/*;q=0.1",
    })
    # Use the OS certificate trust store (macOS Keychain / Windows / Linux)
    # rather than relying on Python's potentially incomplete OpenSSL CA path.
    # TLS certificate verification and hostname checking remain enabled.
    context = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    with urlopen(req, timeout=timeout, context=context) as response:
        payload = response.read(max_bytes + 1)
    if len(payload) > max_bytes:
        raise ValueError("Source response exceeds allowed size")
    if not payload.strip():
        raise ValueError("Empty source response")
    return payload


def refresh(today: date, output_dir: Path, fetch=download_bytes) -> dict:
    """Download review snapshots and leave unsuccessful sources explicit."""
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    manifest = {
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "snapshot_date": today.isoformat(),
        "review_required": True,
        "auto_retrain": False,
        "auto_publish_predictions": False,
        "sources": {},
    }
    for key, spec in source_specs(today).items():
        record = {"url": spec["url"], "type": spec["type"]}
        try:
            raw = fetch(spec["url"])
            if not raw.strip():
                raise ValueError("Empty source response")
            # NOAA may return an HTTP 200 response with an error message.
            if key == "astoria_tide_predictions":
                text = raw.decode("utf-8", errors="replace").lower()
                if '"error"' in text or "error:" in text or "date time" not in text:
                    raise ValueError("NOAA predictions response is not the expected CSV format")
            (output_dir / spec["filename"]).write_bytes(raw)
            record.update({"status": "downloaded_needs_review", "filename": spec["filename"],
                           "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()})
        except Exception as exc:
            # This is not interpreted as 'no catch' or 'no fish'.
            record.update({"status": "failed", "error": f"{type(exc).__name__}: {exc}"})
        manifest["sources"][key] = record
    (output_dir / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    return manifest


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--date", type=date.fromisoformat, default=date.today())
    p.add_argument("--output-dir", default="artifacts/source_refresh")
    args = p.parse_args(argv)
    manifest = refresh(args.date, Path(args.output_dir))
    for key, item in manifest["sources"].items():
        print(f"{key}: {item['status']}")
    if any(item["status"] == "failed" for item in manifest["sources"].values()):
        raise SystemExit("At least one feed failed. Inspect the workflow artifact and repair the source parser; no forecast was published.")


if __name__ == "__main__":
    main()
