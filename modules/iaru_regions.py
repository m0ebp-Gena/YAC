"""Shared approximate IARU regions for decoder filters."""
from math import degrees

from modules.ft_decode_filter import grid_center


def position_region(lat, lon):
    """Classify a position using approximate IARU boundary lines A, B and C."""
    def boundary(points):
        for (low, west), (high, east) in zip(points, points[1:]):
            if low <= lat <= high:
                return west + (east - west) * (lat - low) / (high - low)
        return points[-1][1]

    line_a = boundary(((-90, 60), (23.44, 60), (40, 40), (90, 40)))
    line_b = boundary(((-90, -20), (-10, -20), (40, -50), (72, -10), (90, -10)))
    line_c = boundary(((-90, 240), (10, 240), (10.01, 190), (50, 165),
                       (65.5, 191), (90, 191)))
    if line_b <= lon <= line_a:
        return 1
    east = lon % 360
    if line_a < east < line_c:
        return 1 if lat >= 50 else 3
    return 2


def station_region(locator, fallback=None):
    if isinstance(locator, str) and (center := grid_center(locator.strip())):
        return position_region(*map(degrees, center))
    return fallback


def region_label(label, region):
    return label('l556') if region is None else label('l557', region=region)
