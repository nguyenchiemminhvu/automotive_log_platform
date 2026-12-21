"""Receiver fields and observations projected onto the positioning clock."""
from dataclasses import dataclass, field
from typing import Iterator


_SYSTEMS = ('GPS', 'SBAS', 'Galileo', 'BeiDou', 'IMES', 'QZSS', 'GLONASS', 'NavIC')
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
            prefix = _SYSTEMS[system] if system < len(_SYSTEMS) else f'GNSS {system}'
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
