from dataclasses import dataclass
import math
from typing import Optional

EARTH_RADIUS_METERS = 6_371_000.0


@dataclass
class GeofenceResult:
    passed: bool
    distance_meters: Optional[float]
    radius_meters: float
    message: str


def calculate_distance_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Compute great-circle distance in meters using the Haversine formula."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lon2 - lon1)

    a = (
        math.sin(delta_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(delta_lambda / 2.0) ** 2
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))
    return EARTH_RADIUS_METERS * c


def verify_geofence(
    student_lat: Optional[float],
    student_lon: Optional[float],
    campus_lat: Optional[float],
    campus_lon: Optional[float],
    radius_meters: float,
    enabled: bool = True,
) -> GeofenceResult:
    """
    Validate student browser coordinates against the configured campus geofence.

    Note: Browser geolocation relies on device GPS/Wi-Fi/IP estimation and can vary in
    accuracy; it serves as an additional attendance validation layer rather than absolute proof.
    """
    if not enabled:
        return GeofenceResult(
            passed=True,
            distance_meters=None,
            radius_meters=float(radius_meters),
            message="Geofence check bypassed (disabled by administrator).",
        )

    if campus_lat is None or campus_lon is None:
        return GeofenceResult(
            passed=False,
            distance_meters=None,
            radius_meters=float(radius_meters),
            message=(
                "Campus geofence location is not configured yet. Please ask the administrator "
                "to set the university campus GPS coordinates in Geofence & AI Settings."
            ),
        )

    if student_lat is None or student_lon is None:
        return GeofenceResult(
            passed=False,
            distance_meters=None,
            radius_meters=float(radius_meters),
            message="Location data is required. Please allow browser location access and try again.",
        )

    try:
        lat = float(student_lat)
        lon = float(student_lon)
        c_lat = float(campus_lat)
        c_lon = float(campus_lon)
    except (TypeError, ValueError):
        return GeofenceResult(
            passed=False,
            distance_meters=None,
            radius_meters=float(radius_meters),
            message="Invalid GPS coordinates received from browser.",
        )

    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return GeofenceResult(
            passed=False,
            distance_meters=None,
            radius_meters=float(radius_meters),
            message="GPS coordinates are out of valid latitude/longitude bounds.",
        )

    if not (-90.0 <= c_lat <= 90.0 and -180.0 <= c_lon <= 180.0):
        return GeofenceResult(
            passed=False,
            distance_meters=None,
            radius_meters=float(radius_meters),
            message="Configured campus coordinates are out of valid bounds.",
        )

    distance = calculate_distance_meters(lat, lon, c_lat, c_lon)
    rounded_dist = round(distance, 1)

    if distance <= float(radius_meters):
        return GeofenceResult(
            passed=True,
            distance_meters=rounded_dist,
            radius_meters=float(radius_meters),
            message=f"Inside campus boundary ({rounded_dist}m from campus center, limit {int(radius_meters)}m).",
        )

    return GeofenceResult(
        passed=False,
        distance_meters=rounded_dist,
        radius_meters=float(radius_meters),
        message=(
            f"Location rejected: you are {rounded_dist}m from campus center "
            f"(maximum allowed radius is {int(radius_meters)}m)."
        ),
    )
