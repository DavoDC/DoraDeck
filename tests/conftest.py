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


@pytest.fixture(autouse=True)
def instant_refusal_on_port_1(monkeypatch):
    """Port 1 is the tests' 'nothing listens here'; Windows takes about 2 s per refused connect, so refuse at once."""
    import socket
    real = socket.create_connection

    def create(address, *a, **k):
        if address[1] == 1:
            raise ConnectionRefusedError(10061, "refused (test shortcut)")
        return real(address, *a, **k)
    monkeypatch.setattr(socket, "create_connection", create)
