"""Pre-registered retrospective: does tide-at-sunrise add held-out skill? (issue #14)

Research only. Plan: ``docs/TIDE_SUNRISE_RETROSPECTIVE_PLAN.md`` and the pinned
``tide_sunrise_plan.json``. This module never touches the frozen August 2027
model or its +/-150-minute hypothesis, never reads a 2027 outcome, never
serializes a model, and never produces a forecast. A null or negative result is
a valid, reportable outcome.

Features are a pure function of (calendar date, NOAA *predicted* astronomical
tide events, fixed constants). They cannot see catches, creel counts or
observed environmental data; ``build_astronomy_features`` takes no outcome
column and a test proves invariance when outcomes change.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import itertools
import json
from math import acos, asin, atan2, cos, degrees, pi, radians, sin, tan
from pathlib import Path
from typing import Callable

import numpy as np
import pandas as pd

from .benchmark import expanding_year_folds, make_models
from .feature_policy import screen_forward_year_ablation
from .provisional_eval import (
    MIN_TRAIN_YEARS, load_audited_views, select_audited_august
)
from .refresh_sources import download_bytes
from .staging import parse_noaa_predictions
from .sunrise_ridge_ablation import sunrise_local_astoria
from .tide_backfill import API, MAX_YEAR, MIN_YEAR, PARSER, _year_coverage
from .year_block_robustness import load_seasonal_evaluation
from .yearly_diagnostics import EvaluationReportError

PLAN_PATH = Path(__file__).with_name("tide_sunrise_plan.json")
PLAN_SHA256 = "0f57a1c993eef7f63a29d57e0cf5558c13f47b0b1b16a35531f6bf0b6ca06884"
PLAN_DOC = Path(__file__).resolve().parent.parent / "docs" / "TIDE_SUNRISE_RETROSPECTIVE_PLAN.md"
EXPECTED_YEARS = tuple(range(MIN_YEAR, MAX_YEAR + 1))
ASTORIA, HAMMOND = "9439040", "9439011"
STATION_PREFIX = {ASTORIA: "astoria", HAMMOND: "hammond"}
REASON_OBSERVED = "observed_retained_cpue"
CONTROL = ("august_day", "tide_high_ft", "tide_low_ft", "tide_range_ft")


def digest(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_plan() -> dict:
    """Return the pinned plan; refuse to run if it was edited after pre-registration."""
    raw = PLAN_PATH.read_bytes()
    if hashlib.sha256(raw).hexdigest() != PLAN_SHA256:
        raise EvaluationReportError("Pre-registered plan JSON changed; refusing to run")
    return json.loads(raw)


def variant_columns(plan: dict) -> dict[str, tuple[str, ...]]:
    """Expand the plan's ``control`` token into the four control columns."""
    out = {}
    for name, cols in plan["variants"].items():
        expanded: list[str] = []
        for col in cols:
            expanded.extend(CONTROL if col == "control" else [col])
        if len(expanded) != len(set(expanded)) or len(expanded) > 10:
            raise EvaluationReportError(f"{name}: duplicate or too many features")
        out[name] = tuple(expanded)
    if out["control"] != CONTROL:
        raise EvaluationReportError("Control must be the existing season_tides Ridge")
    return out


# ---------------------------------------------------------------------------
# Astronomy: sunrise cross-check, tide events, tide phase
# ---------------------------------------------------------------------------
def sunrise_minutes_noaa(date: str, lat: float = 46.1879, lon: float = -123.8313) -> float:
    """Independent NOAA/Meeus sunrise, local PDT minutes after midnight (August only)."""
    ts = pd.Timestamp(date)
    if ts.month != 8 or not MIN_YEAR <= ts.year <= MAX_YEAR:
        raise EvaluationReportError("August sunrise calculation restricted to 2014–2026")
    tz = -7.0
    jd0 = ts.to_pydatetime().date().toordinal() + 1721424.5
    est = 720.0
    for _ in range(4):
        jc = (jd0 + (est - tz * 60) / 1440 - 2451545.0) / 36525
        l0 = (280.46646 + jc * (36000.76983 + jc * 0.0003032)) % 360
        m = 357.52911 + jc * (35999.05029 - 0.0001537 * jc)
        e = 0.016708634 - jc * (0.000042037 + 0.0000001267 * jc)
        c = (sin(radians(m)) * (1.914602 - jc * (0.004817 + 0.000014 * jc))
             + sin(radians(2 * m)) * (0.019993 - 0.000101 * jc)
             + sin(radians(3 * m)) * 0.000289)
        om = 125.04 - 1934.136 * jc
        lam = l0 + c - 0.00569 - 0.00478 * sin(radians(om))
        eps0 = 23 + (26 + (21.448 - jc * (46.815 + jc * (0.00059 - jc * 0.001813))) / 60) / 60
        eps = eps0 + 0.00256 * cos(radians(om))
        decl = degrees(asin(sin(radians(eps)) * sin(radians(lam))))
        y = tan(radians(eps / 2)) ** 2
        eqt = 4 * degrees(
            y * sin(2 * radians(l0)) - 2 * e * sin(radians(m))
            + 4 * e * y * sin(radians(m)) * cos(2 * radians(l0))
            - 0.5 * y * y * sin(4 * radians(l0)) - 1.25 * e * e * sin(2 * radians(m))
        )
        arg = (cos(radians(90.833)) / (cos(radians(lat)) * cos(radians(decl)))
               - tan(radians(lat)) * tan(radians(decl)))
        if not -1 <= arg <= 1:
            raise EvaluationReportError("Impossible astronomical sunrise geometry")
        ha = degrees(acos(arg))
        est = 720 - 4 * (lon + ha) - eqt + tz * 60
    return est


def sunrise_legacy_minutes(date: str) -> float:
    ts = sunrise_local_astoria(date)
    return ts.hour * 60 + ts.minute + ts.second / 60


def assert_sunrise_agreement(dates, tolerance_minutes: float = 2.0) -> float:
    """Legacy and independent sunrise must agree; returns the largest gap."""
    worst = 0.0
    for day in dates:
        gap = abs(sunrise_legacy_minutes(day) - sunrise_minutes_noaa(day))
        worst = max(worst, gap)
        if gap > tolerance_minutes:
            raise EvaluationReportError(
                f"{day}: legacy and independent sunrise differ by {gap:.1f} minutes"
            )
    return worst


def _validate_events(table: pd.DataFrame, year: int) -> pd.DataFrame:
    need = {"datetime_local", "type", "predicted_height_ft"}
    if not need.issubset(table):
        raise EvaluationReportError(f"{year}: NOAA event columns missing")
    time = pd.to_datetime(table.datetime_local, errors="coerce")
    if (time.isna().any() or not time.dt.year.eq(year).all()
            or table.type.isna().any() or not table.type.isin(["H", "L"]).all()
            or time.duplicated().any()):
        raise EvaluationReportError(f"{year}: invalid/duplicate NOAA tide events")
    try:  # local wall-clock times must exist (spring-forward hour does not)
        time.dt.tz_localize("America/Los_Angeles", nonexistent="raise", ambiguous="NaT")
    except Exception as exc:  # pandas raises NonExistentTimeError
        raise EvaluationReportError(
            f"{year}: tide event at a nonexistent local time (DST/timezone mislabel)"
        ) from exc
    out = table.copy()
    out["datetime_local"] = time
    return out


def load_station_events(
    folder: Path, station: str, years=EXPECTED_YEARS
) -> tuple[pd.DataFrame, dict]:
    """Only SHA-verified NOAA *predicted* hi/lo events for the named station."""
    if station not in STATION_PREFIX:
        raise EvaluationReportError(f"Station {station} is not approved for this study")
    years = tuple(sorted(set(years)))
    if not years or any(y not in EXPECTED_YEARS for y in years):
        raise EvaluationReportError("Tide research accepts only 2014–2026 years")
    prefix = STATION_PREFIX[station]
    folder = Path(folder)
    chunks, provenance = [], {}
    for year in years:
        stem = folder / f"{prefix}_predicted_hilo_{year}"
        files = {k: Path(f"{stem}_{k}.{'json' if k == 'manifest' else 'csv'}")
                 for k in ("raw", "events", "daily", "manifest")}
        if not all(p.is_file() for p in files.values()):
            raise EvaluationReportError(f"{year}: missing tide table for station {station}")
        manifest = json.loads(files["manifest"].read_text())
        if (manifest.get("station") != station or manifest.get("year") != year
                or manifest.get("data_kind") != "astronomical_hilo_predictions"
                or manifest.get("station_local_time") != "lst_ldt"
                or manifest.get("approved_for_training") is not False
                or manifest.get("status") != "staged_needs_review"):  # complete coverage only
            raise EvaluationReportError(
                f"{year}: tide archive is not verified astronomical predictions "
                f"for station {station} in local standard/daylight time"
            )
        for kind in ("raw", "events", "daily"):
            if digest(files[kind]) != manifest.get(f"{kind}_sha256"):
                raise EvaluationReportError(f"{year}: {kind} tide file SHA-256 mismatch")
        chunks.append(_validate_events(pd.read_csv(files["events"]), year))
        provenance[str(year)] = {
            "station": station,
            "raw_sha256": manifest["raw_sha256"],
            "events_sha256": manifest["events_sha256"],
            "manifest_sha256": digest(files["manifest"]),
        }
    events = pd.concat(chunks, ignore_index=True).sort_values("datetime_local")
    return events.reset_index(drop=True), provenance


def fetch_sensitivity_station(
    output_dir: Path, years=EXPECTED_YEARS, *, fetch: Callable[[str], bytes] = download_bytes,
) -> dict:
    """Archive Hammond predicted hi/lo events with hashes (sensitivity analysis only)."""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    summary = {}
    for year in years:
        if year not in EXPECTED_YEARS:
            raise EvaluationReportError("Only 2014–2026 tide years are allowed")
        url = (f"{API}?product=predictions&application=chrome_ai_research"
               f"&begin_date={year}0101&end_date={year}1231&datum=MLLW&station={HAMMOND}"
               "&time_zone=lst_ldt&units=english&interval=hilo&format=csv")
        stem = out / f"hammond_predicted_hilo_{year}"
        raw = fetch(url)
        Path(f"{stem}_raw.csv").write_bytes(raw)
        events, daily = parse_noaa_predictions(raw)
        coverage = _year_coverage(events, daily, year)
        events.to_csv(f"{stem}_events.csv", index=False)
        daily.to_csv(f"{stem}_daily.csv", index=False)
        manifest = {
            "year": year, "station": HAMMOND, "source_url": url,
            "retrieved_utc": datetime.now(timezone.utc).isoformat(),
            "parser_version": PARSER,
            "data_kind": "astronomical_hilo_predictions",
            "station_local_time": "lst_ldt", "datum": "MLLW", "height_units": "feet",
            "purpose": "sensitivity_only_issue_14",
            "historical_publication_verified": False,
            "approved_for_training": False, "forecast_eligible": False,
            "review_required": True,
            "status": "needs_review" if (
                coverage["missing_dates_count"] > 0 or coverage["days_missing_high"] > 0
                or coverage["days_missing_low"] > 0 or coverage["august_days_present"] != 31
            ) else "staged_needs_review",
            "raw_sha256": digest(Path(f"{stem}_raw.csv")),
            "events_sha256": digest(Path(f"{stem}_events.csv")),
            "daily_sha256": digest(Path(f"{stem}_daily.csv")),
            **coverage,
        }
        Path(f"{stem}_manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
        summary[year] = manifest["status"]
    return summary


def tide_phase_at(
    times: np.ndarray, types: np.ndarray, instant: pd.Timestamp, max_gap_minutes: float
) -> tuple[float, float]:
    """(cos, sin) of tide phase from the bracketing predicted events.

    theta = pi*f after a high (ebb), pi + pi*f after a low (flood), where f is the
    fraction of the interval elapsed. cos = +1 at high water, -1 at low water.
    """
    t = np.datetime64(instant)
    nxt = int(np.searchsorted(times, t, side="right"))
    if nxt == 0 or nxt >= len(times):
        raise EvaluationReportError(f"{instant}: no bracketing tide events (missing table)")
    prev = nxt - 1
    if types[prev] == types[nxt]:
        raise EvaluationReportError(f"{instant}: tide events do not alternate H/L (gap in table)")
    span = (times[nxt] - times[prev]) / np.timedelta64(1, "m")
    if span <= 0 or span > max_gap_minutes:
        raise EvaluationReportError(f"{instant}: bracketing tide events too far apart")
    f = float((t - times[prev]) / np.timedelta64(1, "m")) / float(span)
    theta = pi * f + (0.0 if types[prev] == "H" else pi)
    return cos(theta), sin(theta)


def _nearest_offset(times: np.ndarray, types: np.ndarray, kind: str, instant) -> float:
    t = np.datetime64(instant)
    sel = times[types == kind]
    if len(sel) == 0:
        raise EvaluationReportError(f"no {kind} tide events in table")
    offsets = (sel - t) / np.timedelta64(1, "m")
    return float(offsets[int(np.argmin(np.abs(offsets)))])


def build_astronomy_features(
    dates, events: pd.DataFrame, *,
    plan: dict,
    sunrise_fn: Callable[[str], pd.Timestamp] = sunrise_local_astoria,
) -> pd.DataFrame:
    """Sunrise-aligned tide features from dates and predictions only."""
    window = float(plan["astronomy"]["window_minutes"])
    boundary = float(plan["astronomy"]["boundary_minutes"])
    anchor = int(plan["astronomy"]["fixed_clock_anchor_minutes_local"])
    gap = float(plan["astronomy"]["max_bracketing_gap_minutes"])
    days = [str(d) for d in dates]
    if len(set(days)) != len(days):
        raise EvaluationReportError("Duplicate source catch date")
    if events is None or events.empty:
        raise EvaluationReportError("Missing tide table")
    evt = events.sort_values("datetime_local")
    times = evt.datetime_local.to_numpy(dtype="datetime64[ns]")
    types = evt.type.to_numpy()
    rows = []
    for day in days:
        ts = pd.Timestamp(day)
        if ts.year > 2026 or ts.year < MIN_YEAR:
            raise EvaluationReportError("Only 2014–2026 dates are allowed (no 2027 data)")
        sun = sunrise_fn(day)
        fixed = ts.normalize() + pd.Timedelta(minutes=anchor)
        c_s, s_s = tide_phase_at(times, types, sun, gap)
        c_f, s_f = tide_phase_at(times, types, fixed, gap)
        row = {"date": day,
               "sunrise_minutes": sun.hour * 60 + sun.minute + sun.second / 60,
               "tide_phase_cos_sunrise": c_s, "tide_phase_sin_sunrise": s_s,
               "tide_phase_cos_fixed": c_f, "tide_phase_sin_fixed": s_f}
        for kind, label in (("H", "high"), ("L", "low")):
            off = _nearest_offset(times, types, kind, sun)
            row[f"{label}_minutes_from_sunrise"] = off
            row[f"{label}_within_60m"] = int(abs(off) <= window)
            row[f"{label}_boundary_5m"] = bool(abs(abs(off) - window) <= boundary)
        if row["high_within_60m"] and row["low_within_60m"]:
            raise EvaluationReportError(f"{day}: impossible simultaneous high/low near sunrise")
        row["alignment"] = ("HIGH" if row["high_within_60m"]
                            else "LOW" if row["low_within_60m"] else "NEITHER")
        rows.append(row)
    return pd.DataFrame(rows)


def assert_eligible(frame: pd.DataFrame) -> None:
    """Rows must be audited, sampled, open-retention observations; one per date."""
    need = {"date", "year", "chinook_cpue", *CONTROL}
    if not need.issubset(frame) or frame.empty:
        raise EvaluationReportError("Missing audited Chinook source/date or tide fields")
    if frame.date.duplicated().any():
        raise EvaluationReportError("Duplicate source catch date")
    cpue = pd.to_numeric(frame.chinook_cpue, errors="coerce")
    if cpue.isna().any() or not np.isfinite(cpue).all() or (cpue < 0).any():
        raise EvaluationReportError("Closed, unsampled or missing Chinook days are not zero catch")
    if "chinook_reason" in frame and not frame.chinook_reason.eq(REASON_OBSERVED).all():
        raise EvaluationReportError("A non-observed (closed/unsampled/conflicting) day entered the sample")
    if "chinook_anglers" in frame and not (frame.chinook_anglers > 0).all():
        raise EvaluationReportError("Zero sampled anglers")
    if (pd.to_numeric(frame.year) > 2026).any():
        raise EvaluationReportError("2027+ outcomes are frozen and cannot be used")


def build_dataset(
    audited: pd.DataFrame, events: pd.DataFrame, plan: dict, *,
    sunrise_fn: Callable[[str], pd.Timestamp] = sunrise_local_astoria,
) -> pd.DataFrame:
    assert_eligible(audited)
    astro = build_astronomy_features(audited.date, events, plan=plan, sunrise_fn=sunrise_fn)
    data = audited.merge(astro, on="date", how="left", validate="one_to_one")
    if len(data) != len(audited):
        raise EvaluationReportError("A date was duplicated/dropped by the tide join")
    data["cos_sunrise_x_range"] = data.tide_phase_cos_sunrise * data.tide_range_ft
    data["sin_sunrise_x_range"] = data.tide_phase_sin_sunrise * data.tide_range_ft
    all_cols = sorted({c for cols in variant_columns(plan).values() for c in cols})
    if not np.isfinite(data[all_cols].to_numpy(dtype=float)).all():
        raise EvaluationReportError("Non-finite sunrise-tide feature")
    return data.sort_values("date").reset_index(drop=True)


# ---------------------------------------------------------------------------
# Forward-year evaluation
# ---------------------------------------------------------------------------
def evaluate_variants(data: pd.DataFrame, variants: dict[str, tuple[str, ...]]) -> pd.DataFrame:
    """Expanding whole-year folds; fit only on earlier years; same days for all variants."""
    if data.date.duplicated().any():
        raise EvaluationReportError("Duplicate source fishing dates")
    target = "chinook_cpue"
    rows = []
    for year, train_idx, test_idx in expanding_year_folds(
        data.year, min_train_years=MIN_TRAIN_YEARS
    ):
        if len(train_idx) < 15 or len(test_idx) < 3:
            continue
        train, test = data.iloc[train_idx], data.iloc[test_idx]
        if not (train.year.lt(year).all() and test.year.eq(year).all()):
            raise EvaluationReportError("Year-forward training leaked future fish")
        for name, cols in variants.items():
            model = make_models()["ridge"]
            model.fit(train[list(cols)], train[target])
            pred = np.maximum(0.0, model.predict(test[list(cols)]))
            for d, dom, rng_ft, align, boundary, truth, est in zip(
                test.date, test.august_day, test.tide_range_ft, test.alignment,
                test.boundary_any, test[target], pred,
            ):
                rows.append({
                    "date": d, "holdout_year": int(year), "variant": name,
                    "august_day": int(dom), "tide_range_ft": float(rng_ft),
                    "alignment": align, "boundary_any": bool(boundary),
                    "actual_cpue": float(truth), "predicted_cpue": float(est),
                    "abs_error": abs(float(truth) - float(est)),
                })
    daily = pd.DataFrame(rows)
    if daily.empty:
        raise EvaluationReportError("No eligible forward-year folds")
    return daily


def check_control_reproduction(daily: pd.DataFrame, archived: pd.DataFrame) -> int:
    """Control re-fit must equal the previously archived season_tides Ridge predictions."""
    base = daily.loc[daily.variant.eq("control")]
    saved = archived.loc[
        archived.species.eq("chinook") & archived.model.eq("ridge")
        & archived.feature_set.eq("season_tides")
    ]
    ref = base.merge(
        saved, on=["date", "holdout_year"], how="outer", validate="one_to_one",
        indicator=True, suffixes=("_new", "_old"),
    )
    if (len(ref) != len(base) or not ref._merge.eq("both").all()
            or not np.allclose(ref.actual_cpue_new, ref.actual_cpue_old, atol=1e-8, rtol=0)
            or not np.allclose(ref.predicted_cpue_new, ref.predicted_cpue_old, atol=1e-8, rtol=0)):
        raise EvaluationReportError(
            "Control Ridge re-fit does not match prior SHA-verified historical predictions"
        )
    return len(ref)


# ---------------------------------------------------------------------------
# Inference
# ---------------------------------------------------------------------------
def pooled_gain(base_err: np.ndarray, var_err: np.ndarray) -> float:
    """Relative MAE reduction versus the base; positive means the variant is better."""
    denom = float(np.sum(base_err))
    return float("nan") if denom <= 0 else 1.0 - float(np.sum(var_err)) / denom


def sign_flip_pvalue(deltas: np.ndarray) -> float:
    """Exact two-sided sign-flip test on paired year-level differences."""
    d = np.asarray(deltas, dtype=float)
    n = len(d)
    if n < 2 or n > 20:
        raise EvaluationReportError("Need 2-20 paired years for the exact sign-flip test")
    observed = abs(d.mean())
    signs = np.array(list(itertools.product((-1.0, 1.0), repeat=n)))
    flipped = np.abs((signs * d).mean(axis=1))
    return float(np.mean(flipped >= observed - 1e-12))


def holm(pvalues: list[float]) -> list[float]:
    order = np.argsort(pvalues)
    adjusted = np.empty(len(pvalues))
    running = 0.0
    for rank, idx in enumerate(order):
        running = max(running, (len(pvalues) - rank) * pvalues[idx])
        adjusted[idx] = min(1.0, running)
    return adjusted.tolist()


def _wide(daily: pd.DataFrame, a: str, b: str) -> pd.DataFrame:
    left = daily.loc[daily.variant.eq(a)].set_index("date")
    right = daily.loc[daily.variant.eq(b)].set_index("date")
    if not left.index.equals(right.index):
        raise EvaluationReportError("Variants are not scored on identical days")
    out = left[["holdout_year", "august_day", "tide_range_ft", "alignment",
                "boundary_any", "abs_error"]].rename(columns={"abs_error": "err_base"})
    out["err_var"] = right["abs_error"]
    return out.reset_index()


def bootstrap_draws(n_years: int, replicates: int, seed: int) -> np.ndarray:
    if replicates < 1000 or not isinstance(seed, int):
        raise EvaluationReportError("Use a reproducible seed and >= 1000 year resamples")
    return np.random.default_rng(seed).integers(0, n_years, size=(replicates, n_years))


def contrast_report(
    daily: pd.DataFrame, base: str, variant: str, plan: dict, draws: np.ndarray,
    *, tercile_edges: tuple[float, float],
) -> dict:
    wide = _wide(daily, base, variant)
    years = sorted(wide.holdout_year.unique())
    per_year = wide.groupby("holdout_year").agg(
        n=("err_base", "size"), sa=("err_base", "sum"), sv=("err_var", "sum"),
        mae_base=("err_base", "mean"), mae_var=("err_var", "mean"),
    ).loc[years]
    delta = (per_year.mae_base - per_year.mae_var).to_numpy()
    gain = pooled_gain(wide.err_base.to_numpy(), wide.err_var.to_numpy())
    sa, sv = per_year.sa.to_numpy(), per_year.sv.to_numpy()
    boots = 1.0 - sv[draws].sum(axis=1) / sa[draws].sum(axis=1)
    lo, hi = np.percentile(boots, [2.5, 97.5])
    rel_year = delta / per_year.mae_base.to_numpy()
    screen = screen_forward_year_ablation(
        pd.DataFrame({"source": "wdfw", "species": "chinook", "model": "ridge",
                      "holdout_year": years, "mae": per_year.mae_base.to_numpy(),
                      "test_rows": per_year.n.to_numpy()}),
        pd.DataFrame({"source": "wdfw", "species": "chinook", "model": "ridge",
                      "holdout_year": years, "mae": per_year.mae_var.to_numpy(),
                      "test_rows": per_year.n.to_numpy()}),
        min_holdout_years=4,
    )
    loyo = [pooled_gain(wide.err_base[wide.holdout_year != y].to_numpy(),
                        wide.err_var[wide.holdout_year != y].to_numpy()) for y in years]

    def sub(mask) -> float | None:
        if not mask.any():
            return None
        return pooled_gain(wide.err_base[mask].to_numpy(), wide.err_var[mask].to_numpy())

    half = len(years) // 2
    early, late = set(years[:half]), set(years[half:])
    lo_edge, hi_edge = tercile_edges
    robustness = {
        "august_days_1_15": sub(wide.august_day <= 15),
        "august_days_16_31": sub(wide.august_day > 15),
        "earlier_holdout_years": sub(wide.holdout_year.isin(early)),
        "later_holdout_years": sub(wide.holdout_year.isin(late)),
        "tide_range_low_tercile": sub(wide.tide_range_ft <= lo_edge),
        "tide_range_mid_tercile": sub((wide.tide_range_ft > lo_edge) & (wide.tide_range_ft <= hi_edge)),
        "tide_range_high_tercile": sub(wide.tide_range_ft > hi_edge),
        "no_boundary_days": sub(~wide.boundary_any),
    }
    return {
        "base": base, "variant": variant,
        "holdout_years": len(years), "test_days": int(len(wide)),
        "mae_base": float(wide.err_base.mean()), "mae_variant": float(wide.err_var.mean()),
        "rmse_base": float(np.sqrt(np.mean(np.square(
            daily.loc[daily.variant.eq(base)].set_index("date").loc[wide.date].eval(
                "actual_cpue - predicted_cpue"))))),
        "rmse_variant": float(np.sqrt(np.mean(np.square(
            daily.loc[daily.variant.eq(variant)].set_index("date").loc[wide.date].eval(
                "actual_cpue - predicted_cpue"))))),
        "pooled_relative_mae_gain": gain,
        "bootstrap_ci_low": float(lo), "bootstrap_ci_high": float(hi),
        "years_better": int((delta > 0).sum()),
        "year_mean_mae_diff": float(delta.mean()),
        "year_mae_diff_sd": float(delta.std(ddof=1)),
        "median_year_relative_gain": float(np.median(rel_year)),
        "sign_flip_p": sign_flip_pvalue(delta),
        "screen_passes": bool(screen["passes_exploratory_screen"]),
        "loyo_gain_min": float(min(loyo)), "loyo_gain_max": float(max(loyo)),
        "loyo_sign_stable": bool(all(g > 0 for g in loyo) or all(g <= 0 for g in loyo)),
        **{f"gain_{k}": v for k, v in robustness.items()},
    }


def supported(row: dict) -> bool:
    """Pre-registered decision rule; only meaningful for the primary contrasts."""
    halves = [row["gain_august_days_1_15"], row["gain_august_days_16_31"],
              row["gain_earlier_holdout_years"], row["gain_later_holdout_years"]]
    return bool(
        row.get("holm_p", 1.0) < 0.05
        and row["bootstrap_ci_low"] > 0
        and row["screen_passes"]
        and all(h is not None and h > 0 for h in halves)
    )


def descriptive_alignment(
    data: pd.DataFrame, daily: pd.DataFrame, draws_seed: int, replicates: int
) -> pd.DataFrame:
    """Aligned versus unaligned days: association only, never a skill claim."""
    rng = np.random.default_rng(draws_seed)
    out = []
    resid = daily.loc[daily.variant.eq("control")].assign(
        residual=lambda f: f.actual_cpue - f.predicted_cpue)
    for label, frame, col, years_key in (
        ("retained_cpue_all_years", data, "chinook_cpue", "year"),
        ("control_out_of_sample_residual", resid, "residual", "holdout_year"),
    ):
        years = sorted(frame[years_key].unique())
        by_year = {y: frame.loc[frame[years_key] == y] for y in years}
        stats = {}
        for cat in ("HIGH", "LOW", "NEITHER"):
            part = frame.loc[frame.alignment == cat, col]
            stats[cat] = (float(part.mean()) if len(part) else float("nan"), int(len(part)))
        draws = rng.integers(0, len(years), size=(replicates, len(years)))
        diffs = {"HIGH": [], "LOW": []}
        means = {c: [] for c in ("HIGH", "LOW", "NEITHER")}
        sums = {c: np.array([by_year[y].loc[by_year[y].alignment == c, col].sum() for y in years])
                for c in means}
        cnts = {c: np.array([(by_year[y].alignment == c).sum() for y in years]) for c in means}
        with np.errstate(invalid="ignore", divide="ignore"):
            boot = {c: sums[c][draws].sum(axis=1) / cnts[c][draws].sum(axis=1) for c in means}
        for cat in ("HIGH", "LOW"):
            d = boot[cat] - boot["NEITHER"]
            d = d[np.isfinite(d)]
            lo, hi = (np.percentile(d, [2.5, 97.5]) if len(d) else (np.nan, np.nan))
            out.append({
                "measure": label, "category": cat,
                "n_days": stats[cat][1], "mean": stats[cat][0],
                "neither_n_days": stats["NEITHER"][1], "neither_mean": stats["NEITHER"][0],
                "difference_vs_neither": stats[cat][0] - stats["NEITHER"][0],
                "difference_ci_low": float(lo), "difference_ci_high": float(hi),
                "note": "association, not predictive skill; year-cluster bootstrap",
            })
    return pd.DataFrame(out)


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------
def _attach_boundary(data: pd.DataFrame) -> pd.DataFrame:
    data = data.copy()
    data["boundary_any"] = data.high_boundary_5m | data.low_boundary_5m
    return data


def analyse(
    audited: pd.DataFrame, events: pd.DataFrame, archived: pd.DataFrame | None,
    plan: dict, *, hammond_events: pd.DataFrame | None,
) -> dict:
    variants = variant_columns(plan)
    inf = plan["inference"]
    data = _attach_boundary(build_dataset(audited, events, plan))
    sunrise_gap = assert_sunrise_agreement(data.date)
    daily = evaluate_variants(data, variants)
    reproduced = check_control_reproduction(daily, archived) if archived is not None else None
    years = sorted(daily.holdout_year.unique())
    draws = bootstrap_draws(len(years), inf["bootstrap_replicates"], inf["bootstrap_seed"])
    edges = tuple(float(x) for x in data.tide_range_ft.quantile([1 / 3, 2 / 3]))

    def run_pairs(table: pd.DataFrame, pairs) -> list[dict]:
        return [contrast_report(table, a, b, plan, draws, tercile_edges=edges) for a, b in pairs]

    primary = run_pairs(daily, plan["primary_contrasts"])
    adj = holm([r["sign_flip_p"] for r in primary])
    for row, p_adj in zip(primary, adj):
        row["holm_p"] = p_adj
        row["family"] = "primary"
        row["exploratory_supported"] = supported(row)
    secondary = run_pairs(daily, plan["secondary_contrasts"])
    for row in secondary:
        row["family"] = "secondary"

    sensitivity = []
    if hammond_events is not None:
        alt = _attach_boundary(build_dataset(audited, hammond_events, plan))
        alt_daily = evaluate_variants(alt, variants)
        for row in run_pairs(alt_daily, plan["primary_contrasts"]):
            row["family"] = "sensitivity_hammond_9439011"
            sensitivity.append(row)

    def noaa_sunrise(day: str) -> pd.Timestamp:
        minutes = sunrise_minutes_noaa(day)
        return pd.Timestamp(day) + pd.Timedelta(minutes=round(minutes))

    alt_sun = _attach_boundary(build_dataset(audited, events, plan, sunrise_fn=noaa_sunrise))
    flips = int(
        (alt_sun.high_within_60m.to_numpy() != data.high_within_60m.to_numpy()).sum()
        + (alt_sun.low_within_60m.to_numpy() != data.low_within_60m.to_numpy()).sum()
    )
    alt_sun_daily = evaluate_variants(alt_sun, variants)
    for row in run_pairs(alt_sun_daily, plan["primary_contrasts"]):
        row["family"] = "sensitivity_noaa_sunrise"
        sensitivity.append(row)

    descriptive = descriptive_alignment(
        data, daily, inf["bootstrap_seed"], inf["bootstrap_replicates"]
    )
    per_year = daily.groupby(["holdout_year", "variant"]).abs_error.mean().unstack().reset_index()
    qa = {
        "eligible_days": int(len(data)),
        "years": sorted(int(y) for y in data.year.unique()),
        "holdout_years": [int(y) for y in years],
        "scored_days": int(daily.loc[daily.variant.eq("control")].shape[0]),
        "alignment_counts_all_eligible_days": data.alignment.value_counts().to_dict(),
        "boundary_within_5_minutes_days": int(data.boundary_any.sum()),
        "sunrise_range_minutes": [float(data.sunrise_minutes.min()), float(data.sunrise_minutes.max())],
        "max_legacy_vs_noaa_sunrise_gap_minutes": float(sunrise_gap),
        "flag_disagreements_legacy_vs_noaa_sunrise": flips,
        "corr_sunrise_minutes_vs_august_day": float(np.corrcoef(
            data.sunrise_minutes, data.august_day)[0, 1]),
        "corr_fixed_phase_cos_vs_sunrise_phase_cos": float(np.corrcoef(
            data.tide_phase_cos_fixed, data.tide_phase_cos_sunrise)[0, 1]),
        "control_predictions_reproduced": reproduced,
        "tide_range_tercile_edges_ft": [float(e) for e in edges],
    }
    if hammond_events is not None:
        hd = _attach_boundary(build_dataset(audited, hammond_events, plan))
        qa["hammond_vs_astoria_flag_disagreements"] = int(
            (hd.high_within_60m.to_numpy() != data.high_within_60m.to_numpy()).sum()
            + (hd.low_within_60m.to_numpy() != data.low_within_60m.to_numpy()).sum())
    return {"data": data, "daily": daily, "primary": primary, "secondary": secondary,
            "sensitivity": sensitivity, "descriptive": descriptive,
            "per_year": per_year, "qa": qa}


PUBLIC_COLS = [
    "family", "base", "variant", "holdout_years", "test_days", "mae_base", "mae_variant",
    "pooled_relative_mae_gain", "bootstrap_ci_low", "bootstrap_ci_high", "years_better",
    "sign_flip_p", "holm_p", "screen_passes", "exploratory_supported",
]


def render_markdown(result: dict, plan: dict) -> str:
    def pct(x):
        return "n/a" if x is None or (isinstance(x, float) and np.isnan(x)) else f"{100 * x:+.2f}%"

    lines = ["| Contrast | Held-out days | MAE base → variant | Pooled MAE change* | 95% year-bootstrap CI | Years better | p (sign-flip) | Holm p | Supported? |",
             "|---|---|---|---|---|---|---|---|---|"]
    for row in result["primary"] + result["secondary"]:
        holm_p = f"{row['holm_p']:.3f}" if "holm_p" in row else "–"
        sup = ("yes" if row["exploratory_supported"] else "no") if row["family"] == "primary" else "–"
        lines.append(
            f"| {row['base']} → {row['variant']} | {row['test_days']} | "
            f"{row['mae_base']:.4f} → {row['mae_variant']:.4f} | {pct(row['pooled_relative_mae_gain'])} | "
            f"[{pct(row['bootstrap_ci_low'])}, {pct(row['bootstrap_ci_high'])}] | "
            f"{row['years_better']}/{row['holdout_years']} | {row['sign_flip_p']:.3f} | {holm_p} | {sup} |")
    lines.append("")
    lines.append("*Positive = lower error than the base (improvement). Negative = the variant is worse.")
    return "\n".join(lines) + "\n"


def run_local(
    model_views_dir: Path, quality_dir: Path, historical_dir: Path,
    tide_events_dir: Path, first_results_dir: Path, seasonal_dir: Path,
    output_dir: Path, *, hammond_dir: Path | None,
) -> dict:
    plan = load_plan()
    view, qa, hashes = load_audited_views(model_views_dir, quality_dir, historical_dir)
    _, archived, _, original_manifest, _ = load_seasonal_evaluation(first_results_dir, seasonal_dir)
    if original_manifest.get("inputs_sha256") != hashes:
        raise EvaluationReportError("Original model inputs differ from current audited source")
    audited, selection = select_audited_august(view, qa, "chinook")
    events, tide_provenance = load_station_events(tide_events_dir, ASTORIA)
    hammond_events, hammond_provenance = (None, None)
    if hammond_dir is not None:
        hammond_events, hammond_provenance = load_station_events(hammond_dir, HAMMOND)
    result = analyse(audited, events, archived, plan, hammond_events=hammond_events)
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    tables = {
        "predictions": result["daily"],
        "yearly_mae": result["per_year"],
        "contrasts": pd.DataFrame(result["primary"] + result["secondary"] + result["sensitivity"]),
        "descriptive_alignment": result["descriptive"],
        "features": result["data"][[
            "date", "year", "august_day", "alignment", "sunrise_minutes",
            "high_minutes_from_sunrise", "low_minutes_from_sunrise",
            "high_within_60m", "low_within_60m", "boundary_any",
            "tide_phase_cos_sunrise", "tide_phase_sin_sunrise",
            "tide_phase_cos_fixed", "tide_phase_sin_fixed"]],
    }
    files = {}
    for name, table in tables.items():
        files[name] = out / f"tide_sunrise_{name}.csv"
        table.to_csv(files[name], index=False)
    markdown = render_markdown(result, plan)
    (out / "tide_sunrise_result_table.md").write_text(markdown)
    manifest = {
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "status": "retrospective_tide_sunrise_research_only",
        "issue": plan["issue"], "plan_id": plan["plan_id"],
        "plan_json_sha256": digest(PLAN_PATH),
        "plan_doc_sha256": digest(PLAN_DOC) if PLAN_DOC.is_file() else None,
        "module_sha256": digest(Path(__file__)),
        "source": "wdfw_retained_chinook_cpue",
        "original_source_sha256": hashes,
        "selection": selection,
        "tide_station": ASTORIA,
        "tide_events_provenance": tide_provenance,
        "sensitivity_station": HAMMOND if hammond_dir is not None else None,
        "sensitivity_events_provenance": hammond_provenance,
        "qa": {k: v for k, v in result["qa"].items()},
        "primary_decisions": {r["variant"]: bool(r["exploratory_supported"]) for r in result["primary"]},
        "output_sha256": {k: digest(p) for k, p in files.items()},
        "source_data_approved_for_modeling": False,
        "automated_training_approved": False,
        "deployment_approved": False,
        "2027_outcomes_used": False,
        "frozen_2027_protocol_changed": False,
        "model_serialized": False,
        "warning": (
            "Retrospective and exploratory. Eleven held-out years, repeatedly examined "
            "seasons, tide predictions regenerated today (not original issue vintages) "
            "and an upriver tide station. Not an independent validation, not a public "
            "accuracy claim, and no model or forecast is produced or changed."
        ),
    }
    (out / "tide_sunrise_manifest.json").write_text(json.dumps(manifest, indent=2, default=str) + "\n")
    result["manifest"] = manifest
    result["markdown"] = markdown
    return result


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--model-views-dir", type=Path, default=Path("artifacts/model_views"))
    p.add_argument("--quality-dir", type=Path, default=Path("artifacts/quality_audit"))
    p.add_argument("--historical-dir", type=Path, default=Path("artifacts/historical"))
    p.add_argument("--tide-events-dir", type=Path, default=Path("artifacts/tides_historical"))
    p.add_argument("--hammond-dir", type=Path, default=Path("artifacts/tides_hammond_sensitivity"))
    p.add_argument("--first-results-dir", type=Path, default=Path("outputs/first_historical_comparison"))
    p.add_argument("--seasonal-dir", type=Path, default=Path("outputs/seasonal_baseline_comparison"))
    p.add_argument("--output-dir", type=Path, default=Path("outputs/tide_sunrise_retrospective"))
    p.add_argument("--fetch-sensitivity-station", action="store_true",
                   help="Download and hash NOAA Hammond predicted hi/lo events (sensitivity only)")
    p.add_argument("--no-station-sensitivity", action="store_true",
                   help="Skip the Hammond sensitivity analysis (recorded as skipped)")
    args = p.parse_args(argv)
    if args.fetch_sensitivity_station:
        print("Hammond archive:", fetch_sensitivity_station(args.hammond_dir))
    result = run_local(
        args.model_views_dir, args.quality_dir, args.historical_dir,
        args.tide_events_dir, args.first_results_dir, args.seasonal_dir,
        args.output_dir,
        hammond_dir=None if args.no_station_sensitivity else args.hammond_dir,
    )
    print("CHROME AI — TIDE × SUNRISE RETROSPECTIVE (issue #14); research only")
    print(result["markdown"])
    print("QA:", json.dumps(result["qa"], indent=2, default=str))
    print("No 2027 outcome used; frozen protocol untouched; no model saved.")
    print("Saved:", args.output_dir)


if __name__ == "__main__":
    main()
