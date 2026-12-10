"""Command-line interface for the Location Tracker system."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

from .geolocation import GeolocationError
from .tracker import LocationTracker
from .web import create_app


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="location-tracker",
        description="Track IP/GPS locations, render Folium maps, monitor geofences, and log history.",
    )
    parser.add_argument(
        "--db",
        default="data/location_tracker.db",
        help="Path to SQLite database (default: data/location_tracker.db)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_serve = sub.add_parser("serve", help="Start the interactive Flask + Folium web dashboard")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=int, default=5000)

    p_ip = sub.add_parser("track-ip", help="Lookup coordinates, city, and country via IP geolocation")
    p_ip.add_argument("--ip", default=None, help="Target IP address (omit for your public IP)")
    p_ip.add_argument("--out", default="exports/tracking_map.html", help="Output Folium map path")

    p_gps = sub.add_parser("track-gps", help="Log explicit GPS coordinates")
    p_gps.add_argument("--lat", type=float, required=True, help="Latitude in decimal degrees")
    p_gps.add_argument("--lon", type=float, required=True, help="Longitude in decimal degrees")
    p_gps.add_argument("--city", default="Unknown")
    p_gps.add_argument("--country", default="Unknown")
    p_gps.add_argument("--speed", type=float, default=None, help="Speed in km/h")
    p_gps.add_argument("--resolve-city", action="store_true", help="Reverse-geocode city/country")
    p_gps.add_argument("--out", default="exports/tracking_map.html")

    p_nmea = sub.add_parser("ingest-nmea", help="Parse and log an NMEA-0183 sentence ($GPGGA/$GPRMC)")
    p_nmea.add_argument("sentence", help="Raw NMEA sentence")
    p_nmea.add_argument("--resolve-city", action="store_true")
    p_nmea.add_argument("--out", default="exports/tracking_map.html")

    p_file = sub.add_parser("ingest-file", help="Ingest a GPS stream file (.gpx, .csv, or NMEA/JSON lines)")
    p_file.add_argument("path", help="Path to GPX, CSV, or NMEA stream file")
    p_file.add_argument("--resolve-city", action="store_true")
    p_file.add_argument("--out", default="exports/tracking_map.html")

    p_gf = sub.add_parser("add-geofence", help="Add a circular geofence zone")
    p_gf.add_argument("--name", required=True)
    p_gf.add_argument("--lat", type=float, required=True)
    p_gf.add_argument("--lon", type=float, required=True)
    p_gf.add_argument("--radius", type=float, required=True, help="Radius in meters")
    p_gf.add_argument("--alert-on", choices=["enter", "exit", "both"], default="both")

    p_sim = sub.add_parser("simulate", help="Run a simulated GPS trajectory with geofence monitoring")
    p_sim.add_argument("--lat", type=float, default=None)
    p_sim.add_argument("--lon", type=float, default=None)
    p_sim.add_argument("--steps", type=int, default=12)
    p_sim.add_argument("--out", default="exports/tracking_map.html")

    p_hist = sub.add_parser("history", help="Display logged location history")
    p_hist.add_argument("--limit", type=int, default=20)
    p_hist.add_argument("--source", default=None)

    p_alerts = sub.add_parser("alerts", help="Display triggered geofence alerts")
    p_alerts.add_argument("--limit", type=int, default=20)

    p_map = sub.add_parser("export-map", help="Render and save the Folium HTML map")
    p_map.add_argument("--out", default="exports/tracking_map.html")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == "serve":
        app = create_app(db_path=args.db)
        print(f"Location Tracker dashboard running at http://{args.host}:{args.port}")
        app.run(host=args.host, port=args.port, debug=False)
        return 0

    tracker = LocationTracker(db_path=args.db)
    try:
        if args.command == "track-ip":
            try:
                res = tracker.track_ip(ip_address=args.ip)
            except GeolocationError as exc:
                print(f"Error: {exc}", file=sys.stderr)
                return 1
            loc = res.location
            print(
                f"Tracked IP ({loc.ip_address or 'public'}): "
                f"{loc.city}, {loc.country} -> ({loc.latitude:.6f}, {loc.longitude:.6f})"
            )
            for alert in res.alerts:
                print(f"  [ALERT] {alert.event_type} '{alert.geofence_name}' ({alert.distance_m}m)")
            out = tracker.export_map(args.out)
            print(f"Saved Folium map to {out}")

        elif args.command == "track-gps":
            res = tracker.track_coordinates(
                latitude=args.lat,
                longitude=args.lon,
                city=args.city,
                country=args.country,
                speed_kmh=args.speed,
                resolve_city=args.resolve_city,
            )
            loc = res.location
            print(
                f"Logged GPS: {loc.city}, {loc.country} -> ({loc.latitude:.6f}, {loc.longitude:.6f})"
            )
            for alert in res.alerts:
                print(f"  [ALERT] {alert.event_type} '{alert.geofence_name}' ({alert.distance_m}m)")
            out = tracker.export_map(args.out)
            print(f"Saved Folium map to {out}")

        elif args.command == "ingest-nmea":
            res = tracker.ingest_nmea(args.sentence, resolve_city=args.resolve_city)
            loc = res.location
            print(
                f"Ingested NMEA: {loc.city}, {loc.country} -> ({loc.latitude:.6f}, {loc.longitude:.6f})"
            )
            for alert in res.alerts:
                print(f"  [ALERT] {alert.event_type} '{alert.geofence_name}' ({alert.distance_m}m)")
            out = tracker.export_map(args.out)
            print(f"Saved Folium map to {out}")

        elif args.command == "ingest-file":
            file_path = Path(args.path)
            content = file_path.read_text(encoding="utf-8")
            ext = file_path.suffix.lower()
            if ext == ".gpx":
                results = tracker.ingest_gpx(content, resolve_city=args.resolve_city)
            elif ext == ".csv":
                results = tracker.ingest_csv(content, resolve_city=args.resolve_city)
            else:
                results = tracker.ingest_gps_stream(
                    content.splitlines(), resolve_city=args.resolve_city
                )
            alert_count = sum(len(r.alerts) for r in results)
            print(f"Ingested {len(results)} points from {file_path} ({alert_count} alerts triggered)")
            out = tracker.export_map(args.out)
            print(f"Saved Folium map to {out}")

        elif args.command == "add-geofence":
            gf = tracker.add_geofence(
                name=args.name,
                center_lat=args.lat,
                center_lon=args.lon,
                radius_m=args.radius,
                alert_on=args.alert_on,
            )
            print(
                f"Added geofence #{gf.id} '{gf.name}' at "
                f"({gf.center_lat:.6f}, {gf.center_lon:.6f}), radius={gf.radius_m}m, trigger={gf.alert_on}"
            )

        elif args.command == "simulate":
            results = tracker.simulate_gps_route(
                center_lat=args.lat,
                center_lon=args.lon,
                steps=args.steps,
            )
            alerts = [a for r in results for a in r.alerts]
            summary = tracker.get_route_summary()
            print(
                f"Simulated {len(results)} waypoints | Total route: {summary.total_distance_km:.2f} km | "
                f"Alerts triggered: {len(alerts)}"
            )
            for alert in alerts:
                print(
                    f"  [ALERT] {alert.event_type} '{alert.geofence_name}' at "
                    f"({alert.latitude:.5f}, {alert.longitude:.5f}), dist={alert.distance_m}m"
                )
            out = tracker.export_map(args.out)
            print(f"Saved Folium map to {out}")

        elif args.command == "history":
            points = tracker.get_history(limit=args.limit, source=args.source)
            if not points:
                print("No location history recorded.")
            for pt in points:
                print(
                    f"#{pt.id} [{pt.timestamp}] ({pt.source}) "
                    f"{pt.city}, {pt.country} -> {pt.latitude:.6f}, {pt.longitude:.6f}"
                )

        elif args.command == "alerts":
            alerts = tracker.get_alerts(limit=args.limit)
            if not alerts:
                print("No geofence alerts recorded.")
            for a in alerts:
                print(
                    f"#{a.id} [{a.timestamp}] {a.event_type} '{a.geofence_name}' "
                    f"at ({a.latitude:.5f}, {a.longitude:.5f}), dist={a.distance_m}m"
                )

        elif args.command == "export-map":
            out = tracker.export_map(args.out)
            print(f"Saved Folium map to {out}")

    finally:
        tracker.close()

    return 0
