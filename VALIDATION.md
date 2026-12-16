# Validation report — Multi-criteria Guided Matching update

## Backend

- 42 backend unit/integration tests pass.
- Structured Guided Matching is compiled by the backend from UI criteria and field definitions; no named-group regex is required from the user.
- Multiple line criteria tested with ALL (AND) and ANY (OR), including whole-word matching and does-not-contain combined with other criteria.
- Field extraction tested independently from criteria, including separate source labels and output column names; numeric, numeric-list and quoted text values; `:`, `=`, and whitespace separators; square, curly, round and angle wrappers.
- The integrated preview/profile path was tested with a selected file containing GNSS and FIX lines; only the same line containing both criteria was extracted and LAT/LON were mapped to user-selected output names.
- The bundled GNSS DLT fixture was tested with the new `GNSS` AND `FIX` criteria and UI-selected `latitude`, `longitude`, and `altitude_m` output columns; all five records matched.
- The GNSS preset was tested against the bundled `gnss_positioning.dlt` fixture and extracts LAT, LON and ALT_M for all five records.
- Numbered captures remain available for unnamed regex groups; named groups no longer generate duplicate `group_N` columns.
- Saved guided matcher configuration is persisted and restored, and the SQLite migration from the previous `patterns` table schema is tested.
- Extracted-record queries return original source text and preserve numeric sorting.

## Frontend

- `App.tsx`, `GeoMap.tsx` and `main.tsx` pass TypeScript TSX syntax transpilation with no syntax diagnostics after the DLT timestamp UI and generated-regex panel changes.
- The UI requests its live generated expression from `POST /api/matcher/compile`; it therefore displays the same backend-compiled pattern and flags used by preview and indexing. The **Open in Advanced regex** action transfers that expression into the editable regex field.
- The DLT timestamp selector is shown for DLT source files, defaults on when a DLT source is selected, and contributes a named `timestamp` capture to the generated expression.
- A complete Vite production build was not run: no frontend dependencies were cached (`npm install --offline` failed with `ENOTCACHED` for `@types/leaflet`), and an online `npm install` attempt timed out in this environment. Run `docker compose build --no-cache web` where the npm registry is reachable to perform the complete build.

## DLT timestamp and regex generation tests

- The exact supplied DLT binary fixture returns five preview matches with extracted ISO-8601 storage timestamps.
- Persistent profile extraction returns the same five timestamped rows and preserves the GNSS latitude/longitude values.
- Timestamp-only guided extraction works; records without the DLT ISO timestamp prefix do not match.
- Timestamp group-name collisions are resolved without overwriting other selected extraction fields.
- The compile endpoint returns the exact same regex and flags as `build_guided_matcher`.

## Package

- Source includes the frontend, backend, database migration, tests, deployment files and GNSS fixture.
- ZIP integrity is checked after creation.
