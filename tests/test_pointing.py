# 用参考坐标、边界输入和命令行样例验证天文指向计算。
from datetime import UTC, datetime, timedelta, timezone

import pytest

from ocs_scheduler.astronomy.pointing import radec_to_altaz

NOON = datetime(2000, 1, 1, 12, tzinfo=UTC)


# 核对典型天球位置对应的地平几何关系。
@pytest.mark.parametrize(
    "ra, lon, az, alt",
    [
        (280.46, 0, 180, 60),
        (325.46, 0, 114.31, 40.17),
        (235.46, 0, 245.69, 40.17),
        (40.46, 120, 180, 60),
        (100.46, 0, 0, -40),
    ],
)
def test_sky_geometry(ra, lon, az, alt):
    # At noon UTC on 2000-01-01 Greenwich sidereal angle is about 280.46 deg.
    actual_az, actual_alt = radec_to_altaz(ra, 10, lon, 40, NOON)
    assert abs((actual_az - az + 180) % 360 - 180) < 0.05
    assert actual_alt == pytest.approx(alt, abs=0.05)


# 验证不同时区表示的同一时刻得到一致指向。
def test_same_instant():
    local = NOON.astimezone(timezone(timedelta(hours=8)))
    assert radec_to_altaz(90, 10, 120, 40, local) == pytest.approx(
        radec_to_altaz(90, 10, 120, 40, NOON)
    )


# 检查无效的指向计算输入会被拒绝。
@pytest.mark.parametrize(
    "args",
    [
        (360, 0, 0, 0, NOON),
        (0, -91, 0, 0, NOON),
        (0, 0, 181, 0, NOON),
        (0, 0, 0, float("nan"), NOON),
        (0, 0, 0, 0, NOON.replace(tzinfo=None)),
    ],
)
def test_invalid_input(args):
    with pytest.raises(ValueError):
        radec_to_altaz(*args)


# 确认可见性判断与指向计算采用相同的 ICRS 坐标。
def test_visibility_and_pointing_use_icrs(req, site, now):
    from astropy import units as u
    from astropy.coordinates import ICRS, AltAz, EarthLocation
    from astropy.time import Time

    from ocs_scheduler.astronomy.visibility import visible_points

    site = site.model_copy(update={"elevation_m": 0})
    frame = AltAz(
        location=EarthLocation.from_geodetic(site.lon * u.deg, site.lat * u.deg),
        obstime=Time(now),
    )
    expected = ICRS(ra=req.ra * u.deg, dec=req.dec * u.deg).transform_to(frame)
    # A 1 mas margin catches accidental reinterpretation as FK5 J2000.
    margin = 1 / 3_600_000
    az, alt = radec_to_altaz(req.ra, req.dec, site.lon, site.lat, now)
    assert (az, alt) == pytest.approx((expected.az.deg, expected.alt.deg), abs=margin)
    for offset, visible in [(-margin, True), (margin, False)]:
        target = req.model_copy(update={"min_alt": expected.alt.deg + offset, "min_moon_sep": 0})
        assert visible_points(target, site, (now,)).tolist() == [visible]


# 用 ERFA 独立核对从星表位置到观测方向的转换。
@pytest.mark.parametrize(
    "pm,px,rv",
    [(1000, 500, -140), (0, 500, 0), (1000, None, 0)],
)
def test_catalog_to_observed_against_erfa(pm, px, rv):
    """Cross-check the J2000 catalog against ERFA's direct observed-place routine."""
    from math import cos, degrees, radians

    import erfa
    from astropy import units as u
    from astropy.time import Time
    from astropy.utils import iers

    when = datetime(2024, 5, 20, 10, tzinfo=UTC)
    t = Time(when)
    with iers.conf.set_temp("auto_download", False):
        xp, yp = iers.earth_orientation_table.get().pm_xy(t)
        az, zd, *_ = erfa.atco13(
            radians(90),
            radians(10),
            radians(pm / 3600000) / cos(radians(10)),
            radians(-pm / 3600000),
            (px or 0) / 1000,
            rv,
            t.jd1,
            t.jd2,
            t.delta_ut1_utc,
            radians(120),
            radians(40),
            4200,
            xp.to_value(u.rad),
            yp.to_value(u.rad),
            0,
            0,
            0,
            0.5,
        )
    actual = radec_to_altaz(
        90,
        10,
        120,
        40,
        when,
        pm_ra_cosdec=pm,
        pm_dec=-pm,
        parallax=px,
        radial_velocity=rv,
        elevation=4200,
    )
    assert actual == pytest.approx((degrees(az), 90 - degrees(zd)), abs=0.2 / 3600000)


# 验证星表参考历元和站点海拔对指向计算的处理。
def test_reference_epoch_and_site_height():
    from astropy import units as u
    from astropy.coordinates import ICRS, AltAz, EarthLocation
    from astropy.time import Time

    t = Time("J2016.0")
    when = t.utc.to_datetime(UTC)
    site = EarthLocation.from_geodetic(120 * u.deg, 40 * u.deg, 4200 * u.m)
    ref = ICRS(ra=90 * u.deg, dec=10 * u.deg).transform_to(AltAz(location=site, obstime=t))
    actual = radec_to_altaz(90, 10, 120, 40, when, epoch=2016, pm_dec=500, elevation=4200)
    assert actual == pytest.approx((ref.az.deg, ref.alt.deg), abs=1e-10)


# 检查不合法的星表参数会被拒绝。
@pytest.mark.parametrize(
    "kwargs",
    [
        {"parallax": -1},
        {"parallax": 0},
        {"radial_velocity": 30},
        {"pm_ra_cosdec": float("nan")},
        {"epoch": float("inf")},
        {"elevation": float("nan")},
    ],
)
def test_invalid_catalog(kwargs):
    with pytest.raises(ValueError):
        radec_to_altaz(90, 10, 120, 40, NOON, **kwargs)


# 核对火星接近西方地平线时的方位和高度。
def test_mars_near_western_horizon():
    from ocs_scheduler.astronomy.pointing import mars_to_altaz

    when = datetime(2015, 3, 2, 12, tzinfo=UTC)
    az, alt = mars_to_altaz(120, 40, when, elevation=4200)
    # Built-in ephemeris should match the DE430 direction within 5 arcsec.
    assert (az, alt) == pytest.approx((273.647520, -0.058045), abs=5 / 3600)
    assert mars_to_altaz(120, 40, when - timedelta(minutes=1), elevation=4200)[1] > 0


# 从命令行调用指向工具并检查输出。
def test_azel_cli(monkeypatch, capsys):
    from ocs_scheduler.astronomy.pointing import main

    monkeypatch.setattr(
        "sys.argv",
        [
            "azel_astropy.py",
            "--utc",
            "2025-01-01T14:00:00.123Z",
            "--ra",
            "101.287155",
            "--dec",
            "-16.716116",
            "--lon",
            "116.4",
            "--lat",
            "39.9",
            "--height",
            "50",
            "--pmra",
            "-546",
            "--pmdec",
            "-1223",
            "--parallax",
            "379",
            "--rv",
            "-5",
        ],
    )
    main()
    az, alt = radec_to_altaz(
        101.287155,
        -16.716116,
        116.4,
        39.9,
        datetime(2025, 1, 1, 14, 0, 0, 123000, UTC),
        elevation=50,
        pm_ra_cosdec=-546,
        pm_dec=-1223,
        parallax=379,
        radial_velocity=-5,
    )
    assert capsys.readouterr().out == f"Az = {az:.6f}°  Alt = {alt:.6f}°\n"
