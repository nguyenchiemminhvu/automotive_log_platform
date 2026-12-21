"""UBX receiver measurements, security reports and timing messages."""
import math
import struct

from .gnss import Message


def _measx(data):
    if len(data) < 44 or len(data) != 44 + 24 * data[34]:
        return None
    version, gps, glo, bds, qzss, gps_acc, glo_acc, bds_acc, qzss_acc, count, flags = struct.unpack_from(
        '<B3x3I4xI3H2xHBB8x', data)
    tow_set = flags & 3
    fields = {'version': version, 'gps_tow': gps, 'glo_tow': glo, 'bds_tow': bds, 'qzss_tow': qzss,
              'num_svs': count, 'flags': flags, 'tow_set': tow_set}
    for system, acc in (('gps', gps_acc), ('glo', glo_acc), ('bds', bds_acc), ('qzss', qzss_acc)):
        if acc == 0xffff:
            fields[f'{system}_tow_acc_over_4s'] = 1
        else:
            fields[f'{system}_tow_acc_ms'] = acc / 16
    itow = gps if tow_set in (1, 2) else None
    if itow is not None:
        fields['itow_ms'] = itow
    blocks = [{'gnss_id': gnss, 'sv_id': sv, 'cno': cno, 'mpath_indic': mpath,
               'doppler_speed_mps': speed / 25, 'doppler_frequency_hz': frequency / 5,
               'whole_chips': whole, 'frac_chips': frac, 'code_phase_ms': phase / 2097152,
               'int_code_phase': integer, 'pseu_range_rms_err': rms}
              for gnss, sv, cno, mpath, speed, frequency, whole, frac, phase, integer, rms
              in struct.iter_unpack('<4B2i2HI2B2x', data[44:])]
    return Message('RXM-MEASX', fields, itow, blocks or None)


def _rawx(data):
    if len(data) < 16 or len(data) != 16 + 32 * data[11]:
        return None
    tow, week, leap, count, status, version = struct.unpack_from('<dHb3B2x', data)
    fields = {'week': week, 'leap_s': leap, 'num_meas': count, 'rec_stat': status, 'version': version,
              'leap_sec': status & 1, 'clk_reset': (status >> 1) & 1}
    # Receiver-local seconds are not the integer GPS navigation epoch.
    if math.isfinite(tow):
        fields['rcv_tow'] = tow
    blocks = []
    for pr, cp, doppler, gnss, sv, sig, freq, lock, cno, pr_sd, cp_sd, do_sd, trk in struct.iter_unpack(
            '<2df4BH5Bx', data[16:]):
        cp_std = cp_sd & 15
        row = {'gnss_id': gnss, 'sv_id': sv, 'sig_id': sig, 'freq_id': freq, 'locktime': lock, 'cno': cno,
               'pr_stdev': pr_sd, 'cp_stdev': cp_sd, 'do_stdev': do_sd, 'trk_stat': trk,
               'pr_std_m': (1 << (pr_sd & 15)) / 100, 'do_std_hz': (1 << (do_sd & 15)) / 500,
               'cp_std_valid': int(cp_std != 15), 'pr_valid': trk & 1, 'cp_valid': (trk >> 1) & 1,
               'half_cyc': (trk >> 2) & 1, 'sub_half_cyc': (trk >> 3) & 1}
        if cp_std != 15:
            row['cp_std_cycles'] = cp_std / 250
        if math.isfinite(pr):
            row['pr_mes'] = pr
        if math.isfinite(cp):
            row['cp_mes'] = cp
        if math.isfinite(doppler):
            row['do_mes'] = doppler
        blocks.append(row)
    return Message('RXM-RAWX', fields, blocks=blocks or None)


def _time_marks(data):
    if len(data) < 8 or len(data) != 8 + 24 * data[1]:
        return None
    fields = {'version': data[0], 'num_meas': data[1], 'crc_encapsulated': 0}
    blocks = [{'edge_info': edge, 'count': count, 'wno': week, 'tow_ms': tow, 'tow_sub_ms': sub}
              for edge, count, week, tow, sub in struct.iter_unpack('<IHHII8x', data[8:])]
    return Message('RXM-TM', fields, blocks=blocks or None)


def _wrapped_time_marks(data):
    if len(data) < 16:
        return None
    version, counter, cls, msg_id, length = struct.unpack_from('<BxHBBH', data)
    end = 8 + length
    if cls != 0x02 or msg_id != 0x74 or len(data) - end not in (0, 4):
        return None
    message = _time_marks(data[8:end])
    if message is None:
        return None
    # The SEC wrapper can omit the CRC-32. Report it verbatim when present.
    has_crc = len(data) != end
    message.fields.update(crc_encapsulated=1, sec_version=version, sec_counter=counter,
                          sec_crc_present=int(has_crc), sec_crc32=struct.unpack_from('<I', data, end)[0] if has_crc else 0)
    return message


def _tim(kind, data):
    if kind == 0x0d01 and len(data) == 16:
        tow, sub, error, week, flags, ref = struct.unpack('<IIiHBB', data)
        fields = {'tow_ms': tow, 'tow_sub_ms': sub, 'tow_fraction_ms': sub / 4294967296,
                  'q_err_ns': error / 1000, 'week': week, 'flags': flags, 'ref_info': ref,
                  'time_base': flags & 1, 'utc_available': (flags >> 1) & 1, 'raim': (flags >> 2) & 3,
                  'q_err_invalid': (flags >> 4) & 1, 'time_ref_gnss': ref & 15, 'utc_standard': ref >> 4}
        if fields['time_base'] == 0 and fields['time_ref_gnss'] == 0:
            fields['itow_ms'] = tow
        return Message('TIM-TP', fields, fields.get('itow_ms'))
    if kind == 0x0d03 and len(data) == 28:
        ch, flags, count, wn_r, wn_f, tow_r, sub_r, tow_f, sub_f, acc = struct.unpack('<BB3H5I', data)
        return Message('TIM-TM2', {
            'ch': ch, 'flags': flags, 'count': count, 'wn_r': wn_r, 'wn_f': wn_f, 'tow_ms_r': tow_r,
            'tow_sub_ms_r': sub_r, 'tow_ms_f': tow_f, 'tow_sub_ms_f': sub_f, 'acc_est': acc,
            'running': flags & 1, 'stopped': (flags >> 1) & 1, 'new_falling_edge': (flags >> 2) & 1,
            'time_base': (flags >> 3) & 3, 'utc_available': (flags >> 5) & 1,
            'time_valid': (flags >> 6) & 1, 'new_rising_edge': flags >> 7})
    if kind == 0x0d06 and len(data) == 20:
        tow, frac, delta_ms, delta_ns, week, flags = struct.unpack('<4iHBx', data)
        return Message('TIM-VRFY', {'itow_ms': tow, 'frac': frac, 'delta_ms': delta_ms, 'delta_ns': delta_ns,
                                    'wno': week, 'flags': flags, 'src': flags & 7}, tow)
    return None


def decode(kind: int, data: memoryview) -> Message | None:
    size = len(data)
    if kind == 0x0214:
        return _measx(data)
    if kind == 0x0215:
        return _rawx(data)
    if kind == 0x0232 and size == 8:
        version, flags, subtype, station, msg_type = struct.unpack('<BB3H', data)
        return Message('RXM-RTCM', {'version': version, 'flags': flags, 'sub_type': subtype,
                                    'ref_station': station, 'msg_type': msg_type, 'crc_failed': flags & 1,
                                    'msg_used': (flags >> 1) & 3})
    if kind == 0x0241 and size == 8:
        duration, flags = struct.unpack('<II', data)
        return Message('RXM-PMREQ-V0', {'duration': duration, 'flags': flags, 'backup': (flags >> 1) & 1})
    if kind == 0x0241 and size == 16 and data[0] == 0:
        duration, flags, wake = struct.unpack('<4x3I', data)
        return Message('RXM-PMREQ-V1', {
            'version': data[0], 'duration': duration, 'flags': flags, 'backup': (flags >> 1) & 1,
            'force': (flags >> 2) & 1, 'wakeup_sources': wake, 'wakeup_uartrx': (wake >> 3) & 1,
            'wakeup_extint0': (wake >> 5) & 1, 'wakeup_extint1': (wake >> 6) & 1, 'wakeup_spics': (wake >> 7) & 1})
    if kind == 0x0259 and size in (16, 28) and data[0] == 0:
        if size == 16 and data[1] == 1:
            name, end = 'RXM-RLM-SHORT', 15
        elif size == 28 and data[1] == 2:
            name, end = 'RXM-RLM-LONG', 25
        else:
            return None
        # Only the low 60 bits form the ID. Keep hex to avoid loss in JavaScript numbers.
        beacon = data[4:12].hex()
        return Message(name, {'version': data[0], 'type': data[1], 'sv_id': data[2], 'beacon': beacon,
                              'beacon_id': beacon[1:], 'message': data[12], 'params': data[13:end].hex()})
    if kind == 0x0274:
        return _time_marks(data)
    if kind == 0x270b:
        return _wrapped_time_marks(data)
    # SEC-CRC and SEC-SIG define prefixes; later firmware may append data.
    if kind == 0x2701 and size >= 8:
        version, crc_type, reserved, crc32 = struct.unpack_from('<BBHI', data)
        return Message('SEC-CRC', {'version': version, 'crc_type': crc_type, 'reserved': reserved, 'crc32': crc32})
    if kind == 0x2703 and size == 9:
        return Message('SEC-UNIQID', {'version': data[0], 'unique_id': data[4:].hex()})
    if kind == 0x2709 and size >= 12:
        jam, spf = data[4], data[8]
        return Message('SEC-SIG', {'version': data[0], 'jam_flags': jam, 'spf_flags': spf,
                                   'jam_det_enabled': jam & 1, 'jamming_state': (jam >> 1) & 3,
                                   'spf_det_enabled': spf & 1, 'spoofing_state': (spf >> 1) & 7})
    if kind >> 8 == 0x0d:
        return _tim(kind, data)
    return None
