"""IP geolocation APIs, NMEA/GPX GPS stream parsers, and reverse geocoding helpers."""

from __future__ import annotations

import csv
import io
import json
import math
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable
from urllib.parse import quote

import requests

from .models import LocationPoint, utc_now_iso

DEFAULT_TIMEOUT = 6.0
USER_AGENT = "LocationTrackerApp/1.0 (+https://localhost)"


class GeolocationError(RuntimeError):
    """Raised when IP or GPS geolocation fails across all configured providers."""


def _validate_coordinates(lat: float, lon: float) -> tuple[float, float]:
    """Validate latitude and longitude ranges."""
    if not (-90.0 <= lat <= 90.0):
        raise ValueError(f"Latitude out of range [-90, 90]: {lat}")
    if not (-180.0 <= lon <= 180.0):
        raise ValueError(f"Longitude out of range [-180, 180]: {lon}")
    return float(lat), float(lon)


def verify_nmea_checksum(sentence: str) -> bool:
    """Verify the XOR checksum of an NMEA-0183 sentence if a '*' checksum suffix is present."""
    stripped = sentence.strip()
    if not stripped.startswith("$"):
        return False
    if "*" not in stripped:
        return True
    body, checksum_hex = stripped[1:].split("*", 1)
    if len(checksum_hex) < 2:
        return False
    expected = 0
    for ch in body:
        expected ^= ord(ch)
    try:
        actual = int(checksum_hex[:2], 16)
    except ValueError:
        return False
    return expected == actual


def _nmea_coord_to_decimal(coord_str: str, direction: str) -> float:
    """Convert NMEA DDMM.MMMM / DDDMM.MMMM coordinates to signed decimal degrees."""
    if not coord_str or not direction:
        raise ValueError("Missing NMEA coordinate or hemisphere")
    dot_idx = coord_str.find(".")
    if dot_idx < 2:
        raise ValueError(f"Invalid NMEA coordinate format: {coord_str}")
    deg_len = dot_idx - 2
    degrees = float(coord_str[:deg_len])
    minutes = float(coord_str[deg_len:])
    decimal = degrees + (minutes / 60.0)
    if direction.upper() in ("S", "W"):
        decimal = -decimal
    return round(decimal, 6)


def parse_nmea_sentence(sentence: str, timestamp: str | None = None) -> LocationPoint:
    """Parse an NMEA-0183 GGA or RMC sentence into a LocationPoint.

    Supports $GPGGA, $GNGGA, $GPRMC, and $GNRMC sentences.
    """
    raw = sentence.strip()
    if not verify_nmea_checksum(raw):
        raise ValueError(f"Invalid NMEA sentence or checksum: {raw}")

    body = raw[1:].split("*", 1)[0]
    parts = body.split(",")
    talker_type = parts[0].upper()

    if talker_type.endswith("GGA"):
        if len(parts) < 10:
            raise ValueError(f"Incomplete GGA sentence: {raw}")
        fix_quality = parts[6]
        if fix_quality == "0":
            raise ValueError("GGA sentence indicates no GPS fix (quality=0)")
        lat = _nmea_coord_to_decimal(parts[2], parts[3])
        lon = _nmea_coord_to_decimal(parts[4], parts[5])
        lat, lon = _validate_coordinates(lat, lon)
        hdop = float(parts[8]) if parts[8] else None
        satellites = int(parts[7]) if parts[7] else None
        altitude = float(parts[9]) if parts[9] else None
        accuracy_m = round(hdop * 5.0, 2) if hdop is not None else None
        return LocationPoint(
            latitude=lat,
            longitude=lon,
            source="nmea",
            timestamp=timestamp or utc_now_iso(),
            accuracy_m=accuracy_m,
            metadata={
                "sentence_type": talker_type,
                "satellites": satellites,
                "altitude_m": altitude,
                "hdop": hdop,
            },
        )

    if talker_type.endswith("RMC"):
        if len(parts) < 8:
            raise ValueError(f"Incomplete RMC sentence: {raw}")
        status = parts[2].upper()
        if status != "A":
            raise ValueError(f"RMC sentence status is '{status}' (not active 'A')")
        lat = _nmea_coord_to_decimal(parts[3], parts[4])
        lon = _nmea_coord_to_decimal(parts[5], parts[6])
        lat, lon = _validate_coordinates(lat, lon)
        speed_knots = float(parts[7]) if parts[7] else 0.0
        speed_kmh = round(speed_knots * 1.852, 2)
        course_deg = float(parts[8]) if len(parts) > 8 and parts[8] else None
        return LocationPoint(
            latitude=lat,
            longitude=lon,
            source="nmea",
            timestamp=timestamp or utc_now_iso(),
            speed_kmh=speed_kmh,
            metadata={
                "sentence_type": talker_type,
                "course_deg": course_deg,
            },
        )

    raise ValueError(f"Unsupported NMEA sentence type: {talker_type}")


def parse_gpx_stream(gpx_content: str) -> list[LocationPoint]:
    """Parse GPX XML content (<trkpt> or <wpt> elements) into LocationPoint records."""
    root = ET.fromstring(gpx_content)
    points: list[LocationPoint] = []
    for elem in root.iter():
        tag = elem.tag.split("}")[-1].lower()
        if tag in ("trkpt", "wpt", "rtept"):
            lat_attr = elem.attrib.get("lat")
            lon_attr = elem.attrib.get("lon")
            if lat_attr is None or lon_attr is None:
                continue
            lat, lon = _validate_coordinates(float(lat_attr), float(lon_attr))
            time_str = None
            ele_m = None
            for child in elem:
                ctag = child.tag.split("}")[-1].lower()
                if ctag == "time" and child.text:
                    time_str = child.text.strip()
                elif ctag == "ele" and child.text:
                    ele_m = float(child.text.strip())
            points.append(
                LocationPoint(
                    latitude=lat,
                    longitude=lon,
                    source="gps",
                    timestamp=time_str or utc_now_iso(),
                    metadata={"elevation_m": ele_m} if ele_m is not None else {},
                )
            )
    return points


def parse_gps_csv_stream(csv_content: str) -> list[LocationPoint]:
    """Parse CSV GPS logs (columns: latitude/lat, longitude/lon, optional city, country, speed_kmh, timestamp)."""
    reader = csv.DictReader(io.StringIO(csv_content.strip()))
    points: list[LocationPoint] = []
    for row in reader:
        norm = {k.strip().lower(): (v.strip() if v else "") for k, v in row.items() if k}
        lat_raw = norm.get("latitude") or norm.get("lat")
        lon_raw = norm.get("longitude") or norm.get("lon") or norm.get("lng")
        if not lat_raw or not lon_raw:
            continue
        lat, lon = _validate_coordinates(float(lat_raw), float(lon_raw))
        speed = float(norm["speed_kmh"]) if norm.get("speed_kmh") else None
        accuracy = float(norm["accuracy_m"]) if norm.get("accuracy_m") else None
        points.append(
            LocationPoint(
                latitude=lat,
                longitude=lon,
                city=norm.get("city") or "Unknown",
                country=norm.get("country") or "Unknown",
                source=norm.get("source") or "gps",
                timestamp=norm.get("timestamp") or utc_now_iso(),
                accuracy_m=accuracy,
                speed_kmh=speed,
            )
        )
    return points


@dataclass(slots=True)
class _GeoCacheEntry:
    city: str
    country: str


class GeolocationService:
    """Retrieves geographic coordinates, city, and country from IP APIs or GPS streams."""

    def __init__(self, session: requests.Session | None = None, timeout: float = DEFAULT_TIMEOUT):
        self._session = session or requests.Session()
        self._session.headers.setdefault("User-Agent", USER_AGENT)
        self._timeout = timeout
        self._reverse_cache: dict[tuple[float, float], _GeoCacheEntry] = {}

    def lookup_ip(self, ip_address: str | None = None) -> LocationPoint:
        """Query public IP geolocation APIs with automatic fallback.

        Args:
            ip_address: Optional IPv4/IPv6 string. When None, resolves the caller's public IP.
        """
        target = ip_address.strip() if ip_address else ""
        providers = [
            self._fetch_ipapi_co,
            self._fetch_ip_api_com,
            self._fetch_ipinfo_io,
        ]
        errors: list[str] = []
        for provider in providers:
            try:
                point = provider(target)
                if point is not None:
                    return point
            except Exception as exc:  # noqa: BLE001 - try next fallback provider
                errors.append(f"{provider.__name__}: {exc}")
        raise GeolocationError(
            "Unable to resolve IP geolocation from any provider. "
            + " | ".join(errors)
        )

    def _fetch_ipapi_co(self, target_ip: str) -> LocationPoint | None:
        url = f"https://ipapi.co/{quote(target_ip)}/json/" if target_ip else "https://ipapi.co/json/"
        resp = self._session.get(url, timeout=self._timeout)
        resp.raise_for_status()
        data = resp.json()
        if data.get("error"):
            raise ValueError(data.get("reason") or "ipapi.co returned an error")
        lat, lon = _validate_coordinates(float(data["latitude"]), float(data["longitude"]))
        return LocationPoint(
            latitude=lat,
            longitude=lon,
            city=data.get("city") or "Unknown",
            country=data.get("country_name") or data.get("country") or "Unknown",
            source="ip",
            ip_address=data.get("ip") or target_ip or None,
            accuracy_m=5000.0,
            metadata={
                "provider": "ipapi.co",
                "region": data.get("region"),
                "org": data.get("org"),
                "timezone": data.get("timezone"),
            },
        )

    def _fetch_ip_api_com(self, target_ip: str) -> LocationPoint | None:
        url = (
            f"http://ip-api.com/json/{quote(target_ip)}"
            if target_ip
            else "http://ip-api.com/json/"
        )
        resp = self._session.get(url, timeout=self._timeout)
        resp.raise_for_status()
        data = resp.json()
        if data.get("status") != "success":
            raise ValueError(data.get("message") or "ip-api.com lookup failed")
        lat, lon = _validate_coordinates(float(data["lat"]), float(data["lon"]))
        return LocationPoint(
            latitude=lat,
            longitude=lon,
            city=data.get("city") or "Unknown",
            country=data.get("country") or "Unknown",
            source="ip",
            ip_address=data.get("query") or target_ip or None,
            accuracy_m=5000.0,
            metadata={
                "provider": "ip-api.com",
                "region": data.get("regionName"),
                "isp": data.get("isp"),
                "timezone": data.get("timezone"),
            },
        )

    def _fetch_ipinfo_io(self, target_ip: str) -> LocationPoint | None:
        url = f"https://ipinfo.io/{quote(target_ip)}/json" if target_ip else "https://ipinfo.io/json"
        resp = self._session.get(url, timeout=self._timeout)
        resp.raise_for_status()
        data = resp.json()
        loc = data.get("loc")
        if not loc or "," not in loc:
            raise ValueError("ipinfo.io response missing 'loc'")
        lat_str, lon_str = loc.split(",", 1)
        lat, lon = _validate_coordinates(float(lat_str), float(lon_str))
        return LocationPoint(
            latitude=lat,
            longitude=lon,
            city=data.get("city") or "Unknown",
            country=data.get("country") or "Unknown",
            source="ip",
            ip_address=data.get("ip") or target_ip or None,
            accuracy_m=5000.0,
            metadata={
                "provider": "ipinfo.io",
                "region": data.get("region"),
                "org": data.get("org"),
                "timezone": data.get("timezone"),
            },
        )

    def reverse_geocode(self, latitude: float, longitude: float) -> tuple[str, str]:
        """Resolve (city, country) for GPS coordinates via Nominatim, caching at ~1km precision."""
        lat, lon = _validate_coordinates(latitude, longitude)
        cache_key = (round(lat, 2), round(lon, 2))
        if cache_key in self._reverse_cache:
            cached = self._reverse_cache[cache_key]
            return cached.city, cached.country

        try:
            resp = self._session.get(
                "https://nominatim.openstreetmap.org/reverse",
                params={"format": "jsonv2", "lat": lat, "lon": lon, "zoom": 10},
                timeout=self._timeout,
            )
            resp.raise_for_status()
            address: dict[str, Any] = resp.json().get("address", {})
            city = (
                address.get("city")
                or address.get("town")
                or address.get("village")
                or address.get("municipality")
                or address.get("county")
                or address.get("state")
                or "Unknown"
            )
            country = address.get("country") or "Unknown"
            self._reverse_cache[cache_key] = _GeoCacheEntry(city=city, country=country)
            return city, country
        except Exception:  # noqa: BLE001 - reverse geocoding is best-effort
            return "Unknown", "Unknown"

    def enrich_location(self, point: LocationPoint, resolve_city: bool = False) -> LocationPoint:
        """Populate city/country via reverse geocoding when missing and requested."""
        if resolve_city and (point.city == "Unknown" or point.country == "Unknown"):
            city, country = self.reverse_geocode(point.latitude, point.longitude)
            if point.city == "Unknown":
                point.city = city
            if point.country == "Unknown":
                point.country = country
        return point


def generate_demo_route(
    center_lat: float = 37.7749,
    center_lon: float = -122.4194,
    city: str = "San Francisco",
    country: str = "United States",
    steps: int = 12,
    radius_deg: float = 0.012,
) -> list[LocationPoint]:
    """Generate a smooth simulated GPS route that moves out of and back into a central zone."""
    base_time = datetime.now(timezone.utc) - timedelta(minutes=steps * 2)
    points: list[LocationPoint] = []
    for i in range(steps):
        t = i / max(1, steps - 1)
        # Out-and-back loop crossing ~1.3 km so it triggers exit and re-entry geofences
        angle = t * math.pi * 1.4
        scale = math.sin(t * math.pi)
        lat = round(center_lat + radius_deg * scale * math.cos(angle), 6)
        lon = round(center_lon + radius_deg * scale * math.sin(angle), 6)
        ts = (base_time + timedelta(minutes=i * 2)).isoformat(timespec="seconds")
        speed = round(18.0 + 14.0 * math.sin(t * math.pi), 1)
        points.append(
            LocationPoint(
                latitude=lat,
                longitude=lon,
                city=city,
                country=country,
                source="simulated",
                timestamp=ts,
                accuracy_m=6.0,
                speed_kmh=speed,
                metadata={"step": i + 1, "total_steps": steps},
            )
        )
    return points


def iter_gps_stream_lines(lines: Iterable[str]) -> list[LocationPoint]:
    """Parse a stream of mixed NMEA sentences or JSON coordinate lines."""
    points: list[LocationPoint] = []
    for raw in lines:
        line = raw.strip()
        if not line:
            continue
        if line.startswith("$"):
            points.append(parse_nmea_sentence(line))
        elif line.startswith("{"):
            payload = json.loads(line)
            lat, lon = _validate_coordinates(
                float(payload["latitude"]), float(payload["longitude"])
            )
            points.append(
                LocationPoint(
                    latitude=lat,
                    longitude=lon,
                    city=payload.get("city", "Unknown"),
                    country=payload.get("country", "Unknown"),
                    source=payload.get("source", "gps"),
                    timestamp=payload.get("timestamp") or utc_now_iso(),
                    accuracy_m=payload.get("accuracy_m"),
                    speed_kmh=payload.get("speed_kmh"),
                )
            )
    return points
