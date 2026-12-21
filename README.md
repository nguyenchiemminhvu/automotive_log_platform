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
- Saves workspace layouts and reusable patterns. Generates a downloadable HTML report from the active analysis windows, which can also be sent by email or to Microsoft Teams.
- Asks an LLM of your choice to analyze the active windows (**AI Insight**) and exports the findings as an HTML report.
- Shows a live count of the people who have the app open, next to the theme toggle. Each browser counts once, however many tabs it has open. A closed tab is removed within seconds; a crashed or disconnected one after about 75 seconds.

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

The backend is in `backend/`. Parsers turn each supported source into index records, and background jobs report progress and can be cancelled. Session metadata, indexed records, extracted profile rows, layouts, bookmarks, jobs, shares, and audit entries are stored in SQLite. Uploaded originals and temporary analysis files are stored below `DATA_DIR`. Sorting and analysis use disk-backed SQLite or external merge sort paths where appropriate, so large datasets do not need to be held entirely in browser memory. AI Insight is a self-contained module in `backend/ai/` and `frontend/src/ai/`, and report delivery is one in `backend/delivery/` and `frontend/src/share/`.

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
6. Add windows and choose a single, split, grid, or floating layout. Use **Compare** for profiles in the current or another session, and **Report > Download** to save an HTML snapshot of configured windows (see [Sending reports](#sending-reports) to email it or post it to Teams). If the session has a saved AI Insight result, the report ends with your issue description, the model's answer and any follow-up questions and answers, without its reasoning.

The left rail also opens built-in templates and saved patterns, bookmarks and notes, the audit trail, and session settings. Session settings include sharing links and workspace configuration import/export. A configuration export contains the layout and patterns; uploaded files and extracted results remain in their sessions.

The 2D route view loads map tiles from OpenStreetMap, so the browser needs access to its tile service to show the street map. The 3D route view uses the extracted coordinates directly.

## Sending reports

The **Report** menu can download the report or send it: **Send via… > Email** or **Teams**. The browser builds the same HTML report as **Download** and uploads it; the server answers `202 Accepted`, sends it in the background and records the result in the session audit trail. View-only share links can download but not send.

Nothing is enabled until an administrator configures it. Environment variables go in the API's environment (with Docker Compose, a `.env` file next to `docker-compose.yml`).

### Microsoft 365 (Graph)

Each user signs in with their own corporate account in a pop-up, so mail and Teams messages come from that person. The server keeps no client secret and does not store tokens.

1. In Microsoft Entra ID, register a single-tenant app. Add a **Single-page application** platform with the redirect URI `https://<your-host>/redirect.html` (for development, `http://localhost:5173/redirect.html`). Browsers only allow sign-in over HTTPS or on `localhost`.
2. Add these Microsoft Graph **delegated** permissions, and grant admin consent if your tenant requires it:
   - Email: `Mail.Send`, `Mail.ReadWrite` (needed for reports of 3 MB or more)
   - Teams channels: `ChannelMessage.Send`, `Files.ReadWrite.All`
   - Teams chats: `ChatMessage.Send`, `Chat.ReadBasic`, `Files.ReadWrite`, `User.Read`
3. Set `GRAPH_TENANT_ID` and `GRAPH_CLIENT_ID`.

A report posted to a channel is uploaded to that channel's files. A report posted to a chat is uploaded to the sender's OneDrive (`Microsoft Teams Chat Files`) and shared with the chat members.

### SMTP

Set `SMTP_HOST` and `SMTP_FROM` (plus `SMTP_USER` and `SMTP_PASSWORD` if the server needs them). Users can choose it in the email dialog, and it is the only email option when Graph is not configured. Because this mail is sent by the platform on anyone's behalf, recipients are limited to the domain of `SMTP_FROM` unless `EMAIL_ALLOWED_DOMAINS` says otherwise.

### Teams destinations

List the channels, chats and webhooks people may post to in `data/teams_destinations.json`. Changes apply without a restart.

```json
[
  {"name": "Issue triage", "type": "channel", "team_id": "<group id>", "channel_id": "19:...@thread.tacv2"},
  {"name": "Release chat", "type": "chat", "chat_id": "19:...@thread.v2"},
  {"name": "CI alerts", "type": "webhook", "webhook_url": "https://..."}
]
```

The IDs are in the channel's or chat's **Copy link** address (the team ID is the `groupId` parameter). `channel` and `chat` entries need Graph. A `webhook` entry is the lighter option: create a webhook with the Teams **Workflows** app ("When a Teams webhook request is received") and set `PUBLIC_BASE_URL` to the address Teams users use to reach this platform. It cannot attach a file, so it posts a card with a download link that expires after `REPORT_LINK_DAYS`. Anyone who has the link can download that report, and the webhook URL is a secret, so protect the file.

There is no per-user rate limit on sending. As with the rest of the API, put a network-facing deployment behind authentication.

## AI Insight

**AI Insight**, next to **Report** in the top bar, sends the current analysis windows to an OpenAI-compatible chat completions server (vLLM, LM Studio, Ollama and similar).

1. On first use, enter the endpoint (`host:port` or a full URL), model ID and, if required, an API key. **Test & list models** checks the connection. Clear **Model accepts images** for text-only models.
2. Choose the windows and what to attach: screenshots, a data summary computed on the server from every matching row, and pinned notes. Describe the issue in Markdown.
3. Attach local supporting files when the model needs reference material: Markdown, Word (`.docx`), PDF, plain text or HTML. Text and embedded images from Word and PDF files (for example screenshots and scanned pages) are extracted on the server and appended to the request as clearly labelled reference documents. Up to 8 files of 20 MB each can be attached; long documents are truncated to their first 30,000 characters and up to 4 images per file are extracted. Attached images are sent only when the model accepts images and the images option is enabled, with at most 12 attached images per request. The UI previews extracted text and images before sending. Legacy `.doc` and password-protected PDFs are not supported.
4. Links in the description can be fetched as extra context, with a bearer token, user and password, custom header or session cookie per site. Form-based web logins are not automated; copy the session cookie from your browser instead.
5. Select **Analyze**. The answer has a comment per window and an overall summary. Copy the response or reasoning, or download the **AI Insight Report**.
6. Ask follow-up questions under the answer. Each request replays the saved description, window data, screenshots, linked pages and earlier turns, but not the text or images of attached files. The whole conversation is included in the reports, and running **Analyze** again starts a new one.

Endpoints are shared by everyone using the server. API keys stay in each user's browser (or only in the open tab), are sent with each request and are not stored on the server. A saved key is not used if someone changes the endpoint's address. Link credentials are never saved.

Each session keeps one result and its follow-up conversation, including its screenshots, which anyone who can open the session can read. A newer request replaces it once it succeeds; a failed or stopped request leaves it unchanged. View-only share links can read the result but cannot run an analysis or ask follow-ups.

Log content, text and images extracted from attached files, and text from linked pages leave the platform for the endpoint you choose. Use an endpoint that is approved for that data. Extracted attachment text and images are not stored in the platform database or reports; only attachment names and metadata are saved with the result. Text from linked pages and the data summaries are stored with the result so follow-ups can use them. Linked page text is not returned to browsers with the saved result, although the model's answers may quote it.

### Rendering JavaScript pages

Linked pages are fetched with plain HTTP(S) requests by default. To enable **Render JavaScript pages**, install [crawl4ai](https://github.com/unclecode/crawl4ai) and its browser:

```sh
python -m pip install -r requirements-ai.txt
python -m playwright install chromium
```

Docker Compose images include both by default, which makes the build slower and the `api` image larger. To leave them out, build with `INSTALL_CRAWL4AI=0`, for example `INSTALL_CRAWL4AI=0 docker compose up --build -d` (PowerShell: `$env:INSTALL_CRAWL4AI=0; docker compose up --build -d`).

### Network access

The API server makes these outbound requests, so `localhost` in an endpoint or link means the server, not your computer. Intranet addresses are allowed. Loopback, link-local and cloud metadata addresses are blocked; set `AI_ALLOW_LOOPBACK=1` if the model runs on the same machine as the API during local development. Set `AI_ALLOWED_HOSTS` to restrict requests to named hosts. Host names are checked before connecting, which does not defeat DNS rebinding, so keep network-level egress rules where that matters.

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
| `AI_ALLOWED_HOSTS` | empty (any non-blocked host) | Comma-separated hosts, such as `10.0.0.5,*.corp.example`, that AI Insight may contact for models and linked pages. |
| `AI_ALLOW_LOOPBACK` | off | Set to `1` to let AI Insight contact services on the API server itself. |
| `GRAPH_TENANT_ID`, `GRAPH_CLIENT_ID` | empty | Entra ID app used to send reports through Microsoft Graph. |
| `SMTP_HOST`, `SMTP_FROM` | empty | Mail server and sender address; both are needed to send reports by SMTP. |
| `SMTP_PORT`, `SMTP_SECURITY` | `587`, `starttls` | `SMTP_SECURITY` is `starttls`, `ssl` or `none`. |
| `SMTP_USER`, `SMTP_PASSWORD` | empty | SMTP login, if the server requires one. |
| `EMAIL_ALLOWED_DOMAINS` | see above | Comma-separated recipient domains. When empty, SMTP allows only the sender's domain and Graph allows any. `*` allows any for both. |
| `TEAMS_DESTINATIONS_FILE` | `${DATA_DIR}/teams_destinations.json` | Channels, chats and webhooks offered in the Teams dialog. |
| `PUBLIC_BASE_URL` | empty | Address used in webhook download links; required for webhook destinations. |
| `REPORT_LINK_DAYS` | `7` | How long a webhook download link works. |

The live visitor count is held in the API process's memory, so it assumes a single Uvicorn worker (the default here) and starts over when the API restarts.

The current API has no account or login layer. Session sharing uses revocable token links, so place a network-facing deployment behind an authentication or access-control layer that fits your environment. Keep share URLs private.

## License

Tracebay is released under the MIT License. See [LICENSE](LICENSE).
