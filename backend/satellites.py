"""Normalized GNSS satellite observations for the Satellite View sky chart.

Every supported input ends in the same per-epoch model:

* NMEA 0183: multi-sentence GSV fragments aggregated per epoch, cross-referenced
  with the GSA active-satellite lists (and GSA DOP values when present).
* UBX: NAV-SAT blocks joined by iTOW with NAV-DOP / NAV2-DOP.
* Any other log: rows of an extracted profile mapped to the satellite columns.

The module is pure parsing/geometry; the HTTP endpoint lives in ``main.py``.
"""
from __future__ import annotations

import math
import re
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any, BinaryIO, Callable, Iterable, Iterator, Mapping

from . import nmea, ubx
from .gnss import (
    NMEA_SYSTEM_NAMES,
    NMEA_TALKER_CONSTELLATIONS,
    nmea_system_name,
    ubx_system_name,
)

# Canonical model fields, shared with the chart's column-mapping contract.
CONSTELLATION = 'constellation'
SV_ID = 'sv_id'
CN0_DBHZ = 'cn0_dbhz'
ELEVATION_DEG = 'elevation_deg'
AZIMUTH_DEG = 'azimuth_deg'
USED_IN_FIX = 'used_in_fix'
SATELLITE_FIELDS = (CONSTELLATION, SV_ID, ELEVATION_DEG, AZIMUTH_DEG, CN0_DBHZ, USED_IN_FIX)
REQUIRED_COLUMNS = (CONSTELLATION, SV_ID, CN0_DBHZ, AZIMUTH_DEG, ELEVATION_DEG)
OPTIONAL_COLUMNS = (USED_IN_FIX,)

# Geometry limits of the polar projection and the DOP fallback.
ELEVATION_MIN_DEG = 0.0
ELEVATION_MAX_DEG = 90.0
AZIMUTH_MAX_DEG = 360.0
MIN_DOP_SATELLITES = 4
# NAV-DOP reports 0xFFFF for "not available" (655.35 after the /100 scale);
# NMEA uses 99.9 as its "not available" placeholder. Both exceed any useful DOP.
DOP_MAX_VALID = 99.0
DOP_DECIMALS = 3

GSV = 'GSV'
GSA = 'GSA'
NAV_SAT = 'NAV-SAT'
UBX_DOP_NAMES = ('NAV-DOP', 'NAV2-DOP')
_NMEA_DOP_FIELDS = ('pdop', 'hdop', 'vdop')
# NAV-DOP may arrive after the NAV-SAT burst; keep a bounded window for pairing.
_PENDING_UBX_EPOCHS = 32
_GNSS = 'GNSS'
_MISSING = object()
_NUMBER = re.compile(r'[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?')
_INTEGER = re.compile(r'[+-]?\d+')
_CONSTELLATION_ALIASES = {
    'gps': 'GPS', 'sbas': 'SBAS', 'galileo': 'Galileo', 'gal': 'Galileo',
    'beidou': 'BeiDou', 'bds': 'BeiDou', 'compass': 'BeiDou',
    'qzss': 'QZSS', 'glonass': 'GLONASS', 'glo': 'GLONASS', 'navic': 'NavIC',
    'irnss': 'NavIC', 'imes': 'IMES', 'gnss': _GNSS,
}
_TRUTHY = frozenset({'1', 'true', 't', 'yes', 'y', 'used', 'fix', 'fixed'})


@dataclass(slots=True)
class EpochSampler:
    """Bounded, order-preserving epoch sampler.

    Memory stays O(limit). When the buffer overflows, every other kept epoch is
    discarded and the sampling stride doubles, so the returned epochs remain
    evenly spread over the whole recording.
    """

    limit: int
    epochs: list[dict[str, Any]] = field(default_factory=list)
    total_epochs: int = 0
    total_satellites: int = 0
    stride: int = 1

    def add(self, epoch: dict[str, Any]) -> None:
        self.total_epochs += 1
        self.total_satellites += len(epoch['satellites'])
        self.epochs.append(epoch)
        if len(self.epochs) > self.limit:
            self.epochs = self.epochs[::2]
            self.stride *= 2

    @property
    def sampled(self) -> bool:
        return self.stride > 1


def _finite(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        number = float(value)
    elif isinstance(value, str):
        text = value.strip()
        if not text or not _NUMBER.fullmatch(text):
            return None
        number = float(text)
    else:
        return None
    return number if math.isfinite(number) else None


def _elevation(value: Any) -> float | None:
    number = _finite(value)
    if number is None:
        return None
    return min(ELEVATION_MAX_DEG, max(ELEVATION_MIN_DEG, number))


def _azimuth(value: Any) -> float | None:
    number = _finite(value)
    if number is None:
        return None
    return number % AZIMUTH_MAX_DEG


def _is_incomplete(satellite: Mapping[str, Any]) -> bool:
    return any(satellite.get(key) is None for key in (ELEVATION_DEG, AZIMUTH_DEG, CN0_DBHZ))


def _sv_sort_key(sv_id: int | str) -> tuple[int, Any]:
    return (0, sv_id) if isinstance(sv_id, int) else (1, str(sv_id))


def _satellite(constellation: str, sv_id: int, *, elevation: Any, azimuth: Any,
               cn0: Any, used: bool) -> dict[str, Any]:
    return {
        CONSTELLATION: constellation,
        SV_ID: sv_id,
        ELEVATION_DEG: _elevation(elevation),
        AZIMUTH_DEG: _azimuth(azimuth),
        CN0_DBHZ: _finite(cn0),
        USED_IN_FIX: bool(used),
    }


# ---------------------------------------------------------------------------
# DOP geometry
# ---------------------------------------------------------------------------

def _invert(matrix: list[list[float]]) -> list[list[float]] | None:
    """Gauss-Jordan inverse with partial pivoting; ``None`` when singular."""
    size = len(matrix)
    augmented = [
        [float(value) for value in row] + [1.0 if i == j else 0.0 for j in range(size)]
        for i, row in enumerate(matrix)
    ]
    for column in range(size):
        pivot = max(range(column, size), key=lambda row: abs(augmented[row][column]))
        if abs(augmented[pivot][column]) <= 1e-12:
            return None
        augmented[column], augmented[pivot] = augmented[pivot], augmented[column]
        scale = augmented[column][column]
        augmented[column] = [value / scale for value in augmented[column]]
        for row in range(size):
            if row == column:
                continue
            factor = augmented[row][column]
            if factor:
                augmented[row] = [
                    value - factor * other
                    for value, other in zip(augmented[row], augmented[column])
                ]
    inverse = [row[size:] for row in augmented]
    if any(not math.isfinite(value) for row in inverse for value in row):
        return None
    return inverse


def compute_dop(satellites: Iterable[Mapping[str, Any]], *, fix_flags_available: bool) -> dict[str, float] | None:
    """Approximate PDOP/HDOP/VDOP from satellite geometry.

    Uses the used-in-fix satellites when fix flags exist, otherwise every
    tracked satellite with a valid elevation and azimuth. Returns ``None`` when
    fewer than four satellites are available or the normal matrix is singular.
    """
    usable = [
        sat for sat in satellites
        if sat.get(ELEVATION_DEG) is not None and sat.get(AZIMUTH_DEG) is not None
    ]
    if fix_flags_available:
        usable = [sat for sat in usable if sat.get(USED_IN_FIX)]
    if len(usable) < MIN_DOP_SATELLITES:
        return None
    rows: list[tuple[float, float, float, float]] = []
    for sat in usable:
        elevation = math.radians(float(sat[ELEVATION_DEG]))
        azimuth = math.radians(float(sat[AZIMUTH_DEG]))
        horizontal = math.cos(elevation)
        rows.append((
            horizontal * math.sin(azimuth),
            horizontal * math.cos(azimuth),
            math.sin(elevation),
            1.0,
        ))
    normal = [[sum(row[i] * row[j] for row in rows) for j in range(4)] for i in range(4)]
    q = _invert(normal)
    if q is None:
        return None
    pdop = math.sqrt(max(0.0, q[0][0] + q[1][1] + q[2][2]))
    hdop = math.sqrt(max(0.0, q[0][0] + q[1][1]))
    vdop = math.sqrt(max(0.0, q[2][2]))
    return {
        'pdop': round(pdop, DOP_DECIMALS),
        'hdop': round(hdop, DOP_DECIMALS),
        'vdop': round(vdop, DOP_DECIMALS),
    }


def _reported_dop(fields: Mapping[str, Any], keys: tuple[str, ...]) -> dict[str, float] | None:
    dop: dict[str, float] = {}
    for key in keys:
        value = _finite(fields.get(key))
        if value is not None and 0 < value < DOP_MAX_VALID:
            dop[key] = value
    return dop or None


# ---------------------------------------------------------------------------
# NMEA 0183
# ---------------------------------------------------------------------------

@dataclass(slots=True)
class _NmeaEpoch:
    # (talker, total messages, message number, signal id, satellite blocks)
    gsv: list[tuple[str, int, int, int | None, list[dict[str, Any]]]] = field(default_factory=list)
    # (constellation or None, PRNs, DOP fields, whether the solution uses them)
    gsa: list[tuple[str | None, list[int], dict[str, float], bool]] = field(default_factory=list)


def _gsv_fragment(message) -> tuple[str, int, int, int | None, list[dict[str, Any]]] | None:
    row = message.fields
    total, part = row.get('num_msgs'), row.get('msg_num')
    if not isinstance(total, int) or not isinstance(part, int) or total < 1 or not 1 <= part <= total:
        return None
    blocks: list[dict[str, Any]] = []
    for block in message.blocks or []:
        sv_id = block.get('sv_id')
        if sv_id is None:
            continue
        blocks.append({
            SV_ID: sv_id,
            ELEVATION_DEG: _elevation(block.get('elevation_deg')),
            AZIMUTH_DEG: _azimuth(block.get('azimuth_deg')),
            CN0_DBHZ: _finite(block.get('snr_dbhz')),
        })
    return row.get('talker', ''), total, part, row.get('signal_id'), blocks


def _gsa_fragment(message, fields: list[str]) -> tuple[str | None, list[int], dict[str, float], bool]:
    row = message.fields
    system = nmea_system_name(row.get('system_id'))
    if system is None:
        # Pre-4.10 GSA sentences identify the constellation through the talker.
        system = NMEA_TALKER_CONSTELLATIONS.get(row.get('talker', ''))
    dimension_text = fields[2] if len(fields) > 2 else ''
    dimension = int(dimension_text) if _INTEGER.fullmatch(dimension_text) else None
    satellites = [block['sv_id'] for block in (message.blocks or []) if block.get('sv_id') is not None]
    dop = {
        key: value for key in _NMEA_DOP_FIELDS
        if (value := _finite(row.get(key))) is not None
    }
    # Only a 2D/3D fix lists active satellites; dimension 1 means "no fix".
    return system, satellites, dop, bool(dimension and dimension > 1)


def _signal_score(satellite: Mapping[str, Any]) -> tuple:
    cn0 = satellite.get(CN0_DBHZ)
    return (
        cn0 is not None,
        cn0 if cn0 is not None else float('-inf'),
        satellite.get(ELEVATION_DEG) is not None,
        satellite.get(AZIMUTH_DEG) is not None,
    )


def _finalize_nmea(state: _NmeaEpoch, timestamp: float) -> dict[str, Any] | None:
    used_by_system: dict[str | None, set[int]] = {}
    gsa_present = False
    best_dop: dict[str, float] | None = None
    best_rank = (-1, -1)
    systems_by_sat: dict[int, set[str]] = {}
    for system, sv_ids, dop, active in state.gsa:
        gsa_present = True
        if active:
            used_by_system.setdefault(system, set()).update(sv_ids)
            if system in NMEA_SYSTEM_NAMES.values():
                for sv_id in sv_ids:
                    systems_by_sat.setdefault(sv_id, set()).add(system)
        if dop:
            rank = (len(sv_ids) if active else 0, len(dop))
            if rank > best_rank:
                best_rank, best_dop = rank, dop

    satellites: dict[tuple[str, int], dict[str, Any]] = {}
    for talker, _total, _part, _signal, blocks in state.gsv:
        for block in blocks:
            sv_id = block[SV_ID]
            if talker == 'GN':
                # GN GSV does not name its constellation. Use an unambiguous GSA
                # System ID match when available, otherwise keep a generic group.
                systems = systems_by_sat.get(sv_id)
                constellation = next(iter(systems)) if systems and len(systems) == 1 else _GNSS
            else:
                constellation = NMEA_TALKER_CONSTELLATIONS.get(talker, talker or 'Unknown')
            key = (constellation, sv_id)
            candidate = {
                CONSTELLATION: constellation,
                SV_ID: sv_id,
                ELEVATION_DEG: block[ELEVATION_DEG],
                AZIMUTH_DEG: block[AZIMUTH_DEG],
                CN0_DBHZ: block[CN0_DBHZ],
                USED_IN_FIX: False,
            }
            existing = satellites.get(key)
            # The same SV can appear in several signal groups; keep the strongest.
            if existing is None or _signal_score(candidate) > _signal_score(existing):
                satellites[key] = candidate
    if not satellites:
        return None

    for satellite in satellites.values():
        sv_id = satellite[SV_ID]
        constellation = satellite[CONSTELLATION]
        satellite[USED_IN_FIX] = any(
            sv_id in sv_ids and (
                (system is None and constellation == _GNSS)
                or system == constellation
                or (system is not None and constellation == _GNSS)
            )
            for system, sv_ids in used_by_system.items()
        )
    ordered = sorted(satellites.values(), key=lambda sat: (sat[CONSTELLATION], _sv_sort_key(sat[SV_ID])))
    fix_flags = gsa_present

    if best_dop:
        dop = _reported_dop(best_dop, _NMEA_DOP_FIELDS)
        dop_source = 'reported' if dop else None
    else:
        dop, dop_source = None, None
    if dop is None:
        dop = compute_dop(ordered, fix_flags_available=fix_flags)
        dop_source = 'computed' if dop else None

    groups: dict[tuple[str, int | None], dict[str, Any]] = {}
    for talker, total, part, signal, _blocks in state.gsv:
        group = groups.setdefault((talker, signal), {'total': total, 'parts': set()})
        group['total'] = max(group['total'], total)
        group['parts'].add(part)
    complete = all(len(group['parts']) == group['total'] for group in groups.values())

    return {
        'timestamp': timestamp,
        'satellites': ordered,
        'dop': dop,
        'dop_source': dop_source,
        'fix_flags': fix_flags,
        'complete': complete,
    }


def collect_nmea(source: BinaryIO, advance: Callable[[int], None],
                 epochs: Iterator[float], limit: int) -> dict[str, Any]:
    """Aggregate GSV fragments and GSA references per NMEA epoch."""
    sampler = EpochSampler(limit)
    current: _NmeaEpoch | None = None
    current_stamp: float | None = None
    skipped = 0
    incomplete = 0

    def flush() -> None:
        nonlocal current, current_stamp, incomplete
        if current is not None and current_stamp is not None:
            epoch = _finalize_nmea(current, current_stamp)
            if epoch is not None:
                incomplete += sum(1 for sat in epoch['satellites'] if _is_incomplete(sat))
                sampler.add(epoch)
        current = None
        current_stamp = None

    for sentence, timestamp in nmea.iter_sentences(source, advance, epochs):
        if timestamp is None:
            continue
        if current is not None and timestamp != current_stamp:
            flush()
        if current is None:
            current, current_stamp = _NmeaEpoch(), timestamp
        kind, fields, _utc, _count = sentence
        if kind == GSV:
            fragment = _gsv_fragment(nmea._message(*sentence))
            if fragment is None:
                skipped += 1
                continue
            current.gsv.append(fragment)
        elif kind == GSA:
            current.gsa.append(_gsa_fragment(nmea._message(*sentence), fields))
    flush()
    return _result(
        scope='source', source='NMEA GSV/GSA', sampler=sampler, skipped=skipped, incomplete=incomplete,
        notes=('GSV fragments are combined per epoch; GSA supplies used-in-fix status and DOP.',),
    )


# ---------------------------------------------------------------------------
# UBX
# ---------------------------------------------------------------------------

def _ubx_satellites(message) -> list[dict[str, Any]]:
    satellites: list[dict[str, Any]] = []
    for block in message.blocks or []:
        sv_id, gnss_id = block.get('sv_id'), block.get('gnss_id')
        if sv_id is None or gnss_id is None:
            continue
        satellites.append(_satellite(
            ubx_system_name(int(gnss_id)), int(sv_id),
            elevation=block.get('elev_deg'), azimuth=block.get('azim_deg'),
            cn0=block.get('cno_dbhz'), used=bool(block.get('sv_used')),
        ))
    return satellites


def collect_ubx(source: BinaryIO, advance: Callable[[int], None], limit: int) -> dict[str, Any]:
    """Join NAV-SAT with NAV-DOP/NAV2-DOP by the unwrapped iTOW clock."""
    clock = ubx.ReceiverClock()
    sampler = EpochSampler(limit)
    pending: OrderedDict[int, dict[str, Any]] = OrderedDict()
    skipped = 0
    incomplete = 0

    def emit(key: int, state: dict[str, Any]) -> None:
        nonlocal incomplete
        satellites = state.get('sats')
        if not satellites:
            return
        reported = state.get('dop')
        if reported:
            dop, dop_source = reported, 'reported'
        else:
            dop = compute_dop(satellites, fix_flags_available=True)
            dop_source = 'computed' if dop else None
        incomplete += sum(1 for sat in satellites if _is_incomplete(sat))
        sampler.add({
            'timestamp': key / 1000,
            'satellites': satellites,
            'dop': dop,
            'dop_source': dop_source,
            'fix_flags': True,
            'complete': True,
        })

    for message in ubx.iter_messages(source, advance):
        key = clock.advance(message)
        if key is None:
            continue
        if message.name == NAV_SAT:
            entry = pending.setdefault(key, {'sats': None, 'dop': None})
            entry['sats'] = _ubx_satellites(message)
        elif message.name in UBX_DOP_NAMES:
            entry = pending.setdefault(key, {'sats': None, 'dop': None})
            if entry['dop'] is None:
                entry['dop'] = _reported_dop(message.fields, _NMEA_DOP_FIELDS)
        else:
            continue
        while len(pending) > _PENDING_UBX_EPOCHS:
            old_key, old_state = pending.popitem(last=False)
            emit(old_key, old_state)
    for key, state in pending.items():
        emit(key, state)
    return _result(
        scope='source', source='UBX NAV-SAT / NAV-DOP', sampler=sampler, skipped=skipped,
        incomplete=incomplete,
        notes=('NAV-SAT blocks are joined by iTOW; NAV-DOP is preferred over geometry.',),
    )


# ---------------------------------------------------------------------------
# Generic / mapped profile rows
# ---------------------------------------------------------------------------

def _constellation(value: Any, column: str = '') -> str | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if not math.isfinite(float(value)):
            return None
        if not float(value).is_integer():
            return str(value)
        numeric: int | None = int(value)
    else:
        text = str(value).strip()
        if not text:
            return None
        alias = _CONSTELLATION_ALIASES.get(re.sub(r'[^a-z0-9]', '', text.lower()))
        if alias:
            return alias
        if _INTEGER.fullmatch(text) and len(text) <= 3:
            numeric = int(text)
        else:
            return text
    label = re.sub(r'[^a-z0-9]', '', column.lower())
    if numeric is not None:
        if 'gnss' in label:
            return ubx_system_name(numeric)
        if 'sys' in label:
            return nmea_system_name(numeric) or str(numeric)
        return str(numeric)
    return None


def _sv_id(value: Any) -> int | str | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            return None
        return int(value) if value.is_integer() else str(value)
    text = str(value).strip()
    if not text:
        return None
    if _INTEGER.fullmatch(text) and len(text) <= 6:
        return int(text)
    number = _finite(text)
    if number is not None and number.is_integer():
        return int(number)
    return text


def _truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return math.isfinite(float(value)) and float(value) != 0
    if isinstance(value, str):
        return value.strip().lower() in _TRUTHY
    return False


def collect_mapped(rows: Iterable[Mapping[str, Any]], mapping: Mapping[str, str],
                   limit: int) -> dict[str, Any]:
    """Build epochs from consecutive profile rows mapped to the satellite model."""
    sampler = EpochSampler(limit)
    skipped = 0
    incomplete = 0
    current: dict[str, Any] | None = None
    current_key: Any = _MISSING
    used_column = mapping.get(USED_IN_FIX, '')

    def flush() -> None:
        nonlocal current, current_key, incomplete
        if current is not None and current['satellites']:
            fix_flags = current['fix_flags']
            dop = compute_dop(current['satellites'], fix_flags_available=fix_flags)
            current['dop'] = dop
            current['dop_source'] = 'computed' if dop else None
            incomplete += sum(1 for sat in current['satellites'] if _is_incomplete(sat))
            sampler.add(current)
        current = None
        current_key = _MISSING

    for row in rows:
        timestamp = _finite(row.get('time'))
        key = ('time', timestamp) if timestamp is not None else ('row', row.get('@id', id(row)))
        if current is not None and key != current_key:
            flush()
        if current is None:
            current = {
                'timestamp': timestamp,
                'satellites': [],
                'dop': None,
                'dop_source': None,
                'fix_flags': False,
                'complete': True,
            }
            current_key = key
        constellation = _constellation(row.get(mapping[CONSTELLATION]), mapping[CONSTELLATION])
        sv_id = _sv_id(row.get(mapping[SV_ID]))
        if constellation is None or sv_id is None:
            skipped += 1
            continue
        used = False
        if used_column:
            raw = row.get(used_column)
            if raw is not None and raw != '':
                current['fix_flags'] = True
                used = _truthy(raw)
        current['satellites'].append(_satellite(
            constellation, sv_id,
            elevation=row.get(mapping[ELEVATION_DEG]),
            azimuth=row.get(mapping[AZIMUTH_DEG]),
            cn0=row.get(mapping[CN0_DBHZ]),
            used=used,
        ))
    flush()
    return _result(
        scope='profile', source='profile column mapping', sampler=sampler,
        skipped=skipped, incomplete=incomplete, mapping=dict(mapping),
        notes=('Epochs are consecutive profile rows sharing the normalized time column.',),
    )


def _result(*, scope: str, source: str, sampler: EpochSampler, skipped: int = 0,
            incomplete: int = 0, mapping: dict[str, str] | None = None,
            notes: tuple[str, ...] = ()) -> dict[str, Any]:
    epochs = sampler.epochs
    constellations = sorted({
        satellite[CONSTELLATION] for epoch in epochs for satellite in epoch['satellites']
    })
    return {
        'scope': scope,
        'source': source,
        'epochs': epochs,
        'total_epochs': sampler.total_epochs,
        'total_satellites': sampler.total_satellites,
        'returned_epochs': len(epochs),
        'returned_satellites': sum(len(epoch['satellites']) for epoch in epochs),
        'sampled': sampler.sampled,
        'constellations': constellations,
        'skipped_rows': skipped,
        'incomplete_satellites': incomplete,
        'mapping': mapping,
        'notes': list(notes),
    }
