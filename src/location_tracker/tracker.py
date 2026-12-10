"""High-level LocationTracker orchestrator combining geolocation, storage, geofencing, and mapping."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from .geofence import GeofenceManager, GeofenceStatus, compute_route_summary
from .geolocation import (
    GeolocationService,
    generate_demo_route,
    iter_gps_stream_lines,
    parse_gpx_stream,
    parse_gps_csv_stream,
    parse_nmea_sentence,
)
from .map_renderer import render_map_html, save_map_html
from .models import AlertTrigger, Geofence, GeofenceAlert, LocationPoint, RouteSummary, utc_now_iso
from .storage import LocationStore


@dataclass(slots=True)
class TrackResult:
    """Result returned whenever a new location point is ingested and evaluated."""

    location: LocationPoint
    alerts: list[GeofenceAlert]


class LocationTracker:
    """Main entry point for tracking locations, evaluating geofences, and rendering Folium maps."""

    def __init__(
        self,
        db_path: str | Path = "data/location_tracker.db",
        geo_service: GeolocationService | None = None,
    ):
        self.store = LocationStore(db_path=db_path)
        self.geo = geo_service or GeolocationService()
        self.geofences = GeofenceManager(self.store)

    def close(self) -> None:
        """Close the underlying persistence store."""
        self.store.close()

    # ------------------------------------------------------------------
    # Location Ingestion
    # ------------------------------------------------------------------
    def record_point(
        self,
        point: LocationPoint,
        resolve_city: bool = False,
        notify_on_initial_inside: bool = False,
    ) -> TrackResult:
        """Persist a LocationPoint and evaluate all active geofences."""
        enriched = self.geo.enrich_location(point, resolve_city=resolve_city)
        saved = self.store.add_location(enriched)
        alerts = self.geofences.evaluate_point(
            saved, notify_on_initial_inside=notify_on_initial_inside
        )
        return TrackResult(location=saved, alerts=alerts)

    def track_ip(
        self,
        ip_address: str | None = None,
        notify_on_initial_inside: bool = False,
    ) -> TrackResult:
        """Fetch coordinates/city/country from IP geolocation APIs, log, and check geofences."""
        point = self.geo.lookup_ip(ip_address=ip_address)
        return self.record_point(
            point,
            resolve_city=False,
            notify_on_initial_inside=notify_on_initial_inside,
        )

    def track_coordinates(
        self,
        latitude: float,
        longitude: float,
        city: str = "Unknown",
        country: str = "Unknown",
        source: str = "gps",
        speed_kmh: float | None = None,
        accuracy_m: float | None = None,
        timestamp: str | None = None,
        resolve_city: bool = False,
    ) -> TrackResult:
        """Record explicit GPS/manual coordinates, log them, and evaluate geofences."""
        if not (-90.0 <= latitude <= 90.0):
            raise ValueError(f"Latitude out of range [-90, 90]: {latitude}")
        if not (-180.0 <= longitude <= 180.0):
            raise ValueError(f"Longitude out of range [-180, 180]: {longitude}")
        point = LocationPoint(
            latitude=float(latitude),
            longitude=float(longitude),
            city=city or "Unknown",
            country=country or "Unknown",
            source=source,
            timestamp=timestamp or utc_now_iso(),
            accuracy_m=accuracy_m,
            speed_kmh=speed_kmh,
        )
        return self.record_point(point, resolve_city=resolve_city)

    def ingest_nmea(self, sentence: str, resolve_city: bool = False) -> TrackResult:
        """Parse an NMEA-0183 sentence, log the location, and evaluate geofences."""
        point = parse_nmea_sentence(sentence)
        return self.record_point(point, resolve_city=resolve_city)

    def ingest_gps_stream(
        self,
        lines: Iterable[str],
        resolve_city: bool = False,
    ) -> list[TrackResult]:
        """Ingest a stream of NMEA or JSON-line GPS records."""
        points = iter_gps_stream_lines(lines)
        return [self.record_point(pt, resolve_city=resolve_city) for pt in points]

    def ingest_gpx(self, gpx_content: str, resolve_city: bool = False) -> list[TrackResult]:
        """Ingest waypoints from a GPX XML document."""
        points = parse_gpx_stream(gpx_content)
        return [self.record_point(pt, resolve_city=resolve_city) for pt in points]

    def ingest_csv(self, csv_content: str, resolve_city: bool = False) -> list[TrackResult]:
        """Ingest waypoints from CSV GPS logs."""
        points = parse_gps_csv_stream(csv_content)
        return [self.record_point(pt, resolve_city=resolve_city) for pt in points]

    def simulate_gps_route(
        self,
        center_lat: float | None = None,
        center_lon: float | None = None,
        city: str | None = None,
        country: str | None = None,
        steps: int = 12,
        ensure_demo_geofence: bool = True,
    ) -> list[TrackResult]:
        """Run a simulated GPS trajectory around a center point (or latest location)."""
        latest = self.store.get_latest_location()
        lat = center_lat if center_lat is not None else (latest.latitude if latest else 37.7749)
        lon = center_lon if center_lon is not None else (latest.longitude if latest else -122.4194)
        resolved_city = city or (latest.city if latest else "San Francisco")
        resolved_country = country or (latest.country if latest else "United States")

        if ensure_demo_geofence and not self.store.list_geofences():
            self.add_geofence(
                name="Home Base Zone",
                center_lat=lat,
                center_lon=lon,
                radius_m=500.0,
                alert_on="both",
            )

        waypoints = generate_demo_route(
            center_lat=lat,
            center_lon=lon,
            city=resolved_city,
            country=resolved_country,
            steps=steps,
        )
        return [self.record_point(pt) for pt in waypoints]

    # ------------------------------------------------------------------
    # Geofence Management
    # ------------------------------------------------------------------
    def add_geofence(
        self,
        name: str,
        center_lat: float,
        center_lon: float,
        radius_m: float,
        alert_on: AlertTrigger = "both",
    ) -> Geofence:
        """Create and persist a circular geofence zone."""
        if not name.strip():
            raise ValueError("Geofence name cannot be empty")
        if radius_m <= 0:
            raise ValueError("Geofence radius_m must be positive")
        if not (-90.0 <= center_lat <= 90.0) or not (-180.0 <= center_lon <= 180.0):
            raise ValueError("Geofence center coordinates out of valid range")
        gf = Geofence(
            name=name.strip(),
            center_lat=float(center_lat),
            center_lon=float(center_lon),
            radius_m=float(radius_m),
            alert_on=alert_on,
        )
        return self.store.add_geofence(gf)

    def list_geofences(self) -> list[Geofence]:
        """Return all configured geofences."""
        return self.store.list_geofences()

    def get_geofence_statuses(self) -> list[GeofenceStatus]:
        """Return distance and inside/outside status for each geofence at the latest position."""
        latest = self.store.get_latest_location()
        return self.geofences.get_statuses(latest)

    # ------------------------------------------------------------------
    # History, Summaries, and Folium Maps
    # ------------------------------------------------------------------
    def get_history(self, limit: int | None = None, source: str | None = None) -> list[LocationPoint]:
        """Return logged location points in chronological order."""
        return self.store.list_locations(limit=limit, source=source, ascending=True)

    def get_alerts(self, limit: int | None = None) -> list[GeofenceAlert]:
        """Return geofence alerts ordered newest-first."""
        return self.store.list_alerts(limit=limit)

    def get_route_summary(self) -> RouteSummary:
        """Return aggregate route metrics over all logged locations."""
        return compute_route_summary(self.store.list_locations(ascending=True))

    def render_map(self, default_tiles: str = "OpenStreetMap", animate_route: bool = True) -> str:
        """Render the current locations, route, geofences, and alerts to Folium HTML."""
        return render_map_html(
            locations=self.store.list_locations(ascending=True),
            geofences=self.store.list_geofences(),
            alerts=self.store.list_alerts(),
            default_tiles=default_tiles,
            animate_route=animate_route,
        )

    def export_map(
        self,
        output_path: str | Path = "exports/tracking_map.html",
        default_tiles: str = "OpenStreetMap",
        animate_route: bool = True,
    ) -> Path:
        """Save the interactive Folium map to an HTML file."""
        return save_map_html(
            output_path=output_path,
            locations=self.store.list_locations(ascending=True),
            geofences=self.store.list_geofences(),
            alerts=self.store.list_alerts(),
            default_tiles=default_tiles,
            animate_route=animate_route,
        )

    def get_dashboard_state(self) -> dict[str, Any]:
        """Return complete JSON-serializable state for the web dashboard or API clients."""
        points = self.store.list_locations(ascending=True)
        summary = compute_route_summary(points)
        geofences = self.store.list_geofences()
        alerts = self.store.list_alerts(limit=100)
        statuses = self.geofences.get_statuses(summary.latest_location)
        return {
            "summary": summary.to_dict(),
            "locations": [p.to_dict() for p in reversed(points)],
            "geofences": [
                {
                    **st.geofence.to_dict(),
                    "distance_m": st.distance_m,
                    "is_inside": st.is_inside,
                }
                for st in statuses
            ]
            if statuses
            else [{**gf.to_dict(), "distance_m": None, "is_inside": None} for gf in geofences],
            "alerts": [a.to_dict() for a in alerts],
        }
