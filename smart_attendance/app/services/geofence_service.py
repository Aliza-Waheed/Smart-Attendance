import math
from dataclasses import dataclass

EARTH_RADIUS_METERS = 6_371_000.0


@dataclass
class GeofenceResult:
    passed: bool
    distance_meters: float | None
    radius_meters: float
    message: str
    error_category: str | None = None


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
    student_lat: float | str | None,
    student_lon: float | str | None,
    campus_lat: float | None,
    campus_lon: float | None,
    radius_meters: float,
    enabled: bool = True,
    gps_accuracy_meters: float | str | None = None,
    max_accuracy_meters: float | None = None,
    zone_name: str = "campus",
) -> GeofenceResult:
    """
    Validate student browser coordinates (and GPS accuracy when supplied) against
    the configured classroom or campus geofence.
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
            error_category="geofence_unconfigured",
            message=(
                "Campus/classroom geofence location is not configured yet. Please ask the administrator "
                "to set GPS coordinates in Classrooms or Geofence & AI Settings."
            ),
        )

    if student_lat is None or student_lon is None:
        return GeofenceResult(
            passed=False,
            distance_meters=None,
            radius_meters=float(radius_meters),
            error_category="location_missing",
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
            error_category="location_missing",
            message="Invalid GPS coordinates received from browser.",
        )

    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return GeofenceResult(
            passed=False,
            distance_meters=None,
            radius_meters=float(radius_meters),
            error_category="location_missing",
            message="GPS coordinates are out of valid latitude/longitude bounds.",
        )

    if not (-90.0 <= c_lat <= 90.0 and -180.0 <= c_lon <= 180.0):
        return GeofenceResult(
            passed=False,
            distance_meters=None,
            radius_meters=float(radius_meters),
            error_category="geofence_unconfigured",
            message="Configured geofence coordinates are out of valid bounds.",
        )

    distance = calculate_distance_meters(lat, lon, c_lat, c_lon)
    rounded_dist = round(distance, 1)

    # Check GPS accuracy if provided and a maximum accuracy threshold is active
    if gps_accuracy_meters not in (None, "") and max_accuracy_meters is not None:
        try:
            acc = float(gps_accuracy_meters)
            if acc > float(max_accuracy_meters):
                return GeofenceResult(
                    passed=False,
                    distance_meters=rounded_dist,
                    radius_meters=float(radius_meters),
                    error_category="poor_gps_accuracy",
                    message=(
                        f"Unreliable GPS accuracy (±{round(acc, 1)}m exceeds allowed ±{int(max_accuracy_meters)}m). "
                        "Enable High Accuracy GPS or move closer to a window and retry."
                    ),
                )
        except (TypeError, ValueError):
            pass

    if distance <= float(radius_meters):
        return GeofenceResult(
            passed=True,
            distance_meters=rounded_dist,
            radius_meters=float(radius_meters),
            message=f"Inside {zone_name} boundary ({rounded_dist}m from center, limit {int(radius_meters)}m).",
        )

    return GeofenceResult(
        passed=False,
        distance_meters=rounded_dist,
        radius_meters=float(radius_meters),
        error_category="outside_campus",
        message=(
            f"Location rejected: you are {rounded_dist}m from {zone_name} "
            f"(maximum allowed radius is {int(radius_meters)}m)."
        ),
    )
