"""Geofencing distance calculations, boundary transition detection, and route metrics."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime

from .models import Geofence, GeofenceAlert, LocationPoint, RouteSummary
from .storage import LocationStore

EARTH_RADIUS_M = 6_371_000.0


def haversine_distance_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Calculate great-circle distance in meters between two WGS84 coordinates."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lambda = math.radians(lon2 - lon1)

    a = (
        math.sin(d_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lambda / 2.0) ** 2
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    return EARTH_RADIUS_M * c


@dataclass(slots=True)
class GeofenceStatus:
    """Instantaneous spatial status of a point relative to a geofence."""

    geofence: Geofence
    distance_m: float
    is_inside: bool


class GeofenceManager:
    """Evaluates incoming locations against configured geofences and records transition alerts."""

    def __init__(self, store: LocationStore):
        self._store = store

    def evaluate_point(
        self,
        point: LocationPoint,
        notify_on_initial_inside: bool = False,
    ) -> list[GeofenceAlert]:
        """Evaluate a tracked point against all enabled geofences.

        Detects boundary crossings (ENTERED / EXITED) based on stored state per geofence
        and persists any triggered alerts to the LocationStore.
        """
        triggered: list[GeofenceAlert] = []
        geofences = self._store.list_geofences(only_enabled=True)

        for gf in geofences:
            if gf.id is None:
                continue
            distance_m = round(
                haversine_distance_m(
                    point.latitude, point.longitude, gf.center_lat, gf.center_lon
                ),
                2,
            )
            is_inside = distance_m <= gf.radius_m
            prev_inside = self._store.get_geofence_state(gf.id)
            self._store.set_geofence_state(gf.id, is_inside)

            event_type: str | None = None
            if prev_inside is None:
                if is_inside and notify_on_initial_inside and gf.alert_on in ("enter", "both"):
                    event_type = "ENTERED"
            elif prev_inside and not is_inside:
                if gf.alert_on in ("exit", "both"):
                    event_type = "EXITED"
            elif not prev_inside and is_inside:
                if gf.alert_on in ("enter", "both"):
                    event_type = "ENTERED"

            if event_type is not None:
                alert = GeofenceAlert(
                    geofence_id=gf.id,
                    geofence_name=gf.name,
                    event_type=event_type,  # type: ignore[arg-type]
                    distance_m=distance_m,
                    latitude=point.latitude,
                    longitude=point.longitude,
                    city=point.city,
                    country=point.country,
                    timestamp=point.timestamp,
                )
                self._store.add_alert(alert)
                triggered.append(alert)

        return triggered

    def get_statuses(self, point: LocationPoint | None) -> list[GeofenceStatus]:
        """Compute distance and inside/outside status for every geofence against a point."""
        if point is None:
            return []
        statuses: list[GeofenceStatus] = []
        for gf in self._store.list_geofences():
            dist = round(
                haversine_distance_m(
                    point.latitude, point.longitude, gf.center_lat, gf.center_lon
                ),
                2,
            )
            statuses.append(
                GeofenceStatus(
                    geofence=gf,
                    distance_m=dist,
                    is_inside=dist <= gf.radius_m,
                )
            )
        return statuses


def _parse_iso_ts(ts: str) -> datetime | None:
    try:
        normalized = ts.replace("Z", "+00:00")
        return datetime.fromisoformat(normalized)
    except ValueError:
        return None


def compute_route_summary(points: list[LocationPoint]) -> RouteSummary:
    """Compute distance, duration, and average speed metrics across chronological points."""
    if not points:
        return RouteSummary(
            point_count=0,
            total_distance_m=0.0,
            total_distance_km=0.0,
            start_time=None,
            end_time=None,
            duration_seconds=0.0,
            avg_speed_kmh=0.0,
            latest_location=None,
        )

    total_distance_m = 0.0
    for prev, curr in zip(points, points[1:]):
        total_distance_m += haversine_distance_m(
            prev.latitude, prev.longitude, curr.latitude, curr.longitude
        )

    start_ts = points[0].timestamp
    end_ts = points[-1].timestamp
    start_dt = _parse_iso_ts(start_ts)
    end_dt = _parse_iso_ts(end_ts)
    duration_seconds = 0.0
    if start_dt and end_dt:
        duration_seconds = max(0.0, (end_dt - start_dt).total_seconds())

    reported_speeds = [p.speed_kmh for p in points if p.speed_kmh is not None]
    if reported_speeds:
        avg_speed_kmh = sum(reported_speeds) / len(reported_speeds)
    elif duration_seconds > 0:
        avg_speed_kmh = (total_distance_m / 1000.0) / (duration_seconds / 3600.0)
    else:
        avg_speed_kmh = 0.0

    return RouteSummary(
        point_count=len(points),
        total_distance_m=round(total_distance_m, 2),
        total_distance_km=round(total_distance_m / 1000.0, 3),
        start_time=start_ts,
        end_time=end_ts,
        duration_seconds=round(duration_seconds, 1),
        avg_speed_kmh=round(avg_speed_kmh, 2),
        latest_location=points[-1],
    )
