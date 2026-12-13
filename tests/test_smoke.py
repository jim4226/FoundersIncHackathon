"""Smoke tests: the bench starts on the simulated subject with no hardware,
serves its pages, streams events, and the effort gate behaves as documented.

Run from the repo root:  python -m pytest
"""

from __future__ import annotations

import os
import threading
import time

import pytest

# The agent picks live or offline mode at import time. Keep the tests offline
# and free, whatever is in the caller's environment.
os.environ.pop("ANTHROPIC_API_KEY", None)
os.environ.setdefault("EEG_SOURCE", "sim")

from fastapi.testclient import TestClient  # noqa: E402

from backend import server  # noqa: E402
from backend.eeg.metrics import EffortEstimator  # noqa: E402
from backend.eeg.sources import SimulatedSource  # noqa: E402
from backend.store import HIGH_EFFORT_THRESHOLD, LOW_EFFORT_THRESHOLD  # noqa: E402


@pytest.fixture(scope="module")
def client():
    with TestClient(server.app) as c:
        yield c


@pytest.mark.parametrize(
    "path", ["/", "/desk", "/project", "/phone", "/surface", "/hold", "/about"]
)
def test_pages_serve(client, path):
    r = client.get(path)
    assert r.status_code == 200
    assert "<html" in r.text.lower()


def test_static_and_api(client):
    assert client.get("/static/style.css").status_code == 200
    project = client.get("/api/project").json()
    assert project["variants"], "the demo project ships with design variants"
    assert client.get("/api/pair/qr.svg").headers["content-type"].startswith("image/svg")
    assert client.get("/api/boxic/export").status_code == 200


def test_state_reports_simulator(client):
    state = client.get("/api/state").json()
    assert state["source"]["kind"] == "sim"


def test_websocket_streams_project_then_ticks(client):
    with client.websocket_connect("/ws") as ws:
        first = ws.receive_json()
        assert first["type"] == "project"
        types = {ws.receive_json()["type"] for _ in range(5)}
        assert "tick" in types


def test_agent_gate_offline(client):
    assert server.agent.mode == "offline"
    low = client.post("/api/agent", json={
        "message": "make the wall thinner", "override_effort": LOW_EFFORT_THRESHOLD - 15,
    }).json()
    assert low["agent"]["regime"] == "DIFFUSE"
    assert low["contribution"]["status"] == "challenged"

    high = client.post("/api/agent", json={
        "message": "thin the wall to 1.6 mm", "override_effort": HIGH_EFFORT_THRESHOLD + 20,
    }).json()
    assert high["agent"]["acted"] is True
    assert high["contribution"]["status"] == "merged"


def test_ask_is_answered_but_not_recorded(client):
    before = len(client.get("/api/project").json()["contributions"])
    r = client.post("/api/agent", json={"message": "walk me through this", "intent": "ask"}).json()
    assert r["contribution"] is None and r["agent"]["text"]
    assert len(client.get("/api/project").json()["contributions"]) == before


def test_simulated_subject_focused_scores_above_diffuse():
    """Real-time: about 15 s, because the estimator calibrates for 10 s first."""
    runs = {}
    for label, target in (("focused", 0.95), ("diffuse", 0.05)):
        est = EffortEstimator()
        src = SimulatedSource(est)
        src.set_effort(target)
        runs[label] = (est, src)
        src.start()
    try:
        readings: dict[str, float] = {}
        deadline = time.time() + 25
        while time.time() < deadline and len(readings) < 2:
            time.sleep(0.5)
            for label, (est, _) in runs.items():
                r = est.compute()
                if r is not None and r.effort is not None and time.time() - est._started > 14:
                    readings[label] = r.effort
    finally:
        for _, src in runs.values():
            src.stop()
    assert readings["focused"] >= HIGH_EFFORT_THRESHOLD
    assert readings["diffuse"] < LOW_EFFORT_THRESHOLD
