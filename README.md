# Automotive Log Workbench

A self-hosted full-stack reference implementation for uploading, indexing, filtering, extracting, and visualizing automotive logs. It supports DLT, PCAP/PCAPNG (using Scapy), CSV, and plain text; regex profiles with named and numbered groups; chunked uploads; persistent workspaces; server-side paging/sorting; and exports.

> **Maturity and protocol note:** This is an engineering MVP/reference implementation, not a certified replacement for CANoe, CANalyzer, Wireshark, or an OEM trace platform. The code includes a streaming ingestion path and basic DLT/SOME-IP parsing. It is not yet production-hardened for untrusted multi-tenant use. Read [known limitations](#known-limitations) before deploying against proprietary or safety-critical traces.

## Run with Docker

Requirements: Docker Engine and Docker Compose v2.

```bash
docker compose up --build
```

Open **http://localhost:8080**. API health: `http://localhost:8080/api/health`; Swagger: `http://localhost:8080/docs`. Files and SQLite data persist under `./data`.

## Run locally

Backend (Python 3.11+):

```bash
cd backend
python -m venv .venv
# Windows: .venv\Scripts\Activate.ps1
# Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
```

Frontend (Node 20+):

```bash
cd frontend
npm install
npm run dev
```

The Vite dev server runs at `http://localhost:5173` and calls `/api` by default; set `VITE_API_BASE=http://localhost:8000/api` when developing without the reverse proxy.

## User workflow

1. Create a session, then upload one or more files from the left panel. Uploads are split into 8 MiB chunks. Use **Rename** to change the session name, or **Delete session** to permanently remove a workspace and its data; deletion asks for confirmation first.
2. Wait for indexing to finish (`ready`). DLT, PCAP/PCAPNG, CSV and text formats are detected by magic bytes / extension when upload format is `AUTO`; a format can also be forced through the API completion form field. The upload panel shows live byte progress and uses B/KB/MB/GB units so small files are not displayed as `0.0 MB`.
3. In an analysis panel, open **Filter & extraction** to configure Guided Matching or Advanced Regex. Guided Matching criteria and extraction fields are independent; the builder compiles to the same backend regex used for preview and indexing. Click **Preview** to inspect a bounded sample, then **Apply & index** to build a persistent extracted profile.
4. Select columns and a chart type. The **Time axis** selector is shown only for time-series/area charts; it is not needed for tables or maps. For a map, choose the **Latitude** and **Longitude** extracted fields (common names such as `lat`/`LAT` and `lon`/`LON` are auto-detected), and optionally choose an altitude field. The GNSS map loads valid coordinate points in timestamp order, displays a trajectory with start/end markers, and supports pan, zoom, and point popups.
5. Add independent analysis panels to compare different filters and log sources in one session. The default **Auto** layout chooses a responsive grid based on available screen width; use **1**, **2**, or **3** to force a column count. Filter builders start collapsed so visualizations remain prominent. Drag the grip at the left of a panel title to reorder panels, or drag the bottom-right edge of a panel to adjust its height. Use **Save layout** to persist panel configuration and the selected grid mode.
6. Export a profile as CSV or JSON.


### Comparison workspace

The workspace is optimized for side-by-side trace comparison. **Auto** is the recommended default: it uses two columns on typical laptop/desktop widths and can use three on wide monitors. Choose **1**, **2**, or **3** in the Layout control to override the automatic choice. Below tablet width, the interface returns to one column for readability.

Each analysis card keeps its own source-file selection, filter configuration, extracted fields, sort order, and visualization. The **Filter & extraction** disclosure is collapsed by default; open it only when changing criteria or regex. Use the grip beside the panel number to drag a card to a new position. Drag a card's bottom-right resize handle to change its height. Save layout to persist the panel order, panel configurations, and selected grid mode.

### Useful regex examples

GNSS trajectory:

```regex
(?P<timestamp>\d+).*?\[GNSS\].*?lat:\s*(?P<lat>[-+]?\d+(?:\.\d+)?).*?lon:\s*(?P<lon>[-+]?\d+(?:\.\d+)?)
```

Height over time:

```regex
(?P<timestamp>\d+).*?\[GNSS\].*?hMSL:\s*(?P<height>[-+]?\d+(?:\.\d+)?)\s*\(m\)
```

Presence-only event:

```regex
GNSS shutdown
```

For matches without capture groups the extractor creates `event=1`. Numeric comma-separated lists are converted to numeric arrays, e.g. `cpu_of_threads:\s*(?P<cpu>[0-9.,\s]+)`.

Raw-text timestamps are **not inferred**. Capture a timestamp using regex and select that field as the time axis. Avoid greedy `.*(\d+)` captures when you intend to capture the complete leading timestamp; use a named capture such as `(?P<timestamp>\d+).*?`.

## Architecture

- **API:** FastAPI, SQLite, local filesystem storage.
- **Ingestion:** chunked upload endpoint appends validated byte ranges to a temporary file, then a background task streams records in batches into SQLite.
- **Out-of-core query path:** SQLite indexes extracted rows and performs server-side `ORDER BY` and paging. `PRAGMA temp_store=FILE` and bounded page cache permit SQLite temp sorting to spill to disk. This is not a custom external k-way merge implementation.
- **Regex:** Python `re`, named groups retain their names; numbered groups are also available as `group_1`, `group_2`, etc. When no capture group exists, a successful match becomes a binary event.
- **UI:** React/TypeScript analysis cards in a responsive 1–3-column comparison grid. Each card has an independent source, matcher, selected fields, sort configuration, and Recharts/Leaflet visualization. Guided Matching and Advanced Regex live in a compact expandable filter drawer; grid mode is saved with the session layout. Cards can be reordered by their grip handle and vertically resized from the bottom-right edge. The map endpoint filters invalid coordinates and samples large trajectories in SQLite cursor batches.
- **Retention:** hourly cleanup removes sessions inactive for more than `RETENTION_DAYS` (default 7) and their associated files.

## API endpoints

| Endpoint | Purpose |
|---|---|
| `POST /api/sessions` | Create session |
| `GET /api/sessions` and `/api/sessions/{id}` | List and restore session |
| `PATCH /api/sessions/{id}` | Rename, describe, persist layout |
| `DELETE /api/sessions/{id}` | Permanently delete a session and its uploaded files (requires confirmation in the UI) |
| `POST /api/sessions/{id}/uploads/start` | Begin chunked upload |
| `PUT /api/uploads/{id}/chunk?offset=N` | Append upload bytes |
| `POST /api/uploads/{id}/complete` | Finalize and schedule indexing |
| `POST /api/matcher/compile` | Return the exact advanced regex generated from Guided Matching criteria, fields, and DLT timestamp selection |
| `POST /api/sessions/{id}/profiles/preview` | Preview advanced regex or structured guided criteria/field rules |
| `POST /api/sessions/{id}/profiles` | Create extracted profile |
| `GET /api/profiles/{id}` | Poll profile status/fields |
| `GET /api/profiles/{id}/records` | Page and sort extracted rows |
| `GET /api/profiles/{id}/geo?lat_field=lat&lon_field=lon` | Stream/sample valid GNSS coordinates for the map |
| `GET /api/profiles/{id}/export?format=csv\|json` | Stream export |
| `POST /api/sessions/{id}/patterns` | Save reusable advanced regex or structured guided pattern |
| `POST /api/sessions/{id}/bookmarks` | Add annotation |
| `POST /api/sessions/{id}/shares?permission=view` | Create view token API primitive |

## Tests

```bash
cd backend
PYTHONPATH=. python -m unittest discover -s tests -v
```

## Configuration

| Variable | Default | Meaning |
|---|---:|---|
| `DATA_DIR` | `./data` | Uploaded file and database directory |
| `DB_PATH` | `${DATA_DIR}/platform.sqlite3` | SQLite database path |
| `RETENTION_DAYS` | `7` | Inactivity retention |
| `BATCH_SIZE` | `2000` | Ingestion and extraction batch size |
| `MAX_LINE_BYTES` | `1048576` | Bound for long text records |
| `MAX_FILE_BYTES` | `107374182400` | Upload maximum (100 GiB) |
| `CORS_ORIGINS` | local origins | Allowed browser origins |

## Known limitations

- **DLT:** Parses DLT v1 storage and standard headers, extended-header application/context IDs, timestamps, and common verbose scalar/string arguments (including FLOAT/UINT/SINT/BOOL). It exposes decoded arguments as searchable text and structured metadata. Complex arrays/structs, non-verbose schemas, DLT v2, and vendor-specific conventions are not fully implemented.
- **PCAP/SOME/IP:** Scapy reads PCAP and PCAPNG packets. Complete SOME/IP messages in individual packet payloads are decoded, with a basic SOME/IP-SD entry parser. TCP stream reassembly, all SD option types, IP-fragment reconstruction guarantees, and ECU-specific payload schemas are not implemented.
- **Maps:** GNSS maps use OpenStreetMap raster tiles and therefore need browser access to `tile.openstreetmap.org`. The backend returns at most 10,000 evenly sampled points for display while counting valid coordinates across the full extracted profile. For offline deployments, configure an approved internal tile server or add a local tile package; do not bulk-download public OSM tiles.
- **Panels:** Panels are independently configurable and reorderable, but not freely floating/resizable. A shared cursor, full cross-session comparison overlay, and chart brush synchronization are not implemented.
- **Sharing:** High-entropy view-token API primitives exist, but there is no complete shared-viewer UI, user identity model, collaborative editing, or permission management interface.
- **Security:** No built-in user authentication or tenant isolation. Put behind SSO/authenticated reverse proxy before network exposure. Python regular expressions can be vulnerable to catastrophic backtracking. Apply quotas, rate limits, antivirus/content checks, encryption at rest, and access controls before production use.
- **Jobs:** FastAPI background tasks are process-local and do not survive process restarts. Production should use a durable queue and worker service.
- **Sorting:** SQLite's disk-backed sort is used; the implementation does not provide its own explicit chunk-sort/k-way merge engine.

## Security deployment checklist

Do not expose this MVP directly to the public internet. The current API has no user identity or per-session ownership enforcement, so anyone who can reach the API can invoke session deletion; add authentication and per-session authorization before team or public deployment. Also add HTTPS, upload quotas, storage encryption, backups, monitoring, and a durable job queue. Restrict filesystem permissions on `data/`. Validate against representative traces from your ECU/network stack before operational use.

## License

No license is assigned. Add the license required by your organization before redistribution.

## Troubleshooting: React TypeScript declarations

The frontend uses React 18.3.1. Its TypeScript declarations are included in
`frontend/package.json` as development dependencies (`@types/react` and
`@types/react-dom`). If you have an older copy of this project, update those
entries, then rebuild the frontend image:

```bash
docker compose build --no-cache web
docker compose up -d
```


## DLT GNSS sample handling

DLT v1 files beginning with the storage magic `DLT\x01` are detected automatically even when the upload request initially records the format as `AUTO`. Verbose DLT records are decoded into human-readable record text; for example, an application/context pair such as `GNSS/POS` with `LAT=`, `LON=`, `ALT_M=`, `SPD_MPS=`, and `SATS=` fields can be filtered using the normal regex workflow. The DLT storage timestamp is exposed as an ISO-8601 UTC `timestamp` field. The ECU message timestamp (when present) is retained separately as ticks and seconds since ECU start.

For GNSS logs with labels such as `LAT=` and `LON=`, the default panel regex is case-insensitive and supports both `=` and `:` separators.

## Per-window source log selection

A session can contain multiple uploaded log files, and each analysis window now has its own **Source log file** selector. Choose one indexed (`ready`) file before previewing a regex or applying extraction. The selected file ID is saved with that window's layout, so reopening a session restores each window's source independently. Changing a window's source clears its previous extracted profile and result rows to prevent stale data from appearing under a different log selection.

The frontend sends the selected file as `file_ids: [file_id]` to both the regex preview and profile-creation endpoints. The API verifies that every selected file belongs to the requested session and has completed indexing. Requests for a file from another session return `404`; requests for a file that is still uploading/indexing return `409`. The API still accepts an empty `file_ids` list for backwards compatibility with older clients; the current UI always chooses a single source file per window.


## Responsive comparison workspace

Analysis windows use a responsive grid rather than a forced full-width vertical stack. On wide screens, **Auto** displays multiple cards side by side; the Layout control can force one, two, or three columns. At tablet and phone widths, cards return to a single column. The Guided Matching / Advanced Regex builder is collapsed into a **Filter & extraction** disclosure by default so result tables and charts stay prominent. Each card can be vertically resized from its bottom-right edge, and the grip beside its title can be dragged to reorder it. The selected grid mode and panel order are saved with the session layout.

## Guided matching (no regex required)

Each analysis window provides two matching modes:

- **Guided matching** has a multi-row line-criteria builder. Every row has its own operator (`Contains`, `Whole word`, `Does not contain`, `Starts with`, `Ends with`, or `Exact line`) and ordinary text input. Use **Match ALL (AND)** to require every criterion on the same log line, or **Match ANY (OR)** when any one criterion is sufficient. For example, two rows `Contains GNSS` and `Contains FIX` with Match ALL only match lines containing both terms. Select Whole word when `FIX` should not match a substring such as `NOFIX`.
- **Extract fields** is configured independently from line criteria. Add any number of field rows and set the **Log label** (for example `LAT`), **Output column** (for example `latitude`), and **Value type** (`Number`, `Number list`, or `Text`). Thus users can filter for `GNSS` and `FIX`, then extract `LAT` into `latitude` and `LON` into `longitude` without writing capture groups.
- The **GNSS AND FIX example** adds two AND criteria. The **GNSS position preset** adds LAT/LON/ALT_M extraction rows. The **CPU list preset** adds a number-list extraction row for `cpu_of_threads`.
- When no extraction fields are added, each matching line becomes a presence-only `event=1` record. When extraction fields are added, all configured field labels must be present on a matching record.
- **DLT storage timestamp** appears as a built-in checkbox whenever a DLT file is selected. It extracts the ISO-8601 UTC storage-header timestamp into the `timestamp` output column automatically; it is enabled by default for newly selected DLT files. The field is available to select as a time axis and for sorting. This is the recording/storage timestamp, not the optional ECU-relative message-time counter. For plain text logs, timestamps still need to be extracted from the line using guided field rules or Advanced regex.
- **Advanced regex** remains available for custom parsing. Existing saved patterns and workspace layouts from earlier Guided Matching versions are migrated when reopened; advanced regex patterns continue to work unchanged.

The UI sends structured criteria, field definitions, and the optional DLT timestamp setting to the backend. The backend validates and compiles them into a Python regular expression, then uses that same expression for preview and out-of-core extraction. A live **Generated advanced regex** section displays the exact expression and flags returned by the backend compiler; **Open in Advanced regex** transfers it into the editable regex tab. This keeps the displayed pattern identical to the pattern actually used by preview and indexing. Users do not need to know or enter `(?P<name>...)` capture syntax. Saved guided patterns store the structured configuration, not just the generated expression. Preview and table results include the original log message alongside extracted fields.

Example guided matcher configuration for the same line to contain both `GNSS` and `FIX`, while mapping `LAT` / `LON` to friendlier result columns:

```json
{
  "mode": "guided",
  "criteria_mode": "all",
  "case_sensitive": false,
  "include_dlt_timestamp": true,
  "criteria": [
    {"text": "GNSS", "operator": "contains"},
    {"text": "FIX", "operator": "whole_word"}
  ],
  "field_rules": [
    {"source_label": "LAT", "field_name": "latitude", "value_type": "number"},
    {"source_label": "LON", "field_name": "longitude", "value_type": "number"}
  ]
}
```

The builder accepts up to 64 criteria and 64 extraction fields per matcher; each criterion or label is limited to 500 characters. Supported operators are `contains`, `whole_word`, `not_contains`, `starts_with`, `ends_with`, and `exact_line`.
