"""Regenerates docs/ops/examples/*.json (SYNTHETIC fixtures: artificial ledger, artificial numbers; origin = synthetic_fixture).

    PYTHONPATH=.. python tests/make_ops_example.py   (from the repo root: PYTHONPATH=.:tests python tests/make_ops_example.py)

The private frontend's contract tests validate these files with its own zod schema, so a change to the snapshot format that is not
mirrored in the frontend fails there. Never run this against a real ledger and never commit a real snapshot.
"""
from __future__ import annotations

import argparse
from datetime import date, datetime, timezone
import json
from pathlib import Path
import tempfile

from chrome_ai import ops_snapshot as ops
from shadow_ledger_world import World
from test_ops_snapshot import write_outputs

UTC = timezone.utc
NOW = datetime(2027, 8, 12, 15, 0, tzinfo=UTC)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=Path(__file__).resolve().parent.parent / "docs/ops/examples")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        (tmp / "w").mkdir()
        world = World(tmp / "w")
        world.capture(datetime(2027, 8, 10, 14, tzinfo=UTC), {1: (10, 2), 2: (10, 3), 3: (10, 1)})
        world.capture(datetime(2027, 8, 11, 14, tzinfo=UTC), {1: (10, 2), 2: (10, 3), 3: (10, 1), 4: (10, 2)})
        world.store_evaluation()
        outputs = write_outputs(tmp / "o")
        full = ops.build_snapshot(now=NOW, as_of=date(2027, 8, 12), ledger=world.snapshot, outputs_dir=outputs, model_sha=world.model_sha,
                                  origin="synthetic_fixture")
        # a degraded day: one missed issuance (2027-08-09) and a WDFW page that has been failing for three captures
        (tmp / "d").mkdir()
        degraded_world = World(tmp / "d", skip=(date(2027, 8, 9),))
        degraded_world.capture(datetime(2027, 8, 3, 14, tzinfo=UTC), {1: (10, 2), 2: (10, 3), 3: (10, 1), 4: (10, 2)})
        for day in (4, 5, 6):
            degraded_world.capture_raw(datetime(2027, 8, day, 14, tzinfo=UTC), b"<html>maintenance</html>", stage=False)
        degraded = ops.build_snapshot(now=NOW, as_of=date(2027, 8, 12), ledger=degraded_world.snapshot, outputs_dir=outputs,
                                      model_sha=degraded_world.model_sha, origin="synthetic_fixture")
        empty = ops.build_snapshot(now=NOW, as_of=date(2027, 8, 12), ledger=None, outputs_dir=None, origin="synthetic_fixture")
    for name, doc in (("synthetic_full_ledger.json", full), ("synthetic_degraded_ledger.json", degraded), ("synthetic_no_ledger.json", empty)):
        assert ops.validate_snapshot(doc) == []
        (args.out / name).write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n")
        print(name, doc["content_sha256"][:12], doc["forecasts"]["state"])


if __name__ == "__main__":
    main()
