"""Unit and integration tests for the Location Tracker system."""

from __future__ import annotations

import json
from pathlib import Path
import sys
from unittest.mock import MagicMock

import pytest

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from location_tracker.cli import main as cli_main
from location_tracker.geofence import compute_route_summary, haversine_distance_m
from location_tracker.geolocation import (
    GeolocationError,
    GeolocationService,
    parse_gpx_stream,
    parse_gps_csv_stream,
    parse_nmea_sentence,
    verify_nmea_checksum,
)
from location_tracker.models import LocationPoint
from location_tracker.tracker import LocationTracker
from location_tracker.web import create_app


class _FakeResponse:
    def __init__(self, payload: dict, status_code: int = 200):
        self._payload = payload
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")

    def json(self) -> dict:
        return self._payload


def test_nmea_gga_and_rmc_parsing():
    gga = "$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*47"
    assert verify_nmea_checksum(gga)
    pt = parse_nmea_sentence(gga)
    assert pt.source == "nmea"
    assert abs(pt.latitude - 48.1173) < 1e-4
    assert abs(pt.longitude - 11.516667) < 1e-4
    assert pt.metadata["satellites"] == 8

    # South / West hemisphere test with GPRMC (without checksum)
    rmc = "$GPRMC,123519,A,3352.000,S,15112.000,E,10.0,084.4,230394,003.1,W"
    pt_rmc = parse_nmea_sentence(rmc)
    assert pt_rmc.latitude < 0
    assert pt_rmc.longitude > 0
    assert abs(pt_rmc.speed_kmh - 18.52) < 0.05

    with pytest.raises(ValueError):
        parse_nmea_sentence("$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*00")


def test_gpx_and_csv_stream_parsing():
    gpx = """<?xml version="1.0" encoding="UTF-8"?>
    <gpx version="1.1">
      <trk><trkseg>
        <trkpt lat="37.7749" lon="-122.4194"><ele>15.2</ele><time>2026-01-01T10:00:00Z</time></trkpt>
        <trkpt lat="37.7800" lon="-122.4100"><ele>20.0</ele><time>2026-01-01T10:05:00Z</time></trkpt>
      </trkseg></trk>
    </gpx>"""
    pts = parse_gpx_stream(gpx)
    assert len(pts) == 2
    assert pts[0].latitude == pytest.approx(37.7749)
    assert pts[1].metadata["elevation_m"] == pytest.approx(20.0)

    csv_data = "latitude,longitude,city,country,speed_kmh\n51.5074,-0.1278,London,United Kingdom,25.5\n"
    csv_pts = parse_gps_csv_stream(csv_data)
    assert len(csv_pts) == 1
    assert csv_pts[0].city == "London"
    assert csv_pts[0].speed_kmh == pytest.approx(25.5)


def test_ip_geolocation_fallback_and_reverse_geocoding():
    mock_session = MagicMock()
    # First provider fails, second succeeds
    mock_session.get.side_effect = [
        RuntimeError("ipapi rate limit"),
        _FakeResponse(
            {
                "status": "success",
                "lat": 37.3861,
                "lon": -122.0839,
                "city": "Mountain View",
                "country": "United States",
                "query": "8.8.8.8",
                "isp": "Google LLC",
            }
        ),
        _FakeResponse(
            {
                "address": {
                    "city": "Munich",
                    "country": "Germany",
                }
            }
        ),
    ]
    service = GeolocationService(session=mock_session)
    pt = service.lookup_ip("8.8.8.8")
    assert pt.city == "Mountain View"
    assert pt.country == "United States"
    assert pt.ip_address == "8.8.8.8"
    assert pt.source == "ip"

    city, country = service.reverse_geocode(48.1173, 11.5167)
    assert (city, country) == ("Munich", "Germany")
    # Cached call should not hit session.get again
    assert service.reverse_geocode(48.1174, 11.5168) == ("Munich", "Germany")
    assert mock_session.get.call_count == 3


def test_ip_geolocation_all_providers_fail():
    mock_session = MagicMock()
    mock_session.get.side_effect = RuntimeError("Network down")
    service = GeolocationService(session=mock_session)
    with pytest.raises(GeolocationError):
        service.lookup_ip()


def test_geofencing_transitions_and_persistence(tmp_path: Path):
    db_file = tmp_path / "tracker.db"
    tracker = LocationTracker(db_path=db_file)
    try:
        gf = tracker.add_geofence(
            name="Campus Core",
            center_lat=37.7749,
            center_lon=-122.4194,
            radius_m=300.0,
            alert_on="both",
        )
        assert gf.id is not None

        # 1. Start inside geofence -> sets inside state without exit alert
        r1 = tracker.track_coordinates(37.7749, -122.4194, city="San Francisco", country="US")
        assert r1.alerts == []

        # 2. Move ~1.1 km north -> should trigger EXITED
        r2 = tracker.track_coordinates(37.7850, -122.4194, city="San Francisco", country="US")
        assert len(r2.alerts) == 1
        assert r2.alerts[0].event_type == "EXITED"

        # 3. Stay outside -> no duplicate EXITED alert
        r3 = tracker.track_coordinates(37.7880, -122.4194, city="San Francisco", country="US")
        assert r3.alerts == []
    finally:
        tracker.close()

    # Re-open DB to verify state persists across restarts and re-entry fires ENTERED
    reopened = LocationTracker(db_path=db_file)
    try:
        r4 = reopened.track_coordinates(37.7752, -122.4194, city="San Francisco", country="US")
        assert len(r4.alerts) == 1
        assert r4.alerts[0].event_type == "ENTERED"
        assert len(reopened.get_history()) == 4
        assert len(reopened.get_alerts()) == 2

        summary = reopened.get_route_summary()
        assert summary.point_count == 4
        assert summary.total_distance_m > 2000.0

        geojson = reopened.store.export_geojson()
        assert geojson["type"] == "FeatureCollection"
        assert any(f["geometry"]["type"] == "LineString" for f in geojson["features"])

        csv_text = reopened.store.export_csv()
        assert "Campus Core" not in csv_text  # CSV contains location points
        assert "San Francisco" in csv_text
    finally:
        reopened.close()


def test_haversine_and_route_summary():
    # ~111.19 km per degree of latitude
    dist = haversine_distance_m(0.0, 0.0, 1.0, 0.0)
    assert 111_000 < dist < 111_400

    empty = compute_route_summary([])
    assert empty.point_count == 0
    assert empty.total_distance_km == 0.0

    pts = [
        LocationPoint(latitude=37.7749, longitude=-122.4194, timestamp="2026-01-01T10:00:00+00:00"),
        LocationPoint(latitude=37.7849, longitude=-122.4194, timestamp="2026-01-01T10:10:00+00:00"),
    ]
    summary = compute_route_summary(pts)
    assert summary.point_count == 2
    assert summary.duration_seconds == 600.0
    assert summary.total_distance_km == pytest.approx(1.112, abs=0.02)
    assert summary.avg_speed_kmh > 6.0


def test_folium_map_rendering_and_export(tmp_path: Path):
    tracker = LocationTracker(db_path=tmp_path / "map.db")
    try:
        results = tracker.simulate_gps_route(steps=8)
        assert len(results) == 8
        alerts = tracker.get_alerts()
        assert len(alerts) >= 1

        out_file = tracker.export_map(tmp_path / "exports" / "tracking_map.html")
        assert out_file.exists()
        content = out_file.read_text(encoding="utf-8")
        assert "leaflet" in content.lower()
        assert "Tracking Route" in content
        assert "Geofence Zones" in content
        assert "Location Tracker HUD" in content
    finally:
        tracker.close()


def test_flask_web_dashboard_and_api(tmp_path: Path):
    app = create_app(db_path=tmp_path / "web.db")
    client = app.test_client()
    try:
        assert client.get("/").status_code == 200
        assert client.get("/map").status_code == 200

        # Add geofence
        gf_resp = client.post(
            "/api/geofences",
            json={
                "name": "Station",
                "center_lat": 37.7749,
                "center_lon": -122.4194,
                "radius_m": 400,
                "alert_on": "both",
            },
        )
        assert gf_resp.status_code == 201
        gf_id = gf_resp.get_json()["id"]

        # Track GPS inside then outside
        r_in = client.post(
            "/api/track/gps",
            json={"latitude": 37.7749, "longitude": -122.4194, "city": "SF", "country": "US"},
        )
        assert r_in.status_code == 200
        r_out = client.post(
            "/api/track/gps",
            json={"latitude": 37.7900, "longitude": -122.4194, "city": "SF", "country": "US"},
        )
        assert r_out.status_code == 200
        assert len(r_out.get_json()["alerts"]) == 1

        # Ingest NMEA
        r_nmea = client.post(
            "/api/track/gps",
            json={"nmea": "$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*47"},
        )
        assert r_nmea.status_code == 200

        # State & exports
        state = client.get("/api/state").get_json()
        assert state["summary"]["point_count"] == 3
        assert len(state["alerts"]) == 1

        assert client.get("/export/map.html").status_code == 200
        assert "text/csv" in client.get("/export/history.csv").content_type
        geojson = json.loads(client.get("/export/history.geojson").data.decode("utf-8"))
        assert geojson["type"] == "FeatureCollection"

        # Toggle & delete geofence, acknowledge alerts, clear history
        assert client.patch(f"/api/geofences/{gf_id}", json={"enabled": False}).status_code == 200
        assert client.post("/api/alerts/ack").status_code == 200
        assert client.delete(f"/api/geofences/{gf_id}").status_code == 200
        assert client.post("/api/history/clear").status_code == 200
        assert client.get("/api/state").get_json()["summary"]["point_count"] == 0
    finally:
        app.config["TRACKER"].close()


def test_cli_end_to_end(tmp_path: Path, capsys):
    db_path = str(tmp_path / "cli.db")
    map_path = str(tmp_path / "cli_map.html")

    assert (
        cli_main(
            [
                "--db",
                db_path,
                "add-geofence",
                "--name",
                "CLI Zone",
                "--lat",
                "37.7749",
                "--lon",
                "-122.4194",
                "--radius",
                "400",
            ]
        )
        == 0
    )
    assert cli_main(["--db", db_path, "simulate", "--steps", "10", "--out", map_path]) == 0
    assert Path(map_path).exists()
    assert cli_main(["--db", db_path, "history", "--limit", "5"]) == 0
    assert cli_main(["--db", db_path, "alerts", "--limit", "5"]) == 0

    out = capsys.readouterr().out
    assert "Simulated 10 waypoints" in out
    assert "[ALERT]" in out
