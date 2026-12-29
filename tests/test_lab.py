from datetime import UTC, datetime

import pytest

from ocs_scheduler.astronomy.pointing import radec_to_altaz
from ocs_scheduler.lab.motion import axis, choose, delta, point, project, sky, sky_grid, travel
from ocs_scheduler.lab.store import alerts, event
from ocs_scheduler.lab.web import tail


def test_mount():
    assert axis(2, 5, 2) == 2
    assert axis(100, 5, 2) == 22.5
    assert delta(355, 5) == 10 and delta(5, 355) == -10
    assert travel(-100, 11.25, 5, 2) == -50
    assert travel(100, 100, 5, 2) == 100


def test_grid(site):
    dt = datetime(2026, 12, 14, 14, 0, tzinfo=UTC)
    grid = sky_grid(site, dt.timestamp(), 300)
    a, h = point(sky(grid, 0), {"ra": 10.6847, "dec": 41.2688})
    expected = radec_to_altaz(10.6847, 41.2688, site.lon, site.lat, dt, elevation=site.elevation_m)
    assert (a, h) == pytest.approx(expected, abs=0.03)


def test_tied_priority_and_urgent_short_circuit():
    # Identity basis. All three targets are above the horizon.
    cfg = {
        "sky": [[1, 0, 0, 0, 1, 0, 0, 0, 1, 0, -30, 180, 0]] * 80,
        "readout": 4,
        "urgency": 600,
        "policy": "priority",
        "duration": 3600,
        "sun": -12,
        "maxAlt": 85,
    }
    first = {
        "id": "A",
        "level": "normal",
        "ra": 120,
        "dec": 45,
        "start": 0,
        "end": 3500,
        "nframes": 2,
        "exptime": 30,
        "cloud": 90,
        "minAlt": 30,
        "air": 2,
        "moon": 0,
        "priority": 1,
        "limit": 2500,
    }
    near = first | {"id": "B", "ra": 15}
    tasks = [first, near]
    pick, rows, _ = choose(cfg, tasks, 0, [0, 45])
    assert pick == near and rows["B"]["slew"] < rows["A"]["slew"]
    urgent = first | {"level": "L0", "id": "C"}
    pick, rows, _ = choose(cfg, tasks + [urgent], 0, [0, 45])
    assert pick == urgent and list(rows) == ["C"]
    assert choose(cfg, tasks + [urgent | {"dec": -45}], 0, [0, 45])[0] == near
    predicted = project(cfg, tasks, 0, [0, 45])
    assert predicted[0]["end"] <= predicted[1]["start"]
    assert len(tasks) == 2


def test_events_and_seed(tmp_path):
    assert alerts({"rates": [0] * 3, "seed": 1, "duration": 3600}) == []
    cfg = {"rates": [1, 2, 3], "seed": 11, "duration": 36000}
    assert alerts(cfg) == alerts(cfg)
    event(tmp_path, 0, "start")
    data, index = tail(tmp_path, 0)
    assert data[0]["kind"] == "start"
    event(tmp_path, 10, "end")
    assert tail(tmp_path, index)[0] == [{"kind": "end", "t": 10}]
