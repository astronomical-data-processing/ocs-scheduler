# 借助 Astropy 计算恒星和火星在观测站的地平坐标。
"""Convert an ICRS catalog position or Mars to unrefracted local azimuth and altitude."""

import argparse
from datetime import datetime
from math import atan, atan2, hypot, isfinite

from astropy import units as u
from astropy.coordinates import (
    AltAz,
    Distance,
    EarthLocation,
    SkyCoord,
    get_body,
    solar_system_ephemeris,
)
from astropy.time import Time
from astropy.utils import iers


# 将以度为单位的赤经和赤纬转换为 ICRS 目标。
def icrs_target(ra: float, dec: float) -> SkyCoord:
    """Interpret the scheduler's fixed target coordinates as ICRS decimal degrees."""
    return SkyCoord(ra=ra * u.deg, dec=dec * u.deg, frame="icrs")


# 将带运动信息的星表坐标推进到观测时刻。
def _propagate(
    star: SkyCoord,
    time: Time,
    epoch: float,
    pm_ra_cosdec: float,
    pm_dec: float,
    parallax: float | None,
    radial_velocity: float | None,
) -> SkyCoord:
    """Propagate in ICRS, keeping distance for the subsequent topocentric transform."""
    if parallax is None:
        if radial_velocity not in (None, 0):
            raise ValueError("非零视向速度需要提供正视差")
        if not (pm_ra_cosdec or pm_dec):
            return star
        # Without a distance, use linear tangent-plane motion at zero radial velocity.
        # This avoids inventing a physical distance or dividing by cos(dec) near a pole.
        years = (time.tt - Time(epoch, format="jyear", scale="tt")).to_value(u.yr)
        speed = (hypot(pm_ra_cosdec, pm_dec) * u.mas).to_value(u.rad)
        return star.directional_offset_by(
            atan2(pm_ra_cosdec, pm_dec) * u.rad, atan(speed * years) * u.rad
        )

    if parallax <= 0:
        raise ValueError("视差必须大于零，距离未知时请省略 parallax")
    distance = Distance(parallax=parallax * u.mas)
    if not (pm_ra_cosdec or pm_dec or radial_velocity):
        return SkyCoord(star.ra, star.dec, distance=distance, frame="icrs")
    catalog = SkyCoord(
        star.ra,
        star.dec,
        frame="icrs",
        distance=distance,
        obstime=Time(epoch, format="jyear", scale="tt"),
        pm_ra_cosdec=pm_ra_cosdec * u.mas / u.yr,
        pm_dec=pm_dec * u.mas / u.yr,
        radial_velocity=(radial_velocity or 0.0) * u.km / u.s,
    )
    moved = catalog.apply_space_motion(new_obstime=time)
    return SkyCoord(moved.ra, moved.dec, distance=moved.distance, frame="icrs")


# 计算给定时刻和地点的目标方位角与高度角。
def radec_to_altaz(
    ra: float,
    dec: float,
    longitude: float,
    latitude: float,
    obstime: datetime,
    *,
    epoch: float = 2000.0,
    pm_ra_cosdec: float = 0.0,
    pm_dec: float = 0.0,
    parallax: float | None = None,
    radial_velocity: float | None = None,
    elevation: float = 0.0,
) -> tuple[float, float]:
    """Return (azimuth east of north, altitude) in degrees, including below the horizon.

    RA, Dec and site angles are degrees (east positive). Supply an aware datetime.
    Epoch is a Julian year (TT). Proper motions are mas/yr (RA includes cos Dec).
    Parallax is in mas, radial velocity in km/s (positive receding), elevation
    in metres above the WGS84 ellipsoid. No atmospheric refraction.
    """
    for name, value, limit in (
        ("dec", dec, 90),
        ("longitude", longitude, 180),
        ("latitude", latitude, 90),
    ):
        if not -limit <= value <= limit:
            raise ValueError(f"{name} 超出范围 [-{limit}, {limit}]")
    if not 0 <= ra < 360:
        raise ValueError("ra 超出范围 [0, 360)")
    if obstime.utcoffset() is None:
        raise ValueError("观测时间必须标明时区，例如 2026-12-28T12:00:00Z")

    for name, value in (
        ("epoch", epoch),
        ("pm_ra_cosdec", pm_ra_cosdec),
        ("pm_dec", pm_dec),
        ("elevation", elevation),
        ("parallax", parallax),
        ("radial_velocity", radial_velocity),
    ):
        if value is not None and not isfinite(value):
            raise ValueError(f"{name} 必须是有限数值")
    time = Time(obstime)
    star = _propagate(
        icrs_target(ra, dec), time, epoch, pm_ra_cosdec, pm_dec, parallax, radial_velocity
    )
    return _horizontal(star, longitude, latitude, time, elevation)


# 根据观测时刻和站址计算火星的地平位置。
def mars_to_altaz(
    longitude: float,
    latitude: float,
    obstime: datetime,
    *,
    elevation: float = 0.0,
    bsp: str | None = None,
) -> tuple[float, float]:
    """Unrefracted topocentric Mars direction using a local kernel or built-in ephemeris."""
    from pathlib import Path

    if not -180 <= longitude <= 180 or not -90 <= latitude <= 90 or not isfinite(elevation):
        raise ValueError("台址参数无效")
    if obstime.utcoffset() is None:
        raise ValueError("观测时间必须标明时区")
    ephemeris = "builtin" if bsp is None else str(Path(bsp).resolve(strict=True))
    with solar_system_ephemeris.set(ephemeris):
        return _horizontal("mars", longitude, latitude, Time(obstime), elevation)


# 将目标转换到观测站的地平坐标系并提取角度。
def _horizontal(
    target: SkyCoord | str, longitude: float, latitude: float, time: Time, elevation: float
) -> tuple[float, float]:
    site = EarthLocation.from_geodetic(longitude * u.deg, latitude * u.deg, elevation * u.m)
    frame = AltAz(obstime=time, location=site, pressure=0 * u.hPa)
    # Use the installed Earth orientation tables, as in the scheduler.
    with iers.conf.set_temp("auto_download", False), iers.conf.set_temp("auto_max_age", None):
        if isinstance(target, str):
            target = get_body(target, time, location=site)
        position = target.transform_to(frame)
    az, alt = float(position.az.deg), float(position.alt.deg)
    if not (isfinite(az) and isfinite(alt)):
        raise ValueError("坐标转换失败")
    if 90 - abs(alt) < 1e-10:
        raise ValueError("天顶或天底的方位角无定义")
    return az % 360, alt


# 解析命令行参数并输出目标指向计算结果。
def main() -> None:
    parser = argparse.ArgumentParser(description="ICRS 坐标或火星星历转地平坐标，角度单位均为度")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--body", choices=["mars"], help="按星历计算火星位置")
    parser.add_argument("--bsp", help="火星计算使用的本地 JPL 星历路径")
    source.add_argument("--ra", type=float, help="赤经 [0, 360)")
    parser.add_argument("--dec", type=float, help="赤纬，北正南负")
    parser.add_argument("--longitude", "--lon", type=float, required=True, help="经度，东正西负")
    parser.add_argument("--latitude", "--lat", type=float, required=True, help="纬度，北正南负")
    parser.add_argument(
        "--obstime",
        "--utc",
        type=datetime.fromisoformat,
        required=True,
        help="带时区的观测时间，例如 2026-12-28T12:00:00Z",
    )
    parser.add_argument(
        "--epoch", type=float, default=2000.0, help="位置参考历元，儒略年，默认 2000.0"
    )
    parser.add_argument(
        "--pm-ra-cosdec", "--pmra", type=float, default=0.0, help="赤经自行乘 cos(Dec)，mas/yr"
    )
    parser.add_argument("--pm-dec", "--pmdec", type=float, default=0.0, help="赤纬自行，mas/yr")
    parser.add_argument("--parallax", type=float, help="正的周年视差，mas")
    parser.add_argument(
        "--radial-velocity", "--rv", type=float, help="视向速度，km/s，远离为正，非零需提供视差"
    )
    parser.add_argument("--elevation", "--height", type=float, default=0.0, help="WGS84 椭球高，米")
    args = parser.parse_args()
    try:
        options = vars(args).copy()
        body = options.pop("body")
        bsp = options.pop("bsp")
        if body:
            if (
                args.dec is not None
                or args.epoch != 2000
                or args.pm_ra_cosdec
                or args.pm_dec
                or args.parallax is not None
                or args.radial_velocity is not None
            ):
                parser.error("--body 不能和恒星参数一起使用")
            az, alt = mars_to_altaz(
                args.longitude, args.latitude, args.obstime, elevation=args.elevation, bsp=bsp
            )
        else:
            if args.dec is None or bsp is not None:
                parser.error("--ra 必须配合 --dec 使用，不能指定 --bsp")
            az, alt = radec_to_altaz(**options)
    except (ValueError, OSError) as exc:
        parser.error(str(exc))
    print(f"Az = {az:.6f}°  Alt = {alt:.6f}°")


if __name__ == "__main__":
    main()
