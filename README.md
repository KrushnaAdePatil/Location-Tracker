# Location Tracker

A geographical location tracking, navigation monitoring, and geofencing system built with Python, **Folium**, **Flask**, and **SQLite**.

## Features

- **IP Geolocation & GPS Streams**:
  - Multi-provider IP geolocation (`ipapi.co`, `ip-api.com`, `ipinfo.io` with automatic fallback) retrieving latitude, longitude, city, and country.
  - GPS stream ingestion supporting **NMEA-0183** (`$GPGGA`, `$GNGGA`, `$GPRMC`, `$GNRMC` with checksum verification), **GPX** XML tracks, **CSV** logs, and explicit coordinates.
  - Optional Nominatim reverse geocoding to enrich raw GPS coordinates with city and country.
- **Interactive Folium Web Map**:
  - Color-coded location markers (start, waypoints by source, pulsing current position) with rich coordinate/speed/timestamp popups.
  - Chronological `PolyLine` + animated `AntPath` tracking routes.
  - Visual geofence circles (green when inside, crimson when outside) and breach alert pins.
  - Multi-tile switcher (OpenStreetMap, Esri Satellite, OpenTopoMap Terrain), MiniMap, Fullscreen, MeasureControl, and HUD summary overlay.
- **Geofencing & History Logging**:
  - Accurate Haversine distance calculations and stateful `ENTERED` / `EXITED` transition alerts (`enter`, `exit`, or `both`).
  - Persistent SQLite database (`data/location_tracker.db`) for location history, geofences, and alert logs.
  - Export to standalone Folium HTML, CSV, and GeoJSON.

## Quick Start

Activate or use the project virtual environment (`.venv`):

### 1. Run the Interactive Web Dashboard
```powershell
.\.venv\Scripts\python.exe main.py serve
```
Open `http://127.0.0.1:5000` in your browser to track your IP, ingest GPS/NMEA coordinates, create geofences, simulate a live route, and interact with the Folium map.

### 2. CLI Examples
```powershell
# Track current public IP or a specific IP
.\.venv\Scripts\python.exe main.py track-ip --ip 8.8.8.8

# Add a 500m geofence
.\.venv\Scripts\python.exe main.py add-geofence --name "HQ" --lat 37.7749 --lon -122.4194 --radius 500

# Ingest an NMEA GPS sentence
.\.venv\Scripts\python.exe main.py ingest-nmea "$GPGGA,123519,4807.038,N,01131.000,E,1,08,0.9,545.4,M,46.9,M,,*47"

# Run a simulated GPS trajectory that crosses geofence boundaries
.\.venv\Scripts\python.exe main.py simulate --steps 12 --out exports/tracking_map.html

# Inspect history and alerts
.\.venv\Scripts\python.exe main.py history
.\.venv\Scripts\python.exe main.py alerts
```

## Running Tests
```powershell
.\.venv\Scripts\pytest.exe -v
```
