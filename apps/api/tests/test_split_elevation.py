from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from conftest import HarnessFactory


def _gpx(elevation: float | None) -> bytes:
    """Build a short timed GPX track with a constant elevation, or none when None."""
    t0 = datetime(2001, 1, 1, 8, 0, tzinfo=UTC)
    pts = []
    for idx in range(5):
        ts = (t0 + timedelta(minutes=idx)).isoformat().replace("+00:00", "Z")
        ele = "" if elevation is None else f"<ele>{elevation:.1f}</ele>"
        pts.append(
            f'<trkpt lat="{0.1 + idx * 0.002:.4f}" lon="{0.2 + idx * 0.002:.4f}">'
            f"{ele}<time>{ts}</time></trkpt>"
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<gpx version="1.1" creator="pytest" xmlns="http://www.topografix.com/GPX/1/1">'
        f"<trk><name>t</name><trkseg>{''.join(pts)}</trkseg></trk></gpx>"
    ).encode()


def _highlight_splits(make_harness: HarnessFactory, elevation: float | None) -> list[dict]:  # type: ignore[type-arg]
    h = make_harness()
    h.create_user("alice@example.com")
    client, csrf = h.login_client("alice@example.com")
    project_id = client.post(
        "/api/v1/projects", json={"title": "Splits"}, headers={"X-CSRF-Token": csrf}
    ).json()["id"]
    client.post(
        f"/api/v1/projects/{project_id}/gpx",
        files={"file": ("a.gpx", _gpx(elevation), "application/gpx+xml")},
        headers={"X-CSRF-Token": csrf},
    )
    resp = client.get(f"/api/v1/projects/{project_id}/analytics/highlights")
    assert resp.status_code == 200, resp.text
    return resp.json()["splits"]  # type: ignore[no-any-return]


def test_highlights_report_null_split_elevation_for_track_without_elevation(
    make_harness: HarnessFactory,
) -> None:
    splits = _highlight_splits(make_harness, None)
    assert len(splits) >= 1
    for sp in splits:
        assert sp["elevation_gain_m"] is None
        assert sp["elevation_loss_m"] is None


def test_highlights_report_zero_split_elevation_for_flat_track_with_elevation(
    make_harness: HarnessFactory,
) -> None:
    splits = _highlight_splits(make_harness, 120.0)
    assert len(splits) >= 1
    for sp in splits:
        assert sp["elevation_gain_m"] == 0.0
        assert sp["elevation_loss_m"] == 0.0
