"""Data models for location points, geofences, alerts, and route summaries."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal


LocationSource = Literal["ip", "gps", "nmea", "manual", "simulated"]
AlertTrigger = Literal["enter", "exit", "both"]
AlertEventType = Literal["ENTERED", "EXITED"]


def utc_now_iso() -> str:
    """Return the current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass(slots=True)
class LocationPoint:
    """Represents a single tracked geographical coordinate and its metadata."""

    latitude: float
    longitude: float
    city: str = "Unknown"
    country: str = "Unknown"
    source: str = "ip"
    timestamp: str = field(default_factory=utc_now_iso)
    accuracy_m: float | None = None
    speed_kmh: float | None = None
    ip_address: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    id: int | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize the location point to a dictionary."""
        return asdict(self)


@dataclass(slots=True)
class Geofence:
    """Circular geofence zone defined by a center coordinate and radius in meters."""

    name: str
    center_lat: float
    center_lon: float
    radius_m: float
    alert_on: AlertTrigger = "both"
    enabled: bool = True
    created_at: str = field(default_factory=utc_now_iso)
    id: int | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize the geofence to a dictionary."""
        return asdict(self)


@dataclass(slots=True)
class GeofenceAlert:
    """Alert triggered when a tracked point enters or exits a geofence."""

    geofence_id: int
    geofence_name: str
    event_type: AlertEventType
    distance_m: float
    latitude: float
    longitude: float
    city: str = "Unknown"
    country: str = "Unknown"
    timestamp: str = field(default_factory=utc_now_iso)
    acknowledged: bool = False
    id: int | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize the geofence alert to a dictionary."""
        return asdict(self)


@dataclass(slots=True)
class RouteSummary:
    """Aggregate statistics computed over a sequence of tracked location points."""

    point_count: int
    total_distance_m: float
    total_distance_km: float
    start_time: str | None
    end_time: str | None
    duration_seconds: float
    avg_speed_kmh: float
    latest_location: LocationPoint | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize the route summary to a dictionary."""
        data = asdict(self)
        return data
