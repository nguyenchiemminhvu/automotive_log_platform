"""UBX multi-GNSS assistance payloads (class 0x13)."""

import struct

from .gnss import Message


def _layout(fmt, fields):
    return struct.Struct("<BB" + fmt), ("type version " + fields).split()


# Keep broadcast model coefficients as the exact signed/unsigned wire integers.
# GPS and QZSS use the same orbit models, but not the same health array.
_GPS_EPH = _layout(
    "Bx3BbHH xbhi hhi hhII Hhi hh3ih2x",
    "sv_id fit_interval ura_index sv_health tgd iodc toc af2 af1 af0 crs delta_n m0 "
    "cuc cus e sqrt_a toe cic omega0 cis crc i0 omega omega_dot idot",
)
_GPS_ALM = _layout(
    "BBHBBhhI3ihh4x",
    "sv_id sv_health e alm_wn_a toa delta_i omega_dot sqrt_a omega0 omega m0 af0 af1",
)

# Keyed by full class/ID and payload type. The four alpha and beta terms are
# distinct polynomial coefficients, each with its own power of two scale.
_MODELS = {
    (0x1300, 1): ("MGA-GPS-EPH", _GPS_EPH),
    (0x1300, 2): ("MGA-GPS-ALM", _GPS_ALM),
    (0x1300, 5): ("MGA-GPS-UTC", _layout(
        "2xiib4Bb2x", "utc_a0 utc_a1 utc_dt_ls utc_tot utc_wn_t utc_wn_lsf utc_dn utc_dt_lsf")),
    (0x1300, 6): ("MGA-GPS-IONO", _layout(
        "2x8b4x", "iono_alpha0 iono_alpha1 iono_alpha2 iono_alpha3 iono_beta0 iono_beta1 iono_beta2 iono_beta3")),
    (0x1302, 1): ("MGA-GAL-EPH", _layout(
        "BxHhiII 4i7hH iibBHh2x4B4x",
        "sv_id iod_nav delta_n m0 e sqrt_a omega0 i0 omega omega_dot i_dot cuc cus crc crs cic cis toe "
        "af0 af1 af2 sisa_index_e1_e5b toc bgd_e1_e5b health_e1b data_validity_e1b health_e5b data_validity_e5b")),
    (0x1302, 2): ("MGA-GAL-ALM", _layout(
        "BxBBHhH7hBB4x",
        "sv_id ioda alm_wn_a toa delta_sqrt_a e delta_i omega0 omega_dot omega m0 af0 af1 health_e1b health_e5b")),
    (0x1302, 3): ("MGA-GAL-TIMEOFFSET", _layout("2xhhBB2x", "a0_g a1_g t0_g wn0_g")),
    (0x1302, 5): ("MGA-GAL-UTC", _layout("2xiib4Bb2x", "a0 a1 dt_ls tot wnt wn_lsf dn dt_lsf")),
    (0x1303, 1): ("MGA-BDS-EPH", _layout(
        "BxBBhiiI hBB3I ihh10i4x",
        "sv_id sat_h1 iodc a2 a1 a0 toc tgd1 urai iode toe sqrt_a e omega delta_n idot "
        "m0 omega0 omega_dot i0 cuc cus crc crs cic cis")),
    (0x1303, 2): ("MGA-BDS-ALM", _layout(
        "BxBBhII4ihh4x", "sv_id wna toa delta_i sqrt_a e omega m0 omega0 omega_dot a0 a1")),
    (0x1303, 5): ("MGA-BDS-UTC", _layout("2xiibx3Bb2x", "a0_utc a1_utc dt_ls wn_rec wn_lsf dn dt_lsf")),
    (0x1303, 6): ("MGA-BDS-IONO", _layout("2x8b4x", "alpha0 alpha1 alpha2 alpha3 beta0 beta1 beta2 beta3")),
    (0x1305, 1): ("MGA-QZSS-EPH", _GPS_EPH),
    (0x1305, 2): ("MGA-QZSS-ALM", _GPS_ALM),
    (0x1306, 1): ("MGA-GLO-EPH", _layout(
        "Bx3Bb6i3bBhBbi4x", "sv_id ft b m h x y z dx dy dz ddx ddy ddz tb gamma e delta_tau tau")),
    (0x1306, 2): ("MGA-GLO-ALM", _layout(
        "BxHBBhHiiIibbh4x", "sv_id n m c tau epsilon lambda delta_i t_lambda delta_t delta_dt h omega")),
    (0x1306, 3): ("MGA-GLO-TIMEOFFSET", _layout("Hiihh4x", "n tau_c tau_gps b1 b2")),
}

_HEALTH = {
    0x1300: ("MGA-GPS-HEALTH", struct.Struct("<4x32B4x"), 0x3f),
    0x1303: ("MGA-BDS-HEALTH", struct.Struct("<4x30H4x"), 0x1ff),
    0x1305: ("MGA-QZSS-HEALTH", struct.Struct("<4x5B3x"), 0x3f),
}


def _initial(data):
    subtype = data[0]
    fields = {"type": subtype, "version": data[1]}
    if subtype in (0, 1) and len(data) == 20:
        x, y, z, acc = struct.unpack_from("<3iI", data, 4)
        fields["pos_acc_m"] = acc / 100
        if subtype == 0:
            fields.update(ecef_x_m=x / 100, ecef_y_m=y / 100, ecef_z_m=z / 100)
            return Message("MGA-INI-POS-XYZ", fields)
        fields.update(lat_deg=x / 1e7, lon_deg=y / 1e7, alt_m=z / 100)
        return Message("MGA-INI-POS-LLH", fields)
    if subtype in (0x10, 0x11) and len(data) == 24:
        ref = data[2]
        ns, acc_s, acc_ns = struct.unpack_from("<IH2xI", data, 12)
        fields.update(ref=ref, source=ref & 15, fall=(ref >> 4) & 1, last=(ref >> 5) & 1,
                      ns=ns, t_acc_s=acc_s, t_acc_ns=acc_ns)
        if subtype == 0x10:
            leap, year, month, day, hour, minute, second = struct.unpack_from("<bH5B", data, 3)
            fields.update(leap_secs=leap, year=year, month=month, day=day, hour=hour, minute=minute, second=second)
            return Message("MGA-INI-TIME-UTC", fields)
        gnss_id, week, tow = struct.unpack_from("<B2xHI", data, 3)
        fields.update(gnss_id=gnss_id, week=week, tow=tow)
        # Only GPS time on an exact millisecond boundary can identify an iTOW epoch.
        itow_ms = None
        if gnss_id == 0 and tow < 604800 and ns < 1_000_000_000 and ns % 1_000_000 == 0:
            itow_ms = tow * 1000 + ns // 1_000_000
            fields["itow_ms"] = itow_ms
        return Message("MGA-INI-TIME-GNSS", fields, itow_ms)
    if subtype in (0x20, 0x21) and len(data) == 12:
        value, acc = struct.unpack_from("<iI", data, 4)
        if subtype == 0x20:
            fields.update(clk_d=value, clk_d_acc=acc)
            return Message("MGA-INI-CLKD", fields)
        flags = data[3]
        fields.update(flags=flags, source=flags & 15, fall=(flags >> 4) & 1, freq_hz=value / 100, freq_acc=acc)
        return Message("MGA-INI-FREQ", fields)
    return None


def decode(kind: int, data: memoryview) -> Message | None:
    if kind == 0x1380:
        # A database entry has no type or version; an empty poll is not an entry.
        if len(data) < 12:
            return None
        return Message("MGA-DBD", {"data_length": len(data) - 12, "data": data[12:].hex()})
    if len(data) < 2 or data[1] != 0:
        return None
    subtype = data[0]
    if kind == 0x1360:
        if len(data) != 8 or subtype not in (0, 1):
            return None
        fields = {"type": subtype, "version": data[1], "accepted": subtype, "info_code": data[2],
                  "acked_msg_id": data[3], "msg_payload_start": data[4:].hex()}
        if subtype == 1 and data[3] == 0x80:
            fields["dbd_entry_count"] = struct.unpack_from("<I", data, 4)[0]
        return Message("MGA-ACK", fields)
    if kind == 0x1340:
        return _initial(data)
    if subtype == 4:
        health = _HEALTH.get(kind)
        if health is None:
            return None
        name, wire, mask = health
        if len(data) != wire.size:
            return None
        blocks = [{"sv_id": sv, "health_code": code, "sv_health": code & mask}
                  for sv, code in enumerate(wire.unpack(data), 1)]
        return Message(name, {"type": subtype, "version": data[1], "num_svs": len(blocks)}, blocks=blocks)
    model = _MODELS.get((kind, subtype))
    if model is None:
        return None
    name, (wire, keys) = model
    if len(data) != wire.size:
        return None
    return Message(name, dict(zip(keys, wire.unpack(data), strict=True)))
