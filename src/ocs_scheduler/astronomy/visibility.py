# 检查整个观测时段的目标高度、大气质量和日月限制。
"""Sample the full interval, sharing vectorized sky calculations across a planning grid."""

from datetime import datetime, timedelta
from functools import lru_cache
from math import ceil

import numpy as np
from astropy import units as u
from astropy.coordinates import AltAz, EarthLocation, get_body, get_sun
from astropy.time import Time
from astropy.utils import iers

from ..models import ObservationRequest, Site
from .pointing import icrs_target

iers.conf.auto_download = False
iers.conf.auto_max_age = None


# 缓存同一站点和采样时刻的地平坐标系及日月位置。
@lru_cache(maxsize=64)
def _sky(site: Site, times: tuple[datetime, ...], moon: bool):
    location = EarthLocation.from_geodetic(
        site.lon * u.deg, site.lat * u.deg, site.elevation_m * u.m
    )
    t = Time(list(times))
    frame = AltAz(obstime=t, location=location)
    return (
        frame,
        get_sun(t).transform_to(frame),
        get_body("moon", t, location).transform_to(frame) if moon else None,
    )


# 逐个采样点判断目标是否满足全部天文限制。
def visible_points(request: ObservationRequest, site: Site, times: tuple[datetime, ...]):
    frame, sun, moon = _sky(site, times, request.min_moon_sep > 0 or request.max_moon_phase < 1)
    target = icrs_target(request.ra, request.dec).transform_to(frame)
    ok = (
        (target.alt.deg >= request.min_alt)
        & (target.alt.deg <= site.max_alt)
        & (target.secz.value >= 1)
        & (target.secz.value <= request.max_airmass)
        & (sun.alt.deg <= site.max_sun_alt)
    )
    if moon is not None:
        ok &= target.separation(moon).deg >= request.min_moon_sep
        if request.max_moon_phase < 1:
            elongation = sun.separation(moon).rad
            phase = np.arctan2(
                sun.distance * np.sin(elongation), moon.distance - sun.distance * np.cos(elongation)
            )
            ok &= (1 + np.cos(phase)) / 2 <= request.max_moon_phase
    return np.asarray(ok)


# 对包含起止时刻的观测区间采样，要求所有采样点均可观测。
def visible(request: ObservationRequest, site: Site, start: datetime, span: timedelta) -> bool:
    n = max(1, ceil(span.total_seconds() / 60))
    times = tuple(start + span * i / n for i in range(n + 1))
    return bool(visible_points(request, site, times).all())
