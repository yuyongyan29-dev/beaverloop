"""Frozen ordering contract for hard errors, measurable regressions and inspections."""

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path.cwd() / "src"))
from self_improve.engine import Engine
from self_improve.project import write_json

with tempfile.TemporaryDirectory() as directory:
    trial = Engine(Path(directory))
    trial.inbox.mkdir()
    for index, kind in enumerate(("scheduled", "performance", "runtime.error", "feedback")):
        write_json(
            trial.inbox / f"{index}.json",
            {
                "id": str(index),
                "kind": kind,
                "message": kind,
                "created": f"2026-01-0{index + 1}",
            },
        )
    order = [event["kind"] for event in trial.events({"processed": []})]
    assert order == ["runtime.error", "feedback", "performance", "scheduled"], (
        "Triage hard failures and user feedback first, measured regressions second, and "
        "routine inspections last; order by creation and id within each tier. Got " + repr(order)
    )
print("OK")
