"""Built-in reusable general extraction templates for common automotive logs."""
from __future__ import annotations

BUILTIN_TEMPLATES: list[dict] = [
    {
        "id": "tpl-someip-header",
        "name": "SOME/IP Packet Stream",
        "category": "Network / PCAP",
        "description": "Filters decoded SOME/IP PCAP records and extracts service, method, session, length, and return code.",
        "config": {
            "mode": "guided",
            "criteria_mode": "all",
            "case_sensitive": False,
            "criteria": [{"operator": "contains", "text": "SOME/IP"}],
            "field_rules": [
                {"source_label": "service_id", "field_name": "service_id", "value_type": "hex"},
                {"source_label": "method_id", "field_name": "method_id", "value_type": "hex"},
                {"source_label": "session_id", "field_name": "session_id", "value_type": "hex"},
                {"source_label": "length", "field_name": "length", "value_type": "number"},
                {"source_label": "return_code", "field_name": "return_code", "value_type": "hex"},
            ],
            "timestamp_field": "",
            "unit": "auto",
            "binary": [],
        },
    },
    {
        "id": "tpl-binary-payload",
        "name": "Binary Payload Decoder (Counter + Signal)",
        "category": "Network / Binary",
        "description": "Template decoding a big-endian u16 sequence counter and f32 signal from payload_hex bytes.",
        "config": {
            "mode": "guided",
            "criteria_mode": "all",
            "case_sensitive": False,
            "criteria": [{"operator": "contains", "text": "payload_hex"}],
            "field_rules": [
                {"source_label": "service_id", "field_name": "service_id", "value_type": "hex"},
            ],
            "timestamp_field": "",
            "unit": "auto",
            "binary": [
                {"field_name": "seq_counter", "offset": 0, "type": "u16", "endian": "big", "scale": 1.0},
                {"field_name": "signal_val", "offset": 2, "type": "f32", "endian": "big", "scale": 1.0},
            ],
        },
    },
]
