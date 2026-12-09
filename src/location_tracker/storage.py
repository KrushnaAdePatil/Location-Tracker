"""SQLite persistence layer for location history, geofences, states, and alerts."""

from __future__ import annotations

import csv
import io
import json
import sqlite3
from pathlib import Path
from typing import Any

from .models import Geofence, GeofenceAlert, LocationPoint, utc_now_iso


class LocationStore:
    """Thread-safe SQLite store for location logs, geofence definitions, and alerts."""

    def __init__(self, db_path: str | Path = "data/location_tracker.db"):
        self.db_path = Path(db_path)
        if str(self.db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON;")
        self._init_schema()

    def _init_schema(self) -> None:
        with self._conn:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS locations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    latitude REAL NOT NULL,
                    longitude REAL NOT NULL,
                    city TEXT NOT NULL DEFAULT 'Unknown',
                    country TEXT NOT NULL DEFAULT 'Unknown',
                    source TEXT NOT NULL DEFAULT 'ip',
                    timestamp TEXT NOT NULL,
                    accuracy_m REAL,
                    speed_kmh REAL,
                    ip_address TEXT,
                    metadata_json TEXT NOT NULL DEFAULT '{}'
                );

                CREATE INDEX IF NOT EXISTS idx_locations_timestamp
                    ON locations(timestamp);

                CREATE TABLE IF NOT EXISTS geofences (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    center_lat REAL NOT NULL,
                    center_lon REAL NOT NULL,
                    radius_m REAL NOT NULL,
                    alert_on TEXT NOT NULL DEFAULT 'both',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS geofence_states (
                    geofence_id INTEGER PRIMARY KEY,
                    is_inside INTEGER NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY (geofence_id) REFERENCES geofences(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS alerts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    geofence_id INTEGER NOT NULL,
                    geofence_name TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    distance_m REAL NOT NULL,
                    latitude REAL NOT NULL,
                    longitude REAL NOT NULL,
                    city TEXT NOT NULL DEFAULT 'Unknown',
                    country TEXT NOT NULL DEFAULT 'Unknown',
                    timestamp TEXT NOT NULL,
                    acknowledged INTEGER NOT NULL DEFAULT 0,
                    FOREIGN KEY (geofence_id) REFERENCES geofences(id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_alerts_timestamp
                    ON alerts(timestamp DESC);
                """
            )

    def close(self) -> None:
        """Close the underlying SQLite connection."""
        self._conn.close()

    # ------------------------------------------------------------------
    # Location History Operations
    # ------------------------------------------------------------------
    def add_location(self, point: LocationPoint) -> LocationPoint:
        """Persist a LocationPoint and return it with its assigned database ID."""
        with self._conn:
            cursor = self._conn.execute(
                """
                INSERT INTO locations (
                    latitude, longitude, city, country, source,
                    timestamp, accuracy_m, speed_kmh, ip_address, metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    point.latitude,
                    point.longitude,
                    point.city,
                    point.country,
                    point.source,
                    point.timestamp,
                    point.accuracy_m,
                    point.speed_kmh,
                    point.ip_address,
                    json.dumps(point.metadata),
                ),
            )
            point.id = cursor.lastrowid
        return point

    def list_locations(
        self,
        limit: int | None = None,
        source: str | None = None,
        ascending: bool = True,
    ) -> list[LocationPoint]:
        """Return stored location points ordered chronologically (or reverse)."""
        query = "SELECT * FROM locations"
        params: list[Any] = []
        if source:
            query += " WHERE source = ?"
            params.append(source)
        order = "ASC" if ascending else "DESC"
        query += f" ORDER BY timestamp {order}, id {order}"
        if limit is not None:
            query += " LIMIT ?"
            params.append(limit)
        rows = self._conn.execute(query, params).fetchall()
        return [self._row_to_location(row) for row in rows]

    def get_latest_location(self) -> LocationPoint | None:
        """Return the most recently logged LocationPoint, if any."""
        rows = self.list_locations(limit=1, ascending=False)
        return rows[0] if rows else None

    def clear_locations(self) -> int:
        """Delete all logged location history rows and return deleted count."""
        with self._conn:
            cur = self._conn.execute("DELETE FROM locations")
            self._conn.execute("DELETE FROM geofence_states")
            return cur.rowcount

    # ------------------------------------------------------------------
    # Geofence Operations
    # ------------------------------------------------------------------
    def add_geofence(self, geofence: Geofence) -> Geofence:
        """Persist a new Geofence and return it with its assigned ID."""
        with self._conn:
            cur = self._conn.execute(
                """
                INSERT INTO geofences (
                    name, center_lat, center_lon, radius_m, alert_on, enabled, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    geofence.name,
                    geofence.center_lat,
                    geofence.center_lon,
                    geofence.radius_m,
                    geofence.alert_on,
                    1 if geofence.enabled else 0,
                    geofence.created_at,
                ),
            )
            geofence.id = cur.lastrowid
        return geofence

    def list_geofences(self, only_enabled: bool = False) -> list[Geofence]:
        """Return configured geofences."""
        query = "SELECT * FROM geofences"
        if only_enabled:
            query += " WHERE enabled = 1"
        query += " ORDER BY id ASC"
        rows = self._conn.execute(query).fetchall()
        return [self._row_to_geofence(row) for row in rows]

    def set_geofence_enabled(self, geofence_id: int, enabled: bool) -> bool:
        """Enable or disable a geofence by ID."""
        with self._conn:
            cur = self._conn.execute(
                "UPDATE geofences SET enabled = ? WHERE id = ?",
                (1 if enabled else 0, geofence_id),
            )
            return cur.rowcount > 0

    def delete_geofence(self, geofence_id: int) -> bool:
        """Delete a geofence and its associated state/alerts."""
        with self._conn:
            cur = self._conn.execute("DELETE FROM geofences WHERE id = ?", (geofence_id,))
            return cur.rowcount > 0

    def get_geofence_state(self, geofence_id: int) -> bool | None:
        """Return prior inside/outside state for a geofence, or None if unseen."""
        row = self._conn.execute(
            "SELECT is_inside FROM geofence_states WHERE geofence_id = ?",
            (geofence_id,),
        ).fetchone()
        if row is None:
            return None
        return bool(row["is_inside"])

    def set_geofence_state(self, geofence_id: int, is_inside: bool) -> None:
        """Upsert inside/outside state for a geofence."""
        now = utc_now_iso()
        with self._conn:
            self._conn.execute(
                """
                INSERT INTO geofence_states (geofence_id, is_inside, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(geofence_id) DO UPDATE SET
                    is_inside = excluded.is_inside,
                    updated_at = excluded.updated_at
                """,
                (geofence_id, 1 if is_inside else 0, now),
            )

    # ------------------------------------------------------------------
    # Geofence Alert Operations
    # ------------------------------------------------------------------
    def add_alert(self, alert: GeofenceAlert) -> GeofenceAlert:
        """Persist a GeofenceAlert and return it with its assigned ID."""
        with self._conn:
            cur = self._conn.execute(
                """
                INSERT INTO alerts (
                    geofence_id, geofence_name, event_type, distance_m,
                    latitude, longitude, city, country, timestamp, acknowledged
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    alert.geofence_id,
                    alert.geofence_name,
                    alert.event_type,
                    alert.distance_m,
                    alert.latitude,
                    alert.longitude,
                    alert.city,
                    alert.country,
                    alert.timestamp,
                    1 if alert.acknowledged else 0,
                ),
            )
            alert.id = cur.lastrowid
        return alert

    def list_alerts(self, limit: int | None = None, unacknowledged_only: bool = False) -> list[GeofenceAlert]:
        """Return geofence alerts ordered newest-first."""
        query = "SELECT * FROM alerts"
        params: list[Any] = []
        if unacknowledged_only:
            query += " WHERE acknowledged = 0"
        query += " ORDER BY timestamp DESC, id DESC"
        if limit is not None:
            query += " LIMIT ?"
            params.append(limit)
        rows = self._conn.execute(query, params).fetchall()
        return [self._row_to_alert(row) for row in rows]

    def acknowledge_all_alerts(self) -> int:
        """Mark all alerts as acknowledged."""
        with self._conn:
            cur = self._conn.execute("UPDATE alerts SET acknowledged = 1 WHERE acknowledged = 0")
            return cur.rowcount

    def clear_alerts(self) -> int:
        """Delete all stored geofence alerts."""
        with self._conn:
            cur = self._conn.execute("DELETE FROM alerts")
            return cur.rowcount

    # ------------------------------------------------------------------
    # Export Helpers
    # ------------------------------------------------------------------
    def export_csv(self) -> str:
        """Export full location history as CSV text."""
        points = self.list_locations(ascending=True)
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(
            [
                "id",
                "timestamp",
                "latitude",
                "longitude",
                "city",
                "country",
                "source",
                "accuracy_m",
                "speed_kmh",
                "ip_address",
            ]
        )
        for pt in points:
            writer.writerow(
                [
                    pt.id,
                    pt.timestamp,
                    pt.latitude,
                    pt.longitude,
                    pt.city,
                    pt.country,
                    pt.source,
                    pt.accuracy_m if pt.accuracy_m is not None else "",
                    pt.speed_kmh if pt.speed_kmh is not None else "",
                    pt.ip_address or "",
                ]
            )
        return buf.getvalue()

    def export_geojson(self) -> dict[str, Any]:
        """Export tracked points and route line as a GeoJSON FeatureCollection."""
        points = self.list_locations(ascending=True)
        features: list[dict[str, Any]] = []
        for pt in points:
            features.append(
                {
                    "type": "Feature",
                    "geometry": {
                        "type": "Point",
                        "coordinates": [pt.longitude, pt.latitude],
                    },
                    "properties": {
                        "id": pt.id,
                        "city": pt.city,
                        "country": pt.country,
                        "source": pt.source,
                        "timestamp": pt.timestamp,
                        "accuracy_m": pt.accuracy_m,
                        "speed_kmh": pt.speed_kmh,
                        "ip_address": pt.ip_address,
                    },
                }
            )
        if len(points) >= 2:
            features.append(
                {
                    "type": "Feature",
                    "geometry": {
                        "type": "LineString",
                        "coordinates": [[p.longitude, p.latitude] for p in points],
                    },
                    "properties": {"type": "tracking_route", "point_count": len(points)},
                }
            )
        return {"type": "FeatureCollection", "features": features}

    @staticmethod
    def _row_to_location(row: sqlite3.Row) -> LocationPoint:
        return LocationPoint(
            id=row["id"],
            latitude=row["latitude"],
            longitude=row["longitude"],
            city=row["city"],
            country=row["country"],
            source=row["source"],
            timestamp=row["timestamp"],
            accuracy_m=row["accuracy_m"],
            speed_kmh=row["speed_kmh"],
            ip_address=row["ip_address"],
            metadata=json.loads(row["metadata_json"] or "{}"),
        )

    @staticmethod
    def _row_to_geofence(row: sqlite3.Row) -> Geofence:
        return Geofence(
            id=row["id"],
            name=row["name"],
            center_lat=row["center_lat"],
            center_lon=row["center_lon"],
            radius_m=row["radius_m"],
            alert_on=row["alert_on"],
            enabled=bool(row["enabled"]),
            created_at=row["created_at"],
        )

    @staticmethod
    def _row_to_alert(row: sqlite3.Row) -> GeofenceAlert:
        return GeofenceAlert(
            id=row["id"],
            geofence_id=row["geofence_id"],
            geofence_name=row["geofence_name"],
            event_type=row["event_type"],
            distance_m=row["distance_m"],
            latitude=row["latitude"],
            longitude=row["longitude"],
            city=row["city"],
            country=row["country"],
            timestamp=row["timestamp"],
            acknowledged=bool(row["acknowledged"]),
        )
