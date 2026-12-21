"""Numeric validation helpers shared by workers and API modules."""
from __future__ import annotations

import math
from typing import Any


def is_finite_number(value: Any) -> bool:
    """True for real finite ``int``/``float`` values (booleans excluded)."""
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )
