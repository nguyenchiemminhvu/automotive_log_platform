## Responsive multi-window comparison workspace

- Replaced the forced single-column panel stack with a responsive CSS grid. Auto mode fits as many readable cards as the available width allows; explicit 1-, 2-, and 3-column modes are available from the toolbar.
- Moved Guided Matching and Advanced Regex into a compact, collapsed-by-default **Filter & extraction** disclosure. Its summary shows the matcher terms / mode and configured field count so filters remain distinguishable while collapsed.
- Reworked each card header and source-file row to keep the panel title, status, and per-window source selector compact.
- Added a dedicated drag handle so users can reorder cards without making the entire visualization draggable.
- Made cards vertically resizable from the bottom-right edge; chart/table content flexes to use the available card height.
- Persisted the chosen grid column mode alongside existing panel configuration and order.
- Updated README workflow and UI documentation.

# Update notes

## DLT upload and session naming update

- Fixed automatic upload-format selection: uploads stored with the `AUTO` sentinel now run content/extension detection during completion instead of returning `Unsupported format`.
- Added DLT v1 verbose scalar/string decoding for common argument types and mapped DLT application/context IDs correctly.
- Converted DLT v1 storage timestamps from the recording's little-endian storage extension into ISO-8601 UTC. Kept ECU-relative message time as a separate field.
- Made DLT records searchable as human-readable log text, including the decoded named GNSS values.
- Added byte-aware file-size labels and live upload progress in the sidebar.
- Added session rename controls and API-side validation for empty/oversized names.
- Added regression tests using the uploaded `gnss_positioning.dlt` fixture.

For detailed results and the command to run tests, see `VALIDATION.md`.

## GNSS map and chart-control update

- Replaced the non-functional map placeholder with an interactive Leaflet map using OpenStreetMap tiles, a trajectory polyline, start/end markers, pan/zoom, and point popups.
- Added explicit Latitude, Longitude, and optional Altitude selectors with automatic field-name detection for common GNSS column names (including uppercase `LAT` / `LON`).
- Added `GET /api/profiles/{id}/geo`, which validates coordinate ranges, orders points by the extracted time field when available, and samples large profiles in bounded batches.
- Hid the Time axis selector except for time-series and area charts; renamed it from Timestamp to Time axis to clarify its role. Map controls now focus on coordinate fields rather than table sorting.
- Added regression coverage using the supplied DLT fixture to confirm the GNSS profile produces all five map points.

## Per-analysis-window source log selection

- Added a source file dropdown to every analysis window. Each window can independently select one uploaded log file in the current session.
- Regex preview and extraction now submit only the selected file ID; tables, charts, exports, and map visualizations inherit that file scope through the saved profile.
- Persisted each window's source file ID in the workspace layout and restore it when reopening a session.
- Prevented preview/extraction until the selected file has completed indexing; file status refreshes automatically while indexing is in progress.
- Added server-side ownership and readiness validation to prevent cross-session file access and incomplete-file analysis.
- Preserved empty-file-list behavior for API compatibility with older clients.


## Vertical analysis-window layout

- Replaced the two-column analysis-panel grid with a single full-width vertical stack at all viewport widths.
- Ensured every analysis panel stretches to the full available workspace width, giving wide extracted-field lists and tables more room.
- Kept **Add window** append behavior, so new analysis windows appear at the bottom of the stack.
- Preserved optional drag-to-reorder behavior and persisted panel ordering.

## Guided matching for new users

- Added Guided matching beside Advanced regex.
- Added literal text matching: contains, whole word, exact line, starts with, ends with, and does not contain.
- Added guided extraction of labeled numeric, numeric-list, and text-token values, including optional square/curly/round wrappers and `:` / `=` / whitespace separators.
- Added GNSS and CPU-list presets; guided patterns retain their UI settings when saved and reused, while legacy regex patterns remain available through Advanced regex.
- Added original log-message text to extracted-record queries and table results.
- Added a backward-compatible SQLite migration for saved matcher configuration.
- Added backend regression coverage for event matching, negative matching, field wrappers, numeric lists, quoted text, and the actual GNSS DLT fixture.


## Multi-criteria Guided Matching and UI field mapping

- Split Guided Matching into independent **Line matching criteria** and **Extract fields** sections, so filtering and field extraction can be combined in the same analysis window.
- Added multiple per-line criteria with **Match ALL (AND)** / **Match ANY (OR)**, and per-criterion operators: Contains, Whole word, Does not contain, Starts with, Ends with, and Exact line.
- Added separate Log label and Output column inputs for every extraction field, plus Number, Number list, and Text value types. For example, `LAT` can be mapped to the output column `latitude` without writing named capture groups.
- Added a GNSS AND FIX example, GNSS position preset, and CPU list preset.
- Moved guided matcher compilation to the backend. Preview, indexing, and saved-pattern compilation now use the same validated structured matcher configuration.
- Preserved existing advanced regex behavior and restored older saved simple matcher layouts/patterns into the new rule-builder model.
- Added regression tests for AND/OR semantics, whole-word boundaries, negative criteria, output-column mapping, numeric lists, text fields, saved patterns, and the complete preview/index extraction path.


## DLT timestamp selection and generated-regex visibility

- Added a Guided Matching checkbox for the decoded DLT storage-header timestamp. It is enabled by default when an analysis window selects a DLT file and adds the ISO-8601 UTC value as the `timestamp` extraction column.
- Added `include_dlt_timestamp` to the structured guided-matcher configuration. The generated matcher captures the timestamp prefix already supplied by the DLT v1 parser, without requiring users to write a `(?P<timestamp>...)` group. Timestamp-only guided extraction is supported.
- Added `POST /api/matcher/compile` so the frontend can display the exact regex and flags produced by the same backend compiler used for preview and indexing.
- Added a live, read-only Generated advanced regex panel and an **Open in Advanced regex** action so users can inspect and continue editing the generated expression.
- Restored the DLT timestamp option from saved workspace layouts and saved guided patterns. Existing non-DLT patterns and advanced regex workflows remain unchanged.
- Added tests for DLT timestamp capture on the supplied binary fixture, timestamp-only extraction, generated-regex API parity, and the full selected-file preview/profile extraction path.
