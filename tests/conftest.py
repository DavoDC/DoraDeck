"""Every test runs against the synthetic example plan, never the owner's real config/plan.json."""
from pathlib import Path

import pytest

import dreame_sched as ds

EXAMPLE = Path(__file__).parent.parent / "config" / "plan.example.json"


@pytest.fixture(autouse=True)
def synthetic_plan(monkeypatch):
    base, extras = ds.load_plan(EXAMPLE)
    monkeypatch.setattr(ds, "BASE_ROOMS", base)
    monkeypatch.setattr(ds, "WEEK_EXTRAS", extras)
    import planner
    monkeypatch.setattr(planner, "PLANNER_FILE", planner.EXAMPLE_FILE)   # never the owner's real planner.json
