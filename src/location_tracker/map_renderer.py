"""Interactive Folium web map generator for markers, routes, geofences, and alerts."""

from __future__ import annotations

import html
from pathlib import Path
from typing import Iterable

import folium
from folium.plugins import AntPath, Fullscreen, MeasureControl, MiniMap

from .geofence import compute_route_summary, haversine_distance_m
from .models import Geofence, GeofenceAlert, LocationPoint

SOURCE_COLORS = {
    "ip": "purple",
    "gps": "green",
    "nmea": "darkgreen",
    "simulated": "cadetblue",
    "manual": "blue",
}


def _esc(value: object) -> str:
    return html.escape(str(value))


def _format_location_popup(point: LocationPoint, label: str | None = None) -> str:
    header = _esc(label or f"Waypoint #{point.id or '-'}")
    extras: list[str] = []
    if point.speed_kmh is not None:
        extras.append(f"<b>Speed:</b> {point.speed_kmh:.1f} km/h")
    if point.accuracy_m is not None:
        extras.append(f"<b>Accuracy:</b> ±{point.accuracy_m:.0f} m")
    if point.ip_address:
        extras.append(f"<b>IP:</b> {_esc(point.ip_address)}")
    extra_html = "<br>".join(extras)
    if extra_html:
        extra_html = f"<br>{extra_html}"

    return (
        "<div style='font-family: system-ui, sans-serif; font-size: 12px; min-width: 210px;'>"
        f"<div style='font-weight: 700; font-size: 13px; margin-bottom: 4px; color: #0f172a;'>{header}</div>"
        f"<b>City / Country:</b> {_esc(point.city)}, {_esc(point.country)}<br>"
        f"<b>Coordinates:</b> {point.latitude:.6f}, {point.longitude:.6f}<br>"
        f"<b>Source:</b> <code>{_esc(point.source)}</code><br>"
        f"<b>Timestamp:</b> {_esc(point.timestamp)}"
        f"{extra_html}"
        "</div>"
    )


def _compute_center_and_zoom(
    points: list[LocationPoint],
    geofences: list[Geofence],
) -> tuple[list[float], int, list[list[float]] | None]:
    coords: list[list[float]] = [[p.latitude, p.longitude] for p in points]
    for gf in geofences:
        coords.append([gf.center_lat, gf.center_lon])

    if not coords:
        return [20.0, 0.0], 2, None

    avg_lat = sum(c[0] for c in coords) / len(coords)
    avg_lon = sum(c[1] for c in coords) / len(coords)
    if len(coords) == 1:
        return [avg_lat, avg_lon], 13, None

    lats = [c[0] for c in coords]
    lons = [c[1] for c in coords]
    bounds = [[min(lats), min(lons)], [max(lats), max(lons)]]
    return [avg_lat, avg_lon], 13, bounds


def build_tracking_map(
    locations: Iterable[LocationPoint],
    geofences: Iterable[Geofence] = (),
    alerts: Iterable[GeofenceAlert] = (),
    default_tiles: str = "OpenStreetMap",
    animate_route: bool = True,
) -> folium.Map:
    """Create an interactive Folium map displaying markers, routes, geofences, and alerts."""
    points = list(locations)
    fence_list = list(geofences)
    alert_list = list(alerts)
    summary = compute_route_summary(points)

    center, zoom, bounds = _compute_center_and_zoom(points, fence_list)
    fmap = folium.Map(location=center, zoom_start=zoom, tiles=default_tiles, control_scale=True)

    folium.TileLayer("Esri.WorldImagery", name="Satellite (Esri)").add_to(fmap)
    folium.TileLayer("OpenTopoMap", name="Terrain (OpenTopoMap)").add_to(fmap)

    # 1. Tracking Route Layer
    route_group = folium.FeatureGroup(name="Tracking Route", show=True)
    if len(points) >= 2:
        route_coords = [[p.latitude, p.longitude] for p in points]
        folium.PolyLine(
            locations=route_coords,
            color="#2563eb",
            weight=4,
            opacity=0.8,
            tooltip=f"Route: {summary.total_distance_km:.2f} km ({len(points)} points)",
        ).add_to(route_group)
        if animate_route:
            AntPath(
                locations=route_coords,
                delay=900,
                weight=3,
                color="#38bdf8",
                pulse_color="#1d4ed8",
                dash_array=[10, 20],
            ).add_to(route_group)
    route_group.add_to(fmap)

    # 2. Location Markers Layer
    markers_group = folium.FeatureGroup(name="Location Markers", show=True)
    total_pts = len(points)
    for idx, pt in enumerate(points):
        is_first = idx == 0 and total_pts > 1
        is_latest = idx == total_pts - 1

        if is_latest:
            label = f"Current Position (#{pt.id or idx + 1})"
            icon = folium.Icon(color="red", icon="crosshairs", prefix="fa")
            folium.CircleMarker(
                location=[pt.latitude, pt.longitude],
                radius=14,
                color="#ef4444",
                fill=True,
                fill_color="#ef4444",
                fill_opacity=0.22,
                weight=2,
            ).add_to(markers_group)
        elif is_first:
            label = f"Route Start (#{pt.id or idx + 1})"
            icon = folium.Icon(color="green", icon="play", prefix="fa")
        else:
            label = f"Waypoint #{pt.id or idx + 1}"
            color = SOURCE_COLORS.get(pt.source.lower(), "blue")
            icon = folium.Icon(color=color, icon="map-pin", prefix="fa")

        tooltip_text = f"{label}: {pt.city}, {pt.country} ({pt.latitude:.4f}, {pt.longitude:.4f})"
        folium.Marker(
            location=[pt.latitude, pt.longitude],
            popup=folium.Popup(_format_location_popup(pt, label), max_width=280),
            tooltip=tooltip_text,
            icon=icon,
        ).add_to(markers_group)
    markers_group.add_to(fmap)

    # 3. Geofence Zones Layer
    geofence_group = folium.FeatureGroup(name="Geofence Zones", show=True)
    latest_pt = points[-1] if points else None
    for gf in fence_list:
        if not gf.enabled:
            stroke_color = "#64748b"
            fill_color = "#94a3b8"
            status_label = "Disabled"
        elif latest_pt is not None:
            dist = haversine_distance_m(
                latest_pt.latitude, latest_pt.longitude, gf.center_lat, gf.center_lon
            )
            inside = dist <= gf.radius_m
            stroke_color = "#16a34a" if inside else "#dc2626"
            fill_color = "#22c55e" if inside else "#ef4444"
            status_label = f"{'INSIDE' if inside else 'OUTSIDE'} ({dist:.0f} m from center)"
        else:
            stroke_color = "#0284c7"
            fill_color = "#38bdf8"
            status_label = "Active (no points yet)"

        gf_popup = (
            "<div style='font-family: system-ui, sans-serif; font-size: 12px; min-width: 190px;'>"
            f"<div style='font-weight: 700; font-size: 13px;'>Geofence: {_esc(gf.name)}</div>"
            f"<b>Center:</b> {gf.center_lat:.6f}, {gf.center_lon:.6f}<br>"
            f"<b>Radius:</b> {gf.radius_m:.0f} m<br>"
            f"<b>Trigger:</b> {_esc(gf.alert_on)}<br>"
            f"<b>Status:</b> {_esc(status_label)}"
            "</div>"
        )
        folium.Circle(
            location=[gf.center_lat, gf.center_lon],
            radius=gf.radius_m,
            color=stroke_color,
            weight=2,
            fill=True,
            fill_color=fill_color,
            fill_opacity=0.14,
            popup=folium.Popup(gf_popup, max_width=260),
            tooltip=f"Geofence: {gf.name} ({gf.radius_m:.0f}m) — {status_label}",
        ).add_to(geofence_group)

        folium.CircleMarker(
            location=[gf.center_lat, gf.center_lon],
            radius=4,
            color=stroke_color,
            fill=True,
            fill_color=stroke_color,
            fill_opacity=0.9,
            tooltip=f"{gf.name} Center",
        ).add_to(geofence_group)
    geofence_group.add_to(fmap)

    # 4. Geofence Breach / Alert Markers Layer
    alerts_group = folium.FeatureGroup(name="Geofence Alerts", show=True)
    for alert in alert_list:
        badge_color = "orange" if alert.event_type == "EXITED" else "lightgreen"
        alert_popup = (
            "<div style='font-family: system-ui, sans-serif; font-size: 12px; min-width: 200px;'>"
            f"<div style='font-weight: 700; color: #b91c1c;'>{_esc(alert.event_type)}: {_esc(alert.geofence_name)}</div>"
            f"<b>Location:</b> {_esc(alert.city)}, {_esc(alert.country)}<br>"
            f"<b>Coordinates:</b> {alert.latitude:.6f}, {alert.longitude:.6f}<br>"
            f"<b>Distance from center:</b> {alert.distance_m:.1f} m<br>"
            f"<b>Time:</b> {_esc(alert.timestamp)}"
            "</div>"
        )
        folium.Marker(
            location=[alert.latitude, alert.longitude],
            popup=folium.Popup(alert_popup, max_width=260),
            tooltip=f"{alert.event_type} '{alert.geofence_name}' @ {alert.timestamp}",
            icon=folium.Icon(color=badge_color, icon="bell", prefix="fa"),
        ).add_to(alerts_group)
    alerts_group.add_to(fmap)

    # Controls & Map Plugins
    Fullscreen(position="topleft").add_to(fmap)
    MeasureControl(position="bottomleft", primary_length_unit="meters").add_to(fmap)
    MiniMap(toggle_display=True, position="bottomright").add_to(fmap)
    folium.LayerControl(collapsed=False).add_to(fmap)

    # Compact HUD Summary Overlay
    latest_text = (
        f"{_esc(latest_pt.city)}, {_esc(latest_pt.country)} "
        f"({latest_pt.latitude:.4f}, {latest_pt.longitude:.4f})"
        if latest_pt
        else "No locations logged yet"
    )
    hud_html = (
        "<div style='position: fixed; bottom: 18px; left: 18px; z-index: 9999; "
        "background: rgba(15, 23, 42, 0.88); color: #f8fafc; padding: 10px 14px; "
        "border-radius: 10px; font-family: system-ui, sans-serif; font-size: 12px; "
        "box-shadow: 0 4px 14px rgba(0,0,0,0.3); max-width: 310px;'>"
        "<div style='font-weight: 700; font-size: 13px; margin-bottom: 4px; color: #38bdf8;'>"
        "Location Tracker HUD</div>"
        f"<div><b>Latest:</b> {latest_text}</div>"
        f"<div><b>Waypoints:</b> {summary.point_count} &bull; "
        f"<b>Distance:</b> {summary.total_distance_km:.2f} km</div>"
        f"<div><b>Geofences:</b> {len(fence_list)} &bull; "
        f"<b>Alerts:</b> {len(alert_list)}</div>"
        "</div>"
    )
    fmap.get_root().html.add_child(folium.Element(hud_html))

    if bounds is not None and (
        abs(bounds[0][0] - bounds[1][0]) > 1e-5 or abs(bounds[0][1] - bounds[1][1]) > 1e-5
    ):
        fmap.fit_bounds(bounds, padding=(35, 35))

    return fmap


def render_map_html(
    locations: Iterable[LocationPoint],
    geofences: Iterable[Geofence] = (),
    alerts: Iterable[GeofenceAlert] = (),
    default_tiles: str = "OpenStreetMap",
    animate_route: bool = True,
) -> str:
    """Build a Folium map and return its full standalone HTML string."""
    fmap = build_tracking_map(
        locations=locations,
        geofences=geofences,
        alerts=alerts,
        default_tiles=default_tiles,
        animate_route=animate_route,
    )
    return fmap.get_root().render()


def save_map_html(
    output_path: str | Path,
    locations: Iterable[LocationPoint],
    geofences: Iterable[Geofence] = (),
    alerts: Iterable[GeofenceAlert] = (),
    default_tiles: str = "OpenStreetMap",
    animate_route: bool = True,
) -> Path:
    """Build a Folium map and save it to an HTML file on disk."""
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    html_content = render_map_html(
        locations=locations,
        geofences=geofences,
        alerts=alerts,
        default_tiles=default_tiles,
        animate_route=animate_route,
    )
    path.write_text(html_content, encoding="utf-8")
    return path
