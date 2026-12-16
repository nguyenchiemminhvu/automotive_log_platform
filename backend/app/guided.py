"""Compile UI-authored guided matching rules into a Python regular expression.

Users never need to write regular expressions for this mode. The UI sends a
structured list of line criteria and extraction-field definitions; this module
validates those definitions and builds the expression used by preview/indexing.
"""
from __future__ import annotations

import re
from typing import Any


_NUMBER = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
_MAX_RULES = 64
_MAX_TEXT_LENGTH = 500
_DLT_ISO_TIMESTAMP = r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z"


def _group_name(value: str, used: set[str]) -> str:
    name = re.sub(r"[^A-Za-z0-9_]", "_", value.strip().lower())
    if not name or name[0].isdigit():
        name = f"field_{name}"
    name = name[:80]
    base = name
    suffix = 2
    while name in used:
        tail = f"_{suffix}"
        name = f"{base[:80-len(tail)]}{tail}"
        suffix += 1
    used.add(name)
    return name


def _criterion_assertion(criterion: dict[str, Any]) -> str:
    text = str(criterion.get("text", "")).strip()
    if not text:
        raise ValueError("Every line-matching criterion must contain text")
    if len(text) > _MAX_TEXT_LENGTH:
        raise ValueError(f"Criterion text must be {_MAX_TEXT_LENGTH} characters or fewer")

    literal = re.escape(text)
    operator = str(criterion.get("operator", "contains")).lower()
    if operator == "contains":
        return rf"(?=.*?{literal})"
    if operator in {"whole", "whole_word"}:
        return rf"(?=.*?(?<![A-Za-z0-9_]){literal}(?![A-Za-z0-9_]))"
    if operator in {"not_contains", "does_not_contain"}:
        return rf"(?!.*?{literal})"
    if operator in {"starts", "starts_with"}:
        return rf"(?=^\s*{literal})"
    if operator in {"ends", "ends_with"}:
        return rf"(?=.*?{literal}\s*$)"
    if operator in {"exact", "exact_line"}:
        return rf"(?=^\s*{literal}\s*$)"
    raise ValueError(f"Unsupported criterion operator: {operator}")


def build_guided_matcher(config: dict[str, Any]) -> tuple[str, str]:
    """Return ``(regex, flags)`` for a UI guided-matcher config.

    Config shape::

        {
          "mode": "guided",
          "criteria_mode": "all" | "any",
          "case_sensitive": false,
          "include_dlt_timestamp": true,
          "criteria": [{"text": "GNSS", "operator": "contains"}],
          "field_rules": [{
            "source_label": "LAT", "field_name": "latitude",
            "value_type": "number"
          }]
        }

    Matching criteria and extraction fields are deliberately independent, so a
    user can filter lines by several terms and extract several fields from the
    same matching line.
    """
    if not isinstance(config, dict):
        raise ValueError("Guided matcher configuration must be an object")

    raw_criteria = config.get("criteria") or []
    raw_fields = config.get("field_rules") or config.get("fieldRules") or []
    if not isinstance(raw_criteria, list) or not isinstance(raw_fields, list):
        raise ValueError("Criteria and extraction fields must be lists")
    if len(raw_criteria) > _MAX_RULES or len(raw_fields) > _MAX_RULES:
        raise ValueError(f"A maximum of {_MAX_RULES} criteria and fields is supported")
    include_dlt_timestamp = bool(
        config.get("include_dlt_timestamp", config.get("includeDltTimestamp", False))
    )
    if not raw_criteria and not raw_fields and not include_dlt_timestamp:
        raise ValueError("Add at least one line criterion, extraction field, or DLT timestamp")

    criteria = [_criterion_assertion(item) for item in raw_criteria]
    combine = str(config.get("criteria_mode", config.get("criteriaMode", "all"))).lower()
    if combine not in {"all", "any"}:
        raise ValueError("Criteria mode must be 'all' or 'any'")

    if not criteria:
        match_prefix = "^"
    elif combine == "all":
        # Every assertion is evaluated against the same complete log line.
        match_prefix = "^" + "".join(criteria)
    else:
        # An OR group: any one complete criterion is sufficient.
        match_prefix = "^(?:" + "|".join(criteria) + ")"

    # DLT v1 storage timestamps are decoded by the parser and prepended to
    # each indexed message as an ISO-8601 UTC token. Expose that standard field
    # directly instead of asking users to construct a capture group themselves.
    used_groups: set[str] = set()
    timestamp_prefix = ""
    if include_dlt_timestamp:
        used_groups.add("timestamp")
        timestamp_prefix = rf"(?P<timestamp>{_DLT_ISO_TIMESTAMP})\s+"

    field_assertions: list[str] = []
    for index, rule in enumerate(raw_fields, start=1):
        if not isinstance(rule, dict):
            raise ValueError(f"Extraction field {index} must be an object")
        # label is accepted for patterns saved by earlier Guided Matching builds.
        source_label = str(rule.get("source_label", rule.get("sourceLabel", rule.get("label", "")))).strip()
        field_name = str(rule.get("field_name", rule.get("fieldName", source_label))).strip()
        value_type = str(rule.get("value_type", rule.get("valueType", "number"))).lower()
        if not source_label:
            raise ValueError(f"Extraction field {index} needs a log label")
        if not field_name:
            raise ValueError(f"Extraction field {index} needs an output column name")
        if len(source_label) > _MAX_TEXT_LENGTH or len(field_name) > _MAX_TEXT_LENGTH:
            raise ValueError("Extraction field labels must be 500 characters or fewer")

        if value_type == "number":
            capture = _NUMBER
        elif value_type == "number_list":
            capture = rf"{_NUMBER}(?:\s*,\s*{_NUMBER})*"
        elif value_type == "text":
            capture = r'(?:"[^"]*"|\'[^\']*\'|[^\s,;\]\}\)<>]+)'
        else:
            raise ValueError(f"Unsupported value type for field {field_name}: {value_type}")

        group = _group_name(field_name, used_groups)
        label = re.escape(source_label)
        field_assertions.append(
            rf"(?=.*?(?<![A-Za-z0-9_]){label}(?![A-Za-z0-9_])"
            rf"\s*(?:[:=]\s*|\s+)(?:[\[\{{\(<]\s*)?"
            rf"(?P<{group}>{capture})(?:\s*[\]\}}\)>])?)"
        )

    regex = r"^" + timestamp_prefix + match_prefix.lstrip("^") + "".join(field_assertions) + r".*$"
    flags = "" if bool(config.get("case_sensitive", config.get("caseSensitive", False))) else "i"
    return regex, flags
