"""UBX NAV and NAV2 payloads outside the core navigation solution."""

import math
import struct

from .gnss import Message


_GNSS_TIME = {0x0124: "NAV-TIMEBDS", 0x0125: "NAV-TIMEGAL", 0x0127: "NAV-TIMEQZSS"}
_COV_AXES = ("nn", "ne", "nd", "ee", "ed", "dd")
_COV_KEYS = (tuple(f"pos_cov_{axis}_m2" for axis in _COV_AXES)
             + tuple(f"vel_cov_{axis}_m2ps2" for axis in _COV_AXES))


def _message(name, itow_ms, blocks=None, **fields):
    fields["itow_ms"] = itow_ms
    return Message(name, fields, itow_ms, blocks or None)


def _hpposllh(data):
    (version, flags, tow, lon, lat, height, msl, lon_hp, lat_hp, height_hp, msl_hp,
     h_acc, v_acc) = struct.unpack("<B2xBI4i4b2I", data)
    # Combine the signed parts before rounding to floating point, including at the map limits.
    lon = lon * 100 + lon_hp
    lat = lat * 100 + lat_hp
    invalid = int(flags & 1 or abs(lat) > 90_000_000_000 or abs(lon) > 180_000_000_000)
    message = _message("NAV-HPPOSLLH", tow, version=version, flags=flags, llh_invalid=invalid,
                       height_ellipsoid_m=(height * 10 + height_hp) / 10000,
                       altitude_m=(msl * 10 + msl_hp) / 10000,
                       h_acc_m=h_acc / 10000, v_acc_m=v_acc / 10000)
    if not invalid:
        message.fields.update(lat=lat / 1e9, lon=lon / 1e9)
    return message


def _relposned(data):
    (version, station, tow, n, e, d, length, heading, n_hp, e_hp, d_hp, length_hp,
     acc_n, acc_e, acc_d, acc_length, acc_heading, flags) = struct.unpack("<BxHI5i4x4b5I4xI", data)
    return _message("NAV-RELPOSNED", tow, version=version, ref_station_id=station,
                    rel_pos_n_m=(n * 100 + n_hp) / 10000, rel_pos_e_m=(e * 100 + e_hp) / 10000,
                    rel_pos_d_m=(d * 100 + d_hp) / 10000, rel_pos_length_m=(length * 100 + length_hp) / 10000,
                    rel_pos_heading_deg=heading / 1e5, acc_n_m=acc_n / 10000, acc_e_m=acc_e / 10000,
                    acc_d_m=acc_d / 10000, acc_length_m=acc_length / 10000, acc_heading_deg=acc_heading / 1e5,
                    flags=flags, gnss_fix_ok=flags & 1, diff_soln=(flags >> 1) & 1, rel_pos_valid=(flags >> 2) & 1,
                    carr_soln=(flags >> 3) & 3, is_moving=(flags >> 5) & 1, ref_pos_miss=(flags >> 6) & 1,
                    ref_obs_miss=(flags >> 7) & 1, rel_pos_heading_valid=(flags >> 8) & 1,
                    rel_pos_normalized=(flags >> 9) & 1)


def _time(kind, data):
    size = len(data)
    if kind in (0x0120, 0x2920) and size == 16:
        tow, fraction, week, leap, valid, acc = struct.unpack("<IihbBI", data)
        name = "NAV-TIMEGPS" if kind == 0x0120 else "NAV2-TIMEGPS"
        return _message(name, tow, f_tow_ns=fraction, week=week, leap_s=leap, valid=valid,
                        tow_valid=valid & 1, week_valid=(valid >> 1) & 1, leap_s_valid=(valid >> 2) & 1,
                        time_acc_ns=acc, time_of_week_s=(tow * 1_000_000 + fraction) / 1e9)
    if kind == 0x0121 and size == 20:
        tow, acc, nano, year, month, day, hour, minute, second, valid = struct.unpack("<IIiH6B", data)
        return _message("NAV-TIMEUTC", tow, time_acc_ns=acc, utc_fraction_ns=nano, year=year, month=month,
                        day=day, hour=hour, minute=minute, second=second, valid=valid, valid_tow=valid & 1,
                        valid_wkn=(valid >> 1) & 1, valid_utc=(valid >> 2) & 1, utc_standard=valid >> 4)
    if kind == 0x0122 and size == 20:
        tow, bias, drift, acc, freq_acc = struct.unpack("<I2i2I", data)
        return _message("NAV-CLOCK", tow, clk_b_ns=bias, clk_d_ns_per_s=drift,
                        time_acc_ns=acc, f_acc_ps_per_s=freq_acc)
    if kind == 0x0123 and size == 20:
        tow, tod, fraction, nt, n4, valid, acc = struct.unpack("<IIiHBBI", data)
        return _message("NAV-TIMEGLO", tow, tod_s=tod, f_tod_ns=fraction, nt=nt, n4=n4, valid=valid,
                        tod_valid=valid & 1, date_valid=(valid >> 1) & 1, time_acc_ns=acc,
                        time_of_day_s=(tod * 1_000_000_000 + fraction) / 1e9)
    if kind in _GNSS_TIME and size == 20:
        # The second TOW belongs to the indicated constellation and is in seconds, not GPS ms.
        tow, gnss_tow, fraction, week, leap, valid, acc = struct.unpack("<IIihbBI", data)
        return _message(_GNSS_TIME[kind], tow, tow_s=gnss_tow, f_tow_ns=fraction, week=week, leap_s=leap,
                        valid=valid, tow_valid=valid & 1, week_valid=(valid >> 1) & 1,
                        leap_s_valid=(valid >> 2) & 1, time_acc_ns=acc,
                        time_of_week_s=(gnss_tow * 1_000_000_000 + fraction) / 1e9)
    if kind == 0x0126 and size == 24:
        (tow, version, source, current, change_source, change, event, week, day,
         valid) = struct.unpack("<IB3xBbBbiHH3xB", data)
        return _message("NAV-TIMELS", tow, version=version, src_of_curr_ls=source, curr_ls=current,
                        src_of_ls_change=change_source, ls_change=change, time_to_ls_event_s=event,
                        date_of_ls_gps_wn=week, date_of_ls_gps_dn=day, valid=valid,
                        valid_curr_ls=valid & 1, valid_time_to_ls_event=(valid >> 1) & 1)
    return None


def _sat(data):
    tow, version, count = struct.unpack_from("<IBB", data)
    blocks = []
    used = 0
    for gnss, sv, cno, elev, azim, residual, flags in struct.iter_unpack("<3BbhhI", data[8:]):
        sv_used = (flags >> 3) & 1
        used += sv_used
        blocks.append({
            "gnss_id": gnss, "sv_id": sv, "cno_dbhz": cno, "elev_deg": elev, "azim_deg": azim,
            "pr_res_m": residual / 10, "flags": flags, "quality_ind": flags & 7, "sv_used": sv_used,
            "health": (flags >> 4) & 3, "diff_corr": (flags >> 6) & 1, "smoothed": (flags >> 7) & 1,
            "orbit_source": (flags >> 8) & 7, "eph_avail": (flags >> 11) & 1, "alm_avail": (flags >> 12) & 1,
            "ano_avail": (flags >> 13) & 1, "aop_avail": (flags >> 14) & 1, "sbas_corr_used": (flags >> 16) & 1,
            "rtcm_corr_used": (flags >> 17) & 1, "slas_corr_used": (flags >> 18) & 1,
            "spartn_corr_used": (flags >> 19) & 1, "pr_corr_used": (flags >> 20) & 1,
            "cr_corr_used": (flags >> 21) & 1, "do_corr_used": (flags >> 22) & 1,
        })
    return _message("NAV-SAT", tow, blocks, version=version, satellites_visible=count, satellites_used=used)


def _sig(data):
    tow, version, count = struct.unpack_from("<IBB", data)
    blocks = []
    for gnss, sv, sig, freq, residual, cno, quality, corr, iono, flags in struct.iter_unpack("<4Bh4BH4x", data[8:]):
        blocks.append({
            "gnss_id": gnss, "sv_id": sv, "sig_id": sig, "freq_id": freq, "pr_res_m": residual / 10,
            "cno_dbhz": cno, "qual_ind": quality, "corr_source": corr, "iono_model": iono, "sig_flags": flags,
            "health": flags & 3, "pr_smoothed": (flags >> 2) & 1, "pr_used": (flags >> 3) & 1,
            "cr_used": (flags >> 4) & 1, "do_used": (flags >> 5) & 1, "pr_corr_used": (flags >> 6) & 1,
            "cr_corr_used": (flags >> 7) & 1, "do_corr_used": (flags >> 8) & 1,
        })
    return _message("NAV-SIG", tow, blocks, version=version, num_sigs=count)


def _orb(data):
    tow, version, count = struct.unpack_from("<IBB", data)
    blocks = []
    for gnss, sv, flag, eph, alm, other in struct.iter_unpack("<6B", data[8:]):
        blocks.append({
            "gnss_id": gnss, "sv_id": sv, "sv_flag": flag, "eph": eph, "alm": alm, "other_orb": other,
            "health": flag & 3, "visibility": (flag >> 2) & 3, "eph_usability": eph & 31, "eph_source": eph >> 5,
            "alm_usability": alm & 31, "alm_source": alm >> 5, "ano_aop_usability": other & 31,
            "other_orb_type": other >> 5,
        })
    return _message("NAV-ORB", tow, blocks, version=version, num_sv=count)


def _sbas(data):
    tow, geo, mode, system, service, count, status = struct.unpack_from("<I2Bb3B", data)
    blocks = []
    for sv, flags, udre, sv_sys, sv_service, prc, ic in struct.iter_unpack("<3BbBxh2xh", data[12:]):
        blocks.append({
            "svid": sv, "flags": flags, "udre": udre, "sv_sys": sv_sys, "sv_service": sv_service,
            "prc_m": prc / 100, "ic_m": ic / 100, "sv_ranging": sv_service & 1,
            "sv_corrections": (sv_service >> 1) & 1, "sv_integrity": (sv_service >> 2) & 1,
            "sv_test_mode": (sv_service >> 3) & 1, "sv_bad": (sv_service >> 4) & 1,
        })
    return _message("NAV-SBAS", tow, blocks, geo=geo, mode=mode, sys=system, service=service, cnt=count,
                    status_flags=status, integrity_used=status & 3, ranging=service & 1,
                    corrections=(service >> 1) & 1, integrity=(service >> 2) & 1,
                    test_mode=(service >> 3) & 1, bad=(service >> 4) & 1)


def _slas(data):
    tow, version, lon, lat, code, sv_id, flags, count = struct.unpack_from("<IB3xii4B", data)
    blocks = [{"gnss_id": gnss, "sv_id": sv, "prc_m": prc / 100}
              for gnss, sv, prc in struct.iter_unpack("<BB4xh", data[20:])]
    return _message("NAV-SLAS", tow, blocks, version=version, gms_lon_deg=lon / 1000, gms_lat_deg=lat / 1000,
                    gms_code=code, qzss_sv_id=sv_id, service_flags=flags, cnt=count, gms_available=flags & 1,
                    qzss_sv_available=(flags >> 1) & 1, test_mode=(flags >> 2) & 1)


def _geofence(data):
    tow, version, status, count, combined = struct.unpack_from("<I4B", data)
    blocks = [{"state": state, "id": fence_id} for state, fence_id in struct.iter_unpack("<BB", data[8:])]
    return _message("NAV-GEOFENCE", tow, blocks, version=version, status=status, num_fences=count, comb_state=combined)


# Header length, count byte offset, record length, decoder. A zero count is a header-only observation.
_GROUPS = {
    0x0132: (12, 8, 12, _sbas),
    0x0134: (8, 5, 6, _orb),
    0x0135: (8, 5, 12, _sat),
    0x0139: (8, 6, 2, _geofence),
    0x0142: (20, 19, 8, _slas),
    0x0143: (8, 5, 16, _sig),
}


def decode(kind: int, data: memoryview) -> Message | None:
    size = len(data)
    if kind in _GROUPS:
        header, count, stride, parse = _GROUPS[kind]
        if size < header or size != header + data[count] * stride:
            return None
        return parse(data)
    if 0x0120 <= kind <= 0x0127 or kind == 0x2920:
        return _time(kind, data)
    if kind == 0x0101 and size == 20:
        tow, x, y, z, acc = struct.unpack("<I3iI", data)
        return _message("NAV-POSECEF", tow, ecef_x_m=x / 100, ecef_y_m=y / 100, ecef_z_m=z / 100, p_acc_m=acc / 100)
    if kind == 0x0109 and size == 20:
        version, tow, distance, total, std = struct.unpack("<B3x4I", data)
        return _message("NAV-ODO", tow, version=version, distance_m=distance, total_distance_m=total, distance_std_m=std)
    if kind == 0x0111 and size == 20:
        tow, vx, vy, vz, acc = struct.unpack("<I3iI", data)
        return _message("NAV-VELECEF", tow, ecef_vx_mps=vx / 100, ecef_vy_mps=vy / 100,
                        ecef_vz_mps=vz / 100, s_acc_mps=acc / 100)
    if kind == 0x0113 and size == 28:
        version, tow, x, y, z, x_hp, y_hp, z_hp, flags, acc = struct.unpack("<B3xI3i3bBI", data)
        return _message("NAV-HPPOSECEF", tow, version=version, flags=flags, invalid_ecef=flags & 1,
                        ecef_x_m=(x * 100 + x_hp) / 10000, ecef_y_m=(y * 100 + y_hp) / 10000,
                        ecef_z_m=(z * 100 + z_hp) / 10000, p_acc_m=acc / 10000)
    if kind == 0x0114 and size == 36:
        return _hpposllh(data)
    if kind == 0x0136 and size == 64:
        tow, version, pos, vel = struct.unpack_from("<I3B", data)
        message = _message("NAV-COV", tow, version=version, pos_cov_valid=pos, vel_cov_valid=vel)
        for key, value in zip(_COV_KEYS, struct.unpack_from("<12f", data, 16)):
            if math.isfinite(value):
                message.fields[key] = value
        return message
    if kind == 0x013C and size == 64:
        return _relposned(data)
    if kind in (0x013D, 0x293D) and size == 16:
        tow, version, orientation, major, minor = struct.unpack("<IBxHII", data)
        name = "NAV-EELL" if kind == 0x013D else "NAV2-EELL"
        return _message(name, tow, version=version, err_orient_deg=orientation / 100,
                        err_maj_m=major / 1000, err_min_m=minor / 1000)
    if kind == 0x0161 and size == 4:
        tow, = struct.unpack("<I", data)
        return _message("NAV-EOE", tow)
    return None
