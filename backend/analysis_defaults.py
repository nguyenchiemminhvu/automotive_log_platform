"""Analysis defaults shared by API request schemas and numeric modules.

Kept separate from :mod:`backend.config` so importing the numeric modules does
not trigger config's filesystem side effects.
"""

DEFAULT_ANALYSIS_PERIOD_MS = 1000.0
DEFAULT_ANALYSIS_TOLERANCE_MS = 25.0
DEFAULT_JITTER_MODULUS = 65536
DEFAULT_STAT_WINDOW = 30
DEFAULT_STAT_BINS = 25
DEFAULT_STAT_ALPHA = 0.2
DEFAULT_SKETCH_K = 10
