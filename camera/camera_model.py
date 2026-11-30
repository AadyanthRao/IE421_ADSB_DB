"""Camera model for checking ADS-B positions against what a camera sees.

Chain:  WGS-84 lat / lon / height  ->  ECEF  ->  local ENU at the camera
        ->  camera frame (x right, y down, z forward)  ->  pixel (u, v)

A camera is described by a small JSON file (see camera/example_camera.json):

    {
      "name": "window_east",
      "lat": 41.5521, "lon": -88.0628,  # where the lens is
      "height_m": 210.0,                # lens height above the WGS-84 ellipsoid
      "yaw_deg": 60.0,                  # where the optical axis points, degrees clockwise from true north
      "pitch_deg": 8.0,                 # optical axis elevation above the horizon
      "roll_deg": 0.0,                  # rotation about the optical axis (positive = image turns clockwise)
      "width_px": 1920, "height_px": 1080,
      "hfov_deg": 62.0,                 # horizontal field of view
      "k1": 0.0, "k2": 0.0              # radial distortion (OpenCV convention), 0 if unknown
    }

Heights: ADS-B "altitude" is barometric pressure altitude, not geometric
height. Where the aircraft also reports the GNSS-minus-baro difference (in
its velocity messages, velocity.gnss_baro_diff_ft) we add it, which gives
height above the ellipsoid, the same reference as height_m. Otherwise a
local QNH correction (about 27 ft per hPa) is applied if given. Phone GPS
apps usually show height above mean sea level: add the geoid separation
(about -33 m around Chicago, i.e. ellipsoid = MSL - 33 m) for height_m.
"""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, replace

import numpy as np

# WGS-84
_A = 6378137.0
_F = 1 / 298.257223563
_E2 = _F * (2 - _F)
FT = 0.3048


def geodetic_to_ecef(lat_deg, lon_deg, h_m):
    lat, lon = np.radians(lat_deg), np.radians(lon_deg)
    n = _A / np.sqrt(1 - _E2 * np.sin(lat) ** 2)
    x = (n + h_m) * np.cos(lat) * np.cos(lon)
    y = (n + h_m) * np.cos(lat) * np.sin(lon)
    z = (n * (1 - _E2) + h_m) * np.sin(lat)
    return np.stack([x, y, z], axis=-1)


def ecef_to_geodetic(xyz):
    """Bowring's method, accurate to well under a millimetre for aircraft heights."""
    x, y, z = xyz[..., 0], xyz[..., 1], xyz[..., 2]
    b = _A * (1 - _F)
    ep2 = (_A ** 2 - b ** 2) / b ** 2
    p = np.hypot(x, y)
    th = np.arctan2(z * _A, p * b)
    lat = np.arctan2(z + ep2 * b * np.sin(th) ** 3, p - _E2 * _A * np.cos(th) ** 3)
    lon = np.arctan2(y, x)
    n = _A / np.sqrt(1 - _E2 * np.sin(lat) ** 2)
    h = p / np.cos(lat) - n
    return np.degrees(lat), np.degrees(lon), h


def enu_basis(lat_deg, lon_deg):
    """Rows: east, north, up unit vectors in ECEF."""
    lat, lon = math.radians(lat_deg), math.radians(lon_deg)
    e = np.array([-math.sin(lon), math.cos(lon), 0.0])
    n = np.array([-math.sin(lat) * math.cos(lon), -math.sin(lat) * math.sin(lon), math.cos(lat)])
    u = np.array([math.cos(lat) * math.cos(lon), math.cos(lat) * math.sin(lon), math.sin(lat)])
    return np.stack([e, n, u])


@dataclass(frozen=True)
class Camera:
    name: str
    lat: float
    lon: float
    height_m: float
    yaw_deg: float
    pitch_deg: float
    roll_deg: float
    width_px: int
    height_px: int
    hfov_deg: float
    k1: float = 0.0
    k2: float = 0.0

    # ---- construction -----------------------------------------------------
    @staticmethod
    def load(path: str) -> "Camera":
        with open(path) as f:
            d = json.load(f)
        fields = Camera.__dataclass_fields__
        return Camera(**{k: v for k, v in d.items() if k in fields})

    def save(self, path: str) -> None:
        with open(path, "w") as f:
            json.dump(asdict(self), f, indent=2)

    def with_pose(self, yaw, pitch, roll, hfov=None) -> "Camera":
        return replace(self, yaw_deg=float(yaw), pitch_deg=float(pitch), roll_deg=float(roll),
                       hfov_deg=float(self.hfov_deg if hfov is None else hfov))

    # ---- geometry ---------------------------------------------------------
    @property
    def focal_px(self) -> float:
        return (self.width_px / 2) / math.tan(math.radians(self.hfov_deg) / 2)

    @property
    def vfov_deg(self) -> float:
        return math.degrees(2 * math.atan((self.height_px / 2) / self.focal_px))

    def rotation(self) -> np.ndarray:
        """3x3 matrix taking ENU vectors at the camera to camera-frame vectors."""
        az, el, ro = (math.radians(a) for a in (self.yaw_deg, self.pitch_deg, self.roll_deg))
        f = np.array([math.sin(az) * math.cos(el), math.cos(az) * math.cos(el), math.sin(el)])
        r0 = np.array([math.cos(az), -math.sin(az), 0.0])
        u0 = np.cross(r0, f)
        r = r0 * math.cos(ro) + u0 * math.sin(ro)
        u = -r0 * math.sin(ro) + u0 * math.cos(ro)
        return np.stack([r, -u, f])

    def enu(self, lat, lon, h_m):
        """ENU coordinates (m) of points relative to the camera."""
        d = geodetic_to_ecef(np.asarray(lat, float), np.asarray(lon, float), np.asarray(h_m, float)) - \
            geodetic_to_ecef(self.lat, self.lon, self.height_m)
        return d @ enu_basis(self.lat, self.lon).T

    def project(self, lat, lon, h_m):
        """Pixel coordinates and viewing geometry of points.

        Returns a dict of arrays: u, v (pixels, origin top-left), in_frame,
        range_m, az_deg (clockwise from north), el_deg (above horizon)."""
        enu = self.enu(lat, lon, h_m)
        cam = enu @ self.rotation().T
        z = cam[..., 2]
        with np.errstate(divide="ignore", invalid="ignore"):
            xn, yn = cam[..., 0] / z, cam[..., 1] / z
        r2 = xn * xn + yn * yn
        dist = 1 + self.k1 * r2 + self.k2 * r2 * r2
        fpx = self.focal_px
        u = self.width_px / 2 + fpx * xn * dist
        v = self.height_px / 2 + fpx * yn * dist
        rng = np.linalg.norm(enu, axis=-1)
        in_frame = (z > 0) & (u >= 0) & (u < self.width_px) & (v >= 0) & (v < self.height_px)
        return {
            "u": u, "v": v, "in_frame": in_frame, "range_m": rng,
            "az_deg": np.degrees(np.arctan2(enu[..., 0], enu[..., 1])) % 360,
            "el_deg": np.degrees(np.arcsin(np.clip(enu[..., 2] / np.maximum(rng, 1e-9), -1, 1))),
        }

    def pixel_ray(self, u, v):
        """Unit direction (in ECEF) of the ray through pixel (u, v).
        Distortion is undone by fixed-point iteration."""
        fpx = self.focal_px
        xd, yd = (np.asarray(u, float) - self.width_px / 2) / fpx, (np.asarray(v, float) - self.height_px / 2) / fpx
        xn, yn = xd.copy(), yd.copy()
        for _ in range(10):
            r2 = xn * xn + yn * yn
            dist = 1 + self.k1 * r2 + self.k2 * r2 * r2
            xn, yn = xd / dist, yd / dist
        cam = np.stack([xn, yn, np.ones_like(xn)], axis=-1)
        cam /= np.linalg.norm(cam, axis=-1, keepdims=True)
        enu = cam @ self.rotation()  # inverse rotation (orthonormal)
        return enu @ enu_basis(self.lat, self.lon)

    @property
    def ecef(self) -> np.ndarray:
        return geodetic_to_ecef(self.lat, self.lon, self.height_m)


def triangulate(cameras: list[Camera], pixels: list[tuple[float, float]]):
    """Least-squares intersection of the rays from two or more cameras that
    see the same aircraft. Returns (lat, lon, h_m, rms_miss_m), where
    rms_miss_m is how far the rays pass from the solution (a consistency check:
    large values mean the detections are not the same object, or a camera's
    pose is off)."""
    a = np.zeros((3, 3))
    b = np.zeros(3)
    rays = []
    for cam, (u, v) in zip(cameras, pixels):
        d = cam.pixel_ray(u, v)
        p = cam.ecef
        m = np.eye(3) - np.outer(d, d)
        a += m
        b += m @ p
        rays.append((p, d))
    x = np.linalg.solve(a, b)
    miss = [np.linalg.norm((np.eye(3) - np.outer(d, d)) @ (x - p)) for p, d in rays]
    lat, lon, h = ecef_to_geodetic(x)
    return float(lat), float(lon), float(h), float(np.sqrt(np.mean(np.square(miss))))


def geometric_height_m(alt_ft, gnss_baro_diff_ft=None, qnh_hpa=1013.25):
    """Best estimate of height above the WGS-84 ellipsoid from an ADS-B
    barometric altitude: + GNSS-baro difference when the aircraft reports it,
    otherwise a QNH correction (27 ft per hPa above standard)."""
    alt_ft = np.asarray(alt_ft, float)
    if gnss_baro_diff_ft is not None:
        diff = np.asarray(gnss_baro_diff_ft, float)
        qnh = (qnh_hpa - 1013.25) * 27.0
        return np.where(np.isfinite(diff), alt_ft + diff, alt_ft + qnh) * FT
    return (alt_ft + (qnh_hpa - 1013.25) * 27.0) * FT


# Typical wingspans by ADS-B emitter category, for the expected size in pixels.
WINGSPAN_M = {"A1": 11.0, "A2": 18.0, "A3": 34.0, "A4": 38.0, "A5": 60.0, "A6": 12.0, "A7": 12.0,
              "B1": 15.0, "B4": 9.0, "B6": 3.0}


def expected_size_px(cam: Camera, range_m, category=None):
    span = np.array([WINGSPAN_M.get(c, 30.0) if isinstance(c, str) else 30.0 for c in
                     (category if category is not None else [None] * np.size(range_m))])
    return cam.focal_px * span / np.maximum(np.asarray(range_m, float), 1.0)
