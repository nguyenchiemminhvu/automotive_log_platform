"""Receiver fields and observations projected onto the positioning clock."""
from dataclasses import dataclass, field
from typing import Iterator


# u-blox ``gnssId`` values (UBX-NAV-SAT, UBX-NAV-ORB, ...).
UBX_GNSS_SYSTEMS = ('GPS', 'SBAS', 'Galileo', 'BeiDou', 'IMES', 'QZSS', 'GLONASS', 'NavIC')
# NMEA 4.10+ GSA System ID values. They are NOT in u-blox order.
NMEA_SYSTEM_NAMES = {1: 'GPS', 2: 'GLONASS', 3: 'Galileo', 4: 'BeiDou', 5: 'QZSS', 6: 'NavIC'}
# NMEA talker IDs (the two characters before the sentence name).
NMEA_TALKER_SYSTEM_IDS = {'GP': 1, 'GL': 2, 'GA': 3, 'GB': 4, 'BD': 4, 'GQ': 5, 'GI': 6}
NMEA_TALKER_CONSTELLATIONS = {
    talker: NMEA_SYSTEM_NAMES[system_id] for talker, system_id in NMEA_TALKER_SYSTEM_IDS.items()
}


def ubx_system_name(system_id: int) -> str:
    """Canonical constellation name for a u-blox ``gnssId``."""
    if 0 <= system_id < len(UBX_GNSS_SYSTEMS):
        return UBX_GNSS_SYSTEMS[system_id]
    return f'GNSS {system_id}'


def nmea_system_name(system_id: int | None) -> str | None:
    """Canonical constellation name for an NMEA 4.10+ GSA System ID."""
    return NMEA_SYSTEM_NAMES.get(system_id) if system_id is not None else None


_BLOCK_KEYS = {
    'sensor_type': 'Sensor', 'data_type': 'Type', 'sensor_id': 'Sensor', 'key_id': 'Key',
    'port_id': 'Port', 'port': 'Port', 'target': 'Target', 'pin_id': 'Pin', 'block_id': 'RF',
    'patch_address': 'Patch', 'fence_id': 'Fence',
}


def track_label(row: dict) -> str | None:
    """Identify a repeated observation before column selection can remove its keys."""
    if 'block' not in row:
        return None
    if 'sv_id' in row:
        system = row.get('gnss_id')
        if system is not None:
            prefix = ubx_system_name(system)
        else:
            prefix = row.get('talker', 'SV')
            if 'system_id' in row:
                prefix += f" sys {row['system_id']}"
        label = f"{prefix} {row['sv_id']:02d}"
        signal = row.get('sig_id', row.get('signal_id'))
        if signal is not None:
            label += f' · sig {signal}'
        if row.get('freq_id'):
            label += f" · freq {row['freq_id']}"
        return label
    if 'svid' in row:
        return f"System {row['sv_sys']} · SV {row['svid']}"
    if 'sensor_id_res' in row:
        return f"Sensor {row['sensor_id_res']} · axis {row['sensor_type']} · result {row['res_type']}"
    if 'provider_id' in row:
        return f"Provider {row['provider_id']} · type {row['data_type']}"
    for key, label in _BLOCK_KEYS.items():
        if key in row:
            return f'{label} {row[key]}'
    return f"Block {row['block']}"


@dataclass(slots=True)
class Message:
    name: str
    fields: dict
    itow_ms: int | None = None
    blocks: list[dict] | None = None

    @property
    def clock(self) -> float | None:
        if self.itow_ms is not None and 0 <= self.itow_ms < 604_800_000:
            return self.itow_ms / 1000
        return self.fields.get('utc_day_s')


@dataclass(slots=True)
class MessageType:
    count: int = 0
    samples: int = 0
    timed: bool = False
    fields: dict[str, type] = field(default_factory=dict)

    def observe(self, message: Message) -> None:
        self.count += 1
        self.samples += len(message.blocks) if message.blocks else 1
        self.timed |= message.clock is not None
        for key, value in message.fields.items():
            self.fields.setdefault(key, type(value))
        if message.blocks:
            self.fields.setdefault('block', int)
            for block in message.blocks:
                for key, value in block.items():
                    self.fields.setdefault(key, type(value))

    def summary(self) -> dict:
        return {'count': self.count, 'samples': self.samples, 'timed': self.timed, 'fields': list(self.fields),
                'text_fields': [name for name, kind in self.fields.items() if kind is str]}


def samples(message: Message, timestamp: float | None) -> Iterator[dict]:
    """All observations in one frame share its resolved epoch, not its raw clock."""
    row = message.fields
    row['timestamp'] = timestamp
    if message.blocks:
        for index, block in enumerate(message.blocks, 1):
            yield {**row, 'block': index, **block}
    else:
        yield row
