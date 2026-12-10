"""Flask web dashboard and REST API for the Location Tracker system."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from flask import Flask, Response, jsonify, render_template, request

from .geolocation import GeolocationError
from .tracker import LocationTracker


def create_app(db_path: str | Path = "data/location_tracker.db") -> Flask:
    """Create and configure the Flask web application."""
    app = Flask(__name__, template_folder="templates")
    tracker = LocationTracker(db_path=db_path)
    app.config["TRACKER"] = tracker

    @app.get("/")
    def index() -> str:
        return render_template("index.html")

    @app.get("/map")
    def map_view() -> Response:
        tiles = request.args.get("tiles", "OpenStreetMap")
        animate = request.args.get("animate", "true").lower() != "false"
        html = tracker.render_map(default_tiles=tiles, animate_route=animate)
        return Response(html, mimetype="text/html")

    @app.get("/api/state")
    def api_state() -> Response:
        return jsonify(tracker.get_dashboard_state())

    @app.post("/api/track/ip")
    def api_track_ip() -> tuple[Response, int] | Response:
        payload: dict[str, Any] = request.get_json(silent=True) or {}
        ip_addr = (payload.get("ip_address") or "").strip() or None
        try:
            result = tracker.track_ip(ip_address=ip_addr)
        except GeolocationError as exc:
            return jsonify({"error": str(exc)}), 502
        except ValueError as exc:
            return jsonify({"error": str(exc)}), 400
        return jsonify(
            {
                "location": result.location.to_dict(),
                "alerts": [a.to_dict() for a in result.alerts],
            }
        )

    @app.post("/api/track/gps")
    def api_track_gps() -> tuple[Response, int] | Response:
        payload: dict[str, Any] = request.get_json(silent=True) or {}
        nmea = (payload.get("nmea") or "").strip()
        try:
            if nmea:
                resolve_city = bool(payload.get("resolve_city", False))
                result = tracker.ingest_nmea(nmea, resolve_city=resolve_city)
                return jsonify(
                    {
                        "location": result.location.to_dict(),
                        "alerts": [a.to_dict() for a in result.alerts],
                    }
                )

            lat = float(payload["latitude"])
            lon = float(payload["longitude"])
            speed = (
                float(payload["speed_kmh"])
                if payload.get("speed_kmh") not in (None, "")
                else None
            )
            accuracy = (
                float(payload["accuracy_m"])
                if payload.get("accuracy_m") not in (None, "")
                else None
            )
            resolve_city = bool(payload.get("resolve_city", False))
            result = tracker.track_coordinates(
                latitude=lat,
                longitude=lon,
                city=(payload.get("city") or "Unknown").strip(),
                country=(payload.get("country") or "Unknown").strip(),
                source=(payload.get("source") or "gps").strip(),
                speed_kmh=speed,
                accuracy_m=accuracy,
                resolve_city=resolve_city,
            )
            return jsonify(
                {
                    "location": result.location.to_dict(),
                    "alerts": [a.to_dict() for a in result.alerts],
                }
            )
        except (KeyError, TypeError, ValueError) as exc:
            return jsonify({"error": f"Invalid GPS payload: {exc}"}), 400

    @app.post("/api/track/stream")
    def api_track_stream() -> tuple[Response, int] | Response:
        payload: dict[str, Any] = request.get_json(silent=True) or {}
        fmt = (payload.get("format") or "lines").lower()
        content = payload.get("content") or ""
        resolve_city = bool(payload.get("resolve_city", False))
        try:
            if fmt == "gpx":
                results = tracker.ingest_gpx(content, resolve_city=resolve_city)
            elif fmt == "csv":
                results = tracker.ingest_csv(content, resolve_city=resolve_city)
            else:
                results = tracker.ingest_gps_stream(
                    content.splitlines(), resolve_city=resolve_city
                )
        except Exception as exc:  # noqa: BLE001
            return jsonify({"error": f"Failed to parse GPS stream: {exc}"}), 400

        return jsonify(
            {
                "ingested_count": len(results),
                "alerts": [a.to_dict() for r in results for a in r.alerts],
            }
        )

    @app.post("/api/simulate")
    def api_simulate() -> tuple[Response, int] | Response:
        payload: dict[str, Any] = request.get_json(silent=True) or {}
        try:
            steps = int(payload.get("steps", 12))
            lat = (
                float(payload["center_lat"])
                if payload.get("center_lat") not in (None, "")
                else None
            )
            lon = (
                float(payload["center_lon"])
                if payload.get("center_lon") not in (None, "")
                else None
            )
        except (TypeError, ValueError) as exc:
            return jsonify({"error": f"Invalid simulation parameters: {exc}"}), 400

        results = tracker.simulate_gps_route(
            center_lat=lat,
            center_lon=lon,
            steps=max(3, min(steps, 60)),
        )
        alerts = [a.to_dict() for r in results for a in r.alerts]
        return jsonify({"ingested_count": len(results), "alerts": alerts})

    @app.post("/api/geofences")
    def api_add_geofence() -> tuple[Response, int] | Response:
        payload: dict[str, Any] = request.get_json(silent=True) or {}
        try:
            gf = tracker.add_geofence(
                name=str(payload["name"]),
                center_lat=float(payload["center_lat"]),
                center_lon=float(payload["center_lon"]),
                radius_m=float(payload["radius_m"]),
                alert_on=payload.get("alert_on", "both"),
            )
            return jsonify(gf.to_dict()), 201
        except (KeyError, TypeError, ValueError) as exc:
            return jsonify({"error": f"Invalid geofence: {exc}"}), 400

    @app.patch("/api/geofences/<int:geofence_id>")
    def api_toggle_geofence(geofence_id: int) -> tuple[Response, int] | Response:
        payload: dict[str, Any] = request.get_json(silent=True) or {}
        enabled = bool(payload.get("enabled", True))
        if not tracker.store.set_geofence_enabled(geofence_id, enabled):
            return jsonify({"error": "Geofence not found"}), 404
        return jsonify({"id": geofence_id, "enabled": enabled})

    @app.delete("/api/geofences/<int:geofence_id>")
    def api_delete_geofence(geofence_id: int) -> tuple[Response, int] | Response:
        if not tracker.store.delete_geofence(geofence_id):
            return jsonify({"error": "Geofence not found"}), 404
        return jsonify({"deleted": geofence_id})

    @app.post("/api/alerts/ack")
    def api_ack_alerts() -> Response:
        count = tracker.store.acknowledge_all_alerts()
        return jsonify({"acknowledged": count})

    @app.post("/api/history/clear")
    def api_clear_history() -> Response:
        deleted_locs = tracker.store.clear_locations()
        deleted_alerts = tracker.store.clear_alerts()
        return jsonify(
            {"deleted_locations": deleted_locs, "deleted_alerts": deleted_alerts}
        )

    @app.get("/export/map.html")
    def export_map() -> Response:
        html = tracker.render_map()
        return Response(
            html,
            mimetype="text/html",
            headers={"Content-Disposition": "attachment; filename=tracking_map.html"},
        )

    @app.get("/export/history.csv")
    def export_csv() -> Response:
        csv_data = tracker.store.export_csv()
        return Response(
            csv_data,
            mimetype="text/csv",
            headers={"Content-Disposition": "attachment; filename=location_history.csv"},
        )

    @app.get("/export/history.geojson")
    def export_geojson() -> Response:
        resp = jsonify(tracker.store.export_geojson())
        resp.headers["Content-Disposition"] = "attachment; filename=location_history.geojson"
        return resp

    return app
