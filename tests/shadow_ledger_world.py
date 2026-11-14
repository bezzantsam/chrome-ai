"""Deterministic synthetic 2027 world for the shadow-ledger audit tests.

Everything is built with the REAL production code paths (``shadow_forecast.issue`` for vintages,
``wdfw_prospective_eval.candidates_from_source`` for observations) from a synthetic fixture model and synthetic
future WDFW pages. No network, no database, no frozen-model bytes, no real 2027 data.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path

from chrome_ai import cloud_automation as automation
from chrome_ai import shadow_ledger_audit as audit
from chrome_ai import wdfw_prospective_eval as prospective
from chrome_ai.shadow_forecast import issue
from chrome_ai.shadow_model import load_spec

from test_shadow_forecast import _model, _tides

UTC = timezone.utc


def tides_variant(delta: float = 0.0) -> bytes:
    """Same shape as the fixture tides, with every high tide shifted: a different NOAA prediction."""
    lines = ["Date Time,Prediction,Type"]
    for d in range(1, 32):
        lines.append(f"2027-08-{d:02d} 06:00,{8 + d / 100 + delta:.2f},H")
        lines.append(f"2027-08-{d:02d} 12:00,{-1 + d / 100:.2f},L")
    return ("\n".join(lines) + "\n").encode()


def wdfw_page(rows: dict[int, object], other_years: tuple = ()) -> bytes:
    """rows: day -> (anglers, kept) | 'nosample' | 'closed' | 'blank'. ``other_years`` adds older year sections."""
    older = "".join(f"<h2>{y}</h2><table><tr><th>Date</th></tr><tr><td>Aug 1</td></tr></table>" for y in other_years)
    body = [f"<html><body>{older}<h2>2027</h2><table><tr><th>Date</th><th>Boats</th><th>Anglers</th><th>Chinook Kept</th>"
            "<th>Coho Kept</th><th>Comments</th></tr>"]
    for day, value in sorted(rows.items()):
        if value == "nosample":
            body.append(f"<tr><td>Aug {day}</td><td>0</td><td>No Sample</td><td>No Sample</td><td>No Sample</td><td></td></tr>")
        elif value == "closed":
            body.append(f"<tr><td>Aug {day}</td><td>8</td><td>12</td><td>Retention closed</td><td>3</td>"
                        "<td>Chinook retention closed</td></tr>")
        elif value == "blank":
            body.append(f"<tr><td>Aug {day}</td><td>5</td><td>10</td><td></td><td>2</td><td></td></tr>")
        else:
            anglers, kept = value
            body.append(f"<tr><td>Aug {day}</td><td>6</td><td>{anglers}</td><td>{kept}</td><td>2</td><td></td></tr>")
    body.append("</table></body></html>")
    return "".join(body).encode()


class World:
    def __init__(self, tmp_path: Path, *, first=date(2027, 7, 25), last=date(2027, 8, 24), skip=(), hour=14):
        self.tmp = Path(tmp_path)
        self.model_path = self.tmp / "model.json"
        self.model_path.write_text(json.dumps(_model(), indent=2) + "\n")
        _, self.model_sha = load_spec(self.model_path)
        self.snapshot = audit.LedgerSnapshot()
        self.snapshot.artifacts[self.model_sha] = self.model_path.read_bytes()
        self.runs: dict[date, str] = {}
        self.captures = 0
        day = first
        while day <= last:
            if day not in skip:
                self.issue_on(day, hour=hour)
            day += timedelta(days=1)

    def issue_on(self, day: date, *, hour=14, tides: bytes | None = None, second: int = 0, skew: float = 3.0) -> str:
        at = datetime(day.year, day.month, day.day, hour, 0, second, tzinfo=UTC)
        data = tides if tides is not None else _tides()
        root = self.tmp / f"issued-{len(self.snapshot.issuances)}"
        report = issue(self.model_path, root, year=2027, fetch=lambda url: data, clock=lambda: at)
        folder = Path(report["saved_to"])
        manifest_path = folder / "issuance_manifest.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["primary_scoring_horizon_calendar_days"] = automation.HORIZON_DAYS
        manifest["primary_scoring_target_date"] = (day + timedelta(days=7)).isoformat()
        manifest_path.write_text(json.dumps(manifest, indent=2, allow_nan=False) + "\n")
        blobs = {"noaa": (folder / "noaa_issued_predicted_tides.csv").read_bytes(),
                 "ledger": (folder / "issued_shadow_predictions.jsonl").read_bytes(),
                 "manifest": manifest_path.read_bytes()}
        digests = {k: hashlib.sha256(v).hexdigest() for k, v in blobs.items()}
        for key, blob in blobs.items():
            self.snapshot.artifacts[digests[key]] = blob
        rows = [json.loads(line) for line in blobs["ledger"].decode().splitlines()]
        self.snapshot.issuances.append({
            "run_id": manifest["run_id"], "forecast_year": 2027, "claimed_issued_at_utc": at,
            "accepted_at_utc": at + timedelta(seconds=skew), "model_sha256": self.model_sha,
            "noaa_sha256": digests["noaa"], "prediction_ledger_sha256": digests["ledger"],
            "local_manifest_sha256": digests["manifest"], "forecast_count": len(rows),
            "first_forecast_date": date.fromisoformat(manifest["first_forecast_date"]),
            "last_forecast_date": date.fromisoformat(manifest["last_forecast_date"]),
            "shadow_only": True, "no_actual_outcomes_used": True,
        })
        for r in rows:
            self.snapshot.predictions.append({
                "prediction_id": r["prediction_id"], "run_id": manifest["run_id"],
                "forecast_date_local": date.fromisoformat(r["forecast_date_local"]),
                "predicted_retained_chinook_cpue": r["predicted_retained_chinook_cpue"],
                "fixed_seasonal_baseline_cpue": r["fixed_seasonal_baseline_cpue"],
                "tide_high_ft": r["tide_high_ft"], "tide_low_ft": r["tide_low_ft"], "tide_range_ft": r["tide_range_ft"],
                "regulation_status": r["regulation_status"],
            })
        self.runs[day] = manifest["run_id"]
        return manifest["run_id"]

    def capture(self, accepted: datetime, rows: dict[int, object], *, stage: bool = True, other_years: tuple = ()) -> str:
        return self.capture_raw(accepted, wdfw_page(rows, other_years), stage=stage)

    def capture_raw(self, accepted: datetime, raw: bytes, *, stage: bool = True, status: str = "raw_needs_review",
                    digest: str | None = None) -> str:
        self.captures += 1
        sha = hashlib.sha256(raw).hexdigest()
        capture_id = hashlib.sha256(f"capture-{self.captures}".encode()).hexdigest()
        self.snapshot.blobs[sha] = raw
        self.snapshot.captures.append({
            "capture_id": capture_id, "source_key": audit.SOURCE_KEY, "source_url": "https://example.invalid/wdfw",
            "sha256": digest or sha, "retrieved_at_utc": accepted, "accepted_at_utc": accepted, "data_status": status})
        if digest:
            self.snapshot.blobs[digest] = raw
        if stage:
            for c in prospective.candidates_from_source(raw, capture_id, accepted):
                # the database returns a real date for this column
                self.snapshot.candidates.append({**c, "forecast_date_local": date.fromisoformat(c["forecast_date_local"])})
        return capture_id

    def evaluate(self) -> dict:
        return audit.replay_evaluation(self.snapshot, model_sha=self.model_sha)

    def store_evaluation(self) -> dict:
        summary = self.evaluate()
        row = {k: summary[k] for k in ("snapshot_id", "evaluation_version", "model_sha256", "scoring_status",
                                       "scoring_approved", "coverage_days", "eligible_forecast_days",
                                       "observed_candidate_days", "paired_diagnostic_days", "revision_conflict_days",
                                       "provisional_model_mae", "provisional_baseline_mae", "evidence")}
        row["evidence"] = json.loads(json.dumps(row["evidence"]))
        self.snapshot.snapshots.append(row)
        return row

    def audit(self, *, as_of=date(2027, 9, 5), anchor=None, replay=True) -> dict:
        return audit.audit(self.snapshot, as_of=as_of, anchor=anchor, model_sha=self.model_sha, replay=replay)

    def copy_snapshot(self) -> audit.LedgerSnapshot:
        return deepcopy(self.snapshot)
