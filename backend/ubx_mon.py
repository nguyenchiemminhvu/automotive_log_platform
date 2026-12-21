"""UBX receiver monitoring (class 0x0A). MON versions are data, not layout selectors."""

import struct

from .gnss import Message


_MSG_COUNTS = tuple(f"msg_{i}" for i in range(8))


def _text(raw):
    return str(raw, "ascii", "replace").partition("\0")[0]


def _msgpp(data):
    # The six skipped-byte counters come after the entire 6 x 8 protocol table.
    ports = []
    for port, skipped in enumerate(struct.unpack_from("<6I", data, 96)):
        counts = dict(zip(_MSG_COUNTS, struct.unpack_from("<8H", data, 16 * port)))
        counts.update(port=port, skipped=skipped)
        ports.append(counts)
    return Message("MON-MSGPP", {}, blocks=ports)


def _buffers(data):
    # Pending, usage and peak usage are parallel arrays, not interleaved records.
    targets = [{"target": i, "pending": pending, "usage": data[12 + i], "peak_usage": data[18 + i]}
               for i, pending in enumerate(struct.unpack_from("<6H", data))]
    if len(data) == 24:
        return Message("MON-RXBUF", {}, blocks=targets)
    errors = data[26]
    for i, target in enumerate(targets):
        target["limit_reached"] = (errors >> i) & 1
    return Message("MON-TXBUF", {"t_used": data[24], "t_peak": data[25], "errors": errors,
                                 "limit": errors & 63, "mem_error": (errors >> 6) & 1,
                                 "alloc_error": errors >> 7}, blocks=targets)


def _hw(data):
    names = ("pin_sel", "pin_bank", "pin_dir", "pin_val", "noise_per_ms", "agc_cnt", "a_status",
             "a_power", "flags", "used_mask", "vp", "jam_ind", "pin_irq", "pull_h", "pull_l")
    fields = dict(zip(names, struct.unpack("<4I2H3BxI17sB2x3I", data)))
    fields["vp"] = fields["vp"].hex()
    flags = fields["flags"]
    fields.update(rtc_calib=flags & 1, safe_boot=(flags >> 1) & 1,
                  jamming_state=(flags >> 2) & 3, xtal_absent=(flags >> 4) & 1)
    return Message("MON-HW", fields)


def _gnss(data):
    fields = {"version": data[0], "supported": data[1], "default_gnss": data[2],
              "enabled": data[3], "simultaneous": data[4]}
    for bit, system in enumerate(("gps", "glonass", "beidou", "galileo")):
        fields[f"{system}_supported"] = (data[1] >> bit) & 1
        fields[f"{system}_default"] = (data[2] >> bit) & 1
        fields[f"{system}_enabled"] = (data[3] >> bit) & 1
    return Message("MON-GNSS", fields)


def _spt(data):
    version, num_sensor, num_res = struct.unpack_from("<3B", data)
    results_start = 4 + 4 * num_sensor
    if len(data) != results_start + 12 * num_res:
        return None
    blocks = []
    for sensor, driver, state, file_name in struct.iter_unpack("<4B", data[4:results_start]):
        blocks.append({"block_type": "sensor", "sensor_id": sensor, "drv_ver": driver,
                       "drv_ver_maj": driver & 15, "drv_ver_min": driver >> 4,
                       "test_state": state, "drv_file_name": file_name})
    for sensor, axis, result, value in struct.iter_unpack("<3H2xi", data[results_start:]):
        blocks.append({"block_type": "result", "sensor_id_res": sensor, "sensor_type": axis,
                       "res_type": result, "value": value})
    return Message("MON-SPT", {"version": version, "num_sensor": num_sensor, "num_res": num_res},
                   blocks=blocks or None)


def _comms(data):
    # Each msgs_N counter refers to prot_ids_N, not a fixed protocol number.
    errors = data[2]
    fields = {"version": data[0], "n_ports": data[1], "tx_errors": errors,
              "tx_error_mem": errors & 1, "tx_error_alloc": (errors >> 1) & 1,
              "prot_ids_0": data[4], "prot_ids_1": data[5], "prot_ids_2": data[6], "prot_ids_3": data[7]}
    names = ("port_id", "tx_pending", "tx_bytes", "tx_usage", "tx_peak_usage", "rx_pending",
             "rx_bytes", "rx_usage", "rx_peak_usage", "overrun_errs", "msgs_0", "msgs_1",
             "msgs_2", "msgs_3", "skipped")
    ports = [dict(zip(names, values)) for values in struct.iter_unpack("<2HI2BHI2B5H8xI", data[8:])]
    return Message("MON-COMMS", fields, blocks=ports or None)


def _hw3(data):
    flags = data[2]
    fields = {"version": data[0], "n_pins": data[1], "flags": flags, "hw_version": _text(data[3:13]),
              "rtc_calib": flags & 1, "safe_boot": (flags >> 1) & 1, "xtal_absent": (flags >> 2) & 1}
    pins = []
    for pin_id, mask, vp in struct.iter_unpack("<HHBx", data[22:]):
        pins.append({"pin_id": pin_id, "pin_mask": mask, "vp": vp, "periph_pio": mask & 1,
                     "pin_bank": (mask >> 1) & 7, "direction": (mask >> 4) & 1, "value": (mask >> 5) & 1,
                     "vp_manager": (mask >> 6) & 1, "pio_irq": (mask >> 7) & 1,
                     "pio_pull_high": (mask >> 8) & 1, "pio_pull_low": (mask >> 9) & 1})
    return Message("MON-HW3", fields, blocks=pins or None)


def _rf(data):
    names = ("block_id", "flags", "ant_status", "ant_power", "post_status", "noise_per_ms",
             "agc_cnt", "jam_ind", "ofs_i", "mag_i", "ofs_q", "mag_q")
    blocks = []
    for values in struct.iter_unpack("<4BI4x2HBbBbB3x", data[4:]):
        band = dict(zip(names, values))
        band["jamming_state"] = band["flags"] & 3
        blocks.append(band)
    return Message("MON-RF", {"version": data[0], "n_blocks": data[1]}, blocks=blocks or None)


def decode(kind: int, data: memoryview) -> Message | None:
    size = len(data)
    if kind == 0x0A02 and size % 20 == 0:
        names = ("rx_bytes", "tx_bytes", "parity_errs", "framing_errs", "overrun_errs", "break_cond")
        ports = [dict(zip(names, values), port=i) for i, values in enumerate(struct.iter_unpack("<2I4H4x", data))]
        return Message("MON-IO", {"n_ports": len(ports)}, blocks=ports or None)
    if kind == 0x0A04 and size >= 40 and (size - 40) % 30 == 0:
        fields = {"sw_version": _text(data[:30]), "hw_version": _text(data[30:40])}
        extensions = [{"extension": _text(data[i:i + 30])} for i in range(40, size, 30)]
        return Message("MON-VER", fields, blocks=extensions or None)
    if kind == 0x0A06 and size == 120:
        return _msgpp(data)
    if (kind == 0x0A07 and size == 24) or (kind == 0x0A08 and size == 28):
        return _buffers(data)
    if kind == 0x0A09 and size == 60:
        return _hw(data)
    if kind == 0x0A0B and size == 28:
        names = ("ofs_i", "mag_i", "ofs_q", "mag_q", "cfg_source", "low_lev_cfg", "post_status")
        return Message("MON-HW2", dict(zip(names, struct.unpack("<bBbBB3xI8xI4x", data))))
    if kind == 0x0A21 and size == 1:
        return Message("MON-RXR", {"flags": data[0], "awake": data[0] & 1})
    if kind == 0x0A27 and size >= 4:
        version, count = struct.unpack_from("<HH", data)
        if size != 4 + 16 * count:
            return None
        entries = [{"patch_info": info, "activated": info & 1, "location": (info >> 1) & 3,
                    "comparator": comparator, "patch_address": address, "patch_data": value}
                   for info, comparator, address, value in struct.iter_unpack("<4I", data[4:])]
        return Message("MON-PATCH", {"version": version, "n_entries": count}, blocks=entries or None)
    if kind == 0x0A28 and size == 8:
        return _gnss(data)
    if kind == 0x0A2F and size >= 4:
        return _spt(data)
    if kind == 0x0A31 and size >= 4 and size == 4 + 272 * data[1]:
        # One block per RF path. Each byte of spectrum is one bin in wire order.
        blocks = [{"spectrum": spectrum.hex(), "span": span, "res": res, "center": center, "pga": pga}
                  for spectrum, span, res, center, pga in struct.iter_unpack("<256s3IB3x", data[4:])]
        return Message("MON-SPAN", {"version": data[0], "num_rf_blocks": data[1]}, blocks=blocks or None)
    if kind == 0x0A36 and size >= 8 and size == 8 + 40 * data[1]:
        return _comms(data)
    if kind == 0x0A37 and size >= 22 and size == 22 + 6 * data[1]:
        return _hw3(data)
    if kind == 0x0A38 and size >= 4 and size == 4 + 24 * data[1]:
        return _rf(data)
    return None
