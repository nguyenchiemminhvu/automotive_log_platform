"""UBX external sensor fusion: GPS-timed solutions and independent sensor clocks."""
import struct

from .gnss import Message

_AXES = ('gyro_x_dps', 'gyro_y_dps', 'gyro_z_dps', 'acc_x_mps2', 'acc_y_mps2', 'acc_z_mps2')


def _datum(word, mask):
    return {'data_type': (word >> 24) & mask, 'data_value': (word & 0x7fffff) - (word & 0x800000)}


def decode(kind: int, data: memoryview) -> Message | None:
    size = len(data)
    if kind == 0x1014 and size == 16:
        tow, version, flags, error, yaw, pitch, roll = struct.unpack('<IBBBxIhh', data)
        return Message('ESF-ALG', {'itow_ms': tow, 'version': version, 'flags': flags, 'error': error,
                                   'auto_alignment': flags & 1, 'alignment_status': (flags >> 1) & 7,
                                   'mount_yaw_deg': yaw / 100, 'mount_pitch_deg': pitch / 100,
                                   'mount_roll_deg': roll / 100}, tow)
    if kind == 0x1015 and size == 36:
        flags, tow, *values = struct.unpack('<I4xI6i', data)
        row = {'itow_ms': tow, 'version': flags & 255, 'bitfield0': flags}
        for i, name in enumerate(_AXES):
            if flags & (1 << (8 + i)):
                row[name] = values[i] / (1000 if i < 3 else 100)
        return Message('ESF-INS', row, tow)
    if kind == 0x1010 and size >= 16 and size == 16 + data[15] * 4:
        tow, version, mode, count = struct.unpack_from('<IB7xB2xB', data)
        blocks = [{'sensor_type': a & 63, 'used': (a >> 6) & 1, 'ready': a >> 7,
                   'calibration_status': b & 3, 'time_status': (b >> 2) & 3, 'frequency_hz': freq,
                   'sens_status1': a, 'sens_status2': b, 'faults': faults}
                  for a, b, freq, faults in struct.iter_unpack('<4B', data[16:])]
        return Message('ESF-STATUS', {'itow_ms': tow, 'version': version, 'fusion_mode': mode,
                                      'num_sens': count}, tow, blocks)
    if kind == 0x1003 and size >= 4 and (size - 4) % 8 == 0:
        blocks = [dict(_datum(word, 0xff), sensor_time_tag=tag)
                  for word, tag in struct.iter_unpack('<II', data[4:])]
        return Message('ESF-RAW', {'num_samples': len(blocks)}, blocks=blocks)
    if kind == 0x1002 and size >= 8 and size % 4 == 0:
        tag, flags, provider = struct.unpack_from('<IHH', data)
        end = size - 4 if flags & 8 else size
        count = (end - 8) // 4
        if count < 0 or flags >> 11 not in (0, count):
            return None
        row = {'time_tag': tag, 'flags': flags, 'provider_id': provider, 'num_meas': count,
               'time_mark_sent': flags & 3, 'time_mark_edge': (flags >> 2) & 1}
        if flags & 8:
            row['calib_ttag_ms'], = struct.unpack_from('<I', data, end)
        blocks = [_datum(word, 0x3f) for word, in struct.iter_unpack('<I', data[8:end])]
        return Message('ESF-MEAS', row, blocks=blocks)
    return None
