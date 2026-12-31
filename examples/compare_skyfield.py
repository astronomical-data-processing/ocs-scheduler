# 用 Skyfield 独立核对调度器的天体指向计算。
"""Offline pointing cross-check. Supply --bsp and --date for other ephemeris dates."""

import argparse
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

import numpy as np
import skyfield
from astropy import units as u
from astropy.coordinates import angular_separation
from astropy.time import Time
from astropy.utils import iers
from skyfield.api import Star, load, load_file, wgs84

from ocs_scheduler.astronomy.pointing import radec_to_altaz

SAMPLE = Path(skyfield.__file__).parent / "tests/data/de430-2015-03-02.bsp"


# 比较两套天文库在指定日期和星历下算出的地平坐标。
def compare(day, bsp, lon, lat, height):
    dates = [datetime.combine(day, time(), UTC) + timedelta(hours=i) for i in range(24)]
    times = Time(dates)
    ts = load.timescale(builtin=True)
    eph = load_file(str(bsp))
    observer = eph["earth"] + wgs84.latlon(lat, lon, elevation_m=height)
    stars = [
        ("fixed", 90, 10, {}),
        (
            "motion",
            90,
            10,
            {
                "epoch": 2016,
                "pm_ra_cosdec": 120,
                "pm_dec": -80,
                "parallax": 50,
                "radial_velocity": 30,
            },
        ),
        ("M31", 10.6847, 41.2688, {}),
        ("near pole", 37.95, 89.26, {}),
    ]
    cases = []
    for name, ra, dec, params in stars:
        star = Star(
            ra_hours=ra / 15,
            dec_degrees=dec,
            epoch=Time(params.get("epoch", 2000), format="jyear", scale="tt").jd,
            ra_mas_per_year=params.get("pm_ra_cosdec", 0),
            dec_mas_per_year=params.get("pm_dec", 0),
            parallax_mas=params.get("parallax", 0),
            radial_km_per_s=params.get("radial_velocity", 0),
        )
        az, alt = np.array(
            [radec_to_altaz(ra, dec, lon, lat, dt, elevation=height, **params) for dt in dates]
        ).T
        cases.append((name, star, az, alt))
    print(f"{day} UTC, lon={lon}, lat={lat}, height={height} m, {bsp.name}")
    for shared in (False, True):
        if shared:
            # Evaluate only at the 24 specified instants, using common EOP samples.
            x, y = iers.earth_orientation_table.get().pm_xy(times)
            ts.polar_motion_table = (times.tt.jd, x.to_value(u.arcsec), y.to_value(u.arcsec))
            dt_seconds = (times.tt.jd1 - times.ut1.jd1 + (times.tt.jd2 - times.ut1.jd2)) * 86400
            ts.delta_t_function = lambda jd, delta=dt_seconds: np.interp(jd, times.tt.jd, delta)
        obs = observer.at(ts.from_datetimes(dates))
        print("Shared IERS" if shared else "Library defaults")
        print(
            "Target    UTC12: Astropy Az/Alt   Skyfield Az/Alt   dAz/dAlt (arcsec)  24h sep median/max (arcsec)"
        )
        for name, star, az, alt in cases:
            h, a, _ = obs.observe(star).apparent().altaz()
            da = ((a.degrees - az + 180) % 360 - 180) * 3600
            dh = (h.degrees - alt) * 3600
            sep = angular_separation(
                az * u.deg, alt * u.deg, a.degrees * u.deg, h.degrees * u.deg
            ).to_value(u.arcsec)
            print(
                f"{name:10} {az[12]:10.6f} {alt[12]:10.6f} {a.degrees[12]:10.6f} {h.degrees[12]:10.6f}"
                f" {da[12]:+.6f} {dh[12]:+.6f}    {np.median(sep):.6f} {max(sep):.6f}"
            )
    eph.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", type=date.fromisoformat, default=date(2015, 3, 2))
    parser.add_argument("--bsp", type=Path, default=SAMPLE)
    parser.add_argument("--longitude", type=float, default=120)
    parser.add_argument("--latitude", type=float, default=40)
    parser.add_argument("--elevation", type=float, default=4200)
    args = parser.parse_args()
    with iers.conf.set_temp("auto_download", False), iers.conf.set_temp("auto_max_age", None):
        compare(args.date, args.bsp, args.longitude, args.latitude, args.elevation)
