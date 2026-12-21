# Tracebay

Tracebay is a browser-based workspace for exploring automotive logs and other structured telemetry. Upload a file, describe the records you want with guided filters or regular expressions, extract fields, and inspect the results in tables, charts, or statistical reports.

The project is deliberately format-oriented rather than tied to one domain: the same filtering, field extraction, comparison, and visualization workflow can be used with many kinds of text and structured data.

## What it does

- Uploads and indexes text logs, CSV/TSV, DLT, PCAP/PCAPNG, UBX, and NMEA files.
- Detects common time fields and extracts numeric, text, timestamp, hexadecimal, and binary payload values.
- Filters with guided text criteria, typed field conditions, auto-detected field candidates, or Python-style regular expressions.
- Decodes GNSS positioning epochs and selected UBX/NMEA message observations into selectable columns.
- Decodes SOME/IP traffic in PCAP files. Payload layouts can be imported from AUTOSAR ARXML, Wireshark SOME/IP definition folders, or CSV offset tables.
- Displays extracted data in a virtualized, sortable table and exports profile rows as CSV or JSON.
- Plots line, area, step, bar, scatter, histogram, density, box, heatmap, pie, and event timeline views. GNSS data can also be shown on a 2D map or 3D route.
- Provides statistics, timing/jitter checks, and fixed-memory data sketches.
- Compares profiles across sessions, synchronizes time cursors between windows, and saves bookmarks and chart notes.
- Saves workspace layouts and reusable patterns. Generates a downloadable HTML report from the active analysis windows.

## Architecture

```mermaid
flowchart LR
    Browser[React + TypeScript workspace<br/>Vite, ECharts, Leaflet] -->|JSON API and chunked uploads| API[FastAPI service]
    API --> Jobs[Background indexing and extraction jobs]
    API --> SQLite[(SQLite database)]
    Jobs --> Sources[(Uploaded source files)]
    Jobs --> SQLite
    Browser -->|Production static assets| Nginx[Nginx]
    Nginx -->|/api and /docs| API
    Nginx --> Browser
```

The frontend is a single-page application in `frontend/`. Its main workspace manages sessions and analysis windows; components handle matching, GNSS controls, tables, charts, comparisons, and SOME/IP layout selection. Vite proxies `/api` to the local backend during development. In the Compose deployment, Nginx serves the built frontend and proxies API requests to FastAPI.

The backend is in `backend/`. Parsers turn each supported source into index records, and background jobs report progress and can be cancelled. Session metadata, indexed records, extracted profile rows, layouts, bookmarks, jobs, shares, and audit entries are stored in SQLite. Uploaded originals and temporary analysis files are stored below `DATA_DIR`. Sorting and analysis use disk-backed SQLite or external merge sort paths where appropriate, so large datasets do not need to be held entirely in browser memory.

## Supported inputs

| Format | Typical extensions | Notes |
| --- | --- | --- |
| Text | `.log`, `.txt`, `.out` | One record per line; filter and capture fields with guided rules or regex. |
| CSV / TSV | `.csv`, `.tsv` | Delimited rows become records; recognized time columns are normalized to seconds. |
| DLT | `.dlt` | Decodes DLT records and available typed arguments. |
| PCAP / PCAPNG | `.pcap`, `.pcapng`, `.cap` | Extracts packet metadata and decodes supported SOME/IP messages from captured traffic. |
| UBX | `.ubx` | Decodes positioning epochs and supported receiver messages, including NAV, RXM, MON, MGA, CFG, and ESF families. |
| NMEA | `.nmea` | Combines supported receiver sentences into positioning epochs and message samples. The `.nmea` extension is required. |

The upload format can be selected or overridden in the Files drawer. For GNSS files, a window can analyze positioning epochs or choose an indexed message type and its sample fields.

## Use the workspace

![Tracebay workspace showing an NMEA route on a map, a 3D route, and signal charts](demo/sample_nmea_analysis.png)

1. Create a session or open one from the session picker. Sessions keep uploaded files, extracted profiles, layout, notes, and bookmarks together.
2. Open **Files** in the left rail and upload one or more files. Indexing runs as a background job; the file becomes available to analysis windows when it is ready.
3. Add an analysis window and choose its source file. Use the guided matcher to add text criteria and fields, or switch to Regex for direct pattern editing. For PCAP/SOME/IP data, import a payload layout when decoded payload fields are needed.
4. Select **Extract**. The resulting profile is saved in the session and can be revisited from the same window.
5. Switch between **Table**, **Chart**, **Stats**, **Jitter**, and **Sketch**. Select chart axes and fields in Chart view; for GNSS coordinates, choose a 2D map or 3D route.
6. Add windows and choose a single, split, grid, or floating layout. Use **Compare** for profiles in the current or another session, and **Report** to download an HTML snapshot of configured windows.

The left rail also opens built-in templates and saved patterns, bookmarks and notes, the audit trail, and session settings. Session settings include sharing links and workspace configuration import/export. A configuration export contains the layout and patterns; uploaded files and extracted results remain in their sessions.

The 2D route view loads map tiles from OpenStreetMap, so the browser needs access to its tile service to show the street map. The 3D route view uses the extracted coordinates directly.

## Run locally

You need Python 3.12 or newer and Node.js 22 or newer.

Create and activate a virtual environment, then install the backend requirements:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

On macOS or Linux, activate it with `source .venv/bin/activate` instead. Start the backend from the repository root:

```sh
python -m uvicorn backend.main:app --reload --host 127.0.0.1 --port 8000
```

In a second terminal, start the frontend:

```sh
cd frontend
npm install
npm run dev
```

Open the Vite URL printed in the terminal (normally `http://localhost:5173`). The Vite proxy forwards `/api` calls to `http://127.0.0.1:8000`. The backend API documentation is available at `http://127.0.0.1:8000/docs`.

To create production frontend assets without Docker, run `npm run build` in `frontend/`. FastAPI serves `frontend/dist` when it exists. For a separate frontend host, set `VITE_API_BASE` at frontend build time to the API base URL and configure the backend `CORS_ORIGINS` accordingly.

## Deploy with Docker Compose

From the repository root:

```sh
docker compose up --build -d
```

Open `http://localhost:8888`. The `web` container serves the static app with Nginx and proxies `/api/` to the `api` container. The bind mount `./data:/data` persists the SQLite database and uploaded originals across container restarts.

Useful operations:

```sh
docker compose logs -f api web
docker compose down
```

Back up the `data/` directory to preserve sessions and source files. Sessions inactive for the configured retention period are removed automatically; the default is 14 days and the minimum supported value is also 14 days.

### Backend settings

| Variable | Default | Purpose |
| --- | --- | --- |
| `DATA_DIR` | `./data` (container: `/data`) | Root directory for the database, uploads, and temporary files. |
| `DB_PATH` | `${DATA_DIR}/platform.sqlite3` | SQLite database location. |
| `RETENTION_DAYS` | `14` | Remove sessions after this many inactive days; values are clamped to at least 14. |
| `CORS_ORIGINS` | Local development origins | Comma-separated browser origins allowed by the API. Compose sets this to the local port 8888 origins. |
| `UPLOAD_CHUNK_SIZE` | `4194304` (4 MiB) | Chunk size used by the browser uploader. |
| `MAX_FILE_BYTES` | `107374182400` (100 GiB) | Maximum declared size accepted by the chunked upload start endpoint. |
| `MAX_LINE_BYTES` | `1048576` (1 MiB) | Maximum input line or logical CSV row size. |
| `BATCH_SIZE` | `2000` | Database batch size for indexing and extraction. |
| `SORT_CHUNK_SIZE` | `25000` | Rows per in-memory run for external merge sorting. |

The current API has no account or login layer. Session sharing uses revocable token links, so place a network-facing deployment behind an authentication or access-control layer that fits your environment. Keep share URLs private.

## License

Tracebay is released under the MIT License. See [LICENSE](LICENSE).
