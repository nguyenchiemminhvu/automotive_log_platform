import html2canvas from 'html2canvas';
import { windowPins } from './chartPins';
import { downloadBlob } from './download';
import { format, seconds } from './plotOptions';
import { describeConditions, type BookmarkRecord, type SessionDetail, type WindowState } from './types';

export const styles = `
*{box-sizing:border-box}
body{margin:0 auto;padding:32px 20px;max-width:1240px;background:#f2f5fa;color:#17283d;font:14px/1.5 system-ui,sans-serif;overflow-wrap:anywhere}
h1,h2,p{margin:0 0 8px}h1{font-size:28px}h2{font-size:20px}
header{margin-bottom:22px}header p,section p{color:#52647b;white-space:pre-wrap}
small{display:block;color:#087568;font-weight:700;letter-spacing:.08em;text-transform:uppercase;margin-bottom:6px}
section,nav{background:white;border:1px solid #dae2ee;border-radius:12px;padding:20px;margin-bottom:18px}
nav{overflow:auto}table{width:100%;border-collapse:collapse;text-align:left}
th,td{padding:9px 12px;border-bottom:1px solid #e2e9f2}th{background:#edf3f9;color:#395169}
td:last-child,th:last-child{text-align:right;white-space:nowrap;font-variant-numeric:tabular-nums}
a{color:#086c7c}img{display:block;width:100%;height:auto;border-radius:6px;margin-top:14px;border:1px solid #dae2ee}
.pin-notes{margin-top:16px}.pin-notes h3{margin:0 0 8px;font-size:14px;color:#395169}
.pin-notes td:last-child,.pin-notes th:last-child{text-align:left;white-space:pre-wrap;font-variant-numeric:normal}
.pin-num{display:inline-block;min-width:20px;height:20px;line-height:20px;text-align:center;border-radius:50%;background:#087568;color:#fff;font-size:11px;font-weight:700}
@media print{body{padding:0;background:white}section{break-before:page}h2,h3,p{break-after:avoid}img{max-height:85vh;object-fit:contain}.pin-notes tr{break-inside:avoid}}
`;

export function escape(text: string) {
  return text.replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;').replaceAll('"', '&quot;');
}

// Hidden windows mount only for the export. Wait for actual results, not a loading frame.
async function windowContent(win: WindowState) {
  const deadline = performance.now() + 60_000;
  while (performance.now() < deadline) {
    // Use the frame callback as the executor; the app targets ES2022 browsers.
    await new Promise<number>(requestAnimationFrame.bind(window));
    const body = document.querySelector<HTMLElement>(`[data-report-window="${CSS.escape(win.id)}"]`);
    if (!body) continue;
    const error = body.querySelector('[role="alert"]');
    if (error) throw new Error(`${win.title}: ${error.textContent}`);
    if (body.ariaBusy === 'true' || body.querySelector('[aria-busy="true"]')) continue;
    const content = body.querySelector<HTMLElement>('.analytics-scroll, .vtable-scroll, .plot-stage, .plot-empty');
    if (!content) continue;
    if (!content.clientWidth || !content.clientHeight) throw new Error(`Expand "${win.title}" before generating a report.`);
    if (content.querySelector('.geo-map')) {
      const tiles = content.querySelectorAll<HTMLImageElement>('.leaflet-tile');
      if (!tiles.length || Array.from(tiles).some((tile) => !tile.complete) || content.querySelector('.leaflet-zoom-anim')) continue;
    }
    await new Promise<number>(requestAnimationFrame.bind(window));
    return { body, content };
  }
  throw new Error(`Timed out waiting for "${win.title}". Check the window and try again.`);
}

async function capture(content: HTMLElement) {
  const analytics = content.classList.contains('analytics-scroll');
  const height = analytics ? content.scrollHeight : content.clientHeight;
  const canvas = await html2canvas(content, {
    logging: false,
    useCORS: true,
    backgroundColor: getComputedStyle(content).getPropertyValue('--panel').trim(),
    scale: Math.min(2, 16000 / height, 16000 / content.clientWidth),
    height,
    onclone: (_, clone) => {
      if (analytics) {
        clone.style.cssText += `;flex:none;height:${height}px;overflow:visible`;
        clone.scrollTop = 0;
      }
      for (const editor of clone.querySelectorAll('.pin-editor')) editor.remove();
      // html2canvas applies SVG transforms again when rasterizing Leaflet's overlay.
      // Convert the translation to an offset within the same pane in the clone only.
      for (const svg of clone.querySelectorAll<SVGSVGElement>('.leaflet-overlay-pane > svg')) {
        const rect = svg.getBoundingClientRect();
        const pane = svg.parentElement!.getBoundingClientRect();
        svg.style.transform = 'none';
        svg.style.left = `${rect.left - pane.left}px`;
        svg.style.top = `${rect.top - pane.top}px`;
      }
      for (const tile of clone.querySelectorAll<HTMLElement>('.leaflet-tile-loaded')) tile.style.opacity = '1';
    },
  });
  const image = canvas.toDataURL('image/png');
  canvas.width = 0;
  if (image === 'data:,') throw new Error('The window is too large to capture. Reduce its size and try again.');
  return image;
}

export interface PinNote { label: string; series: string; x: string; value: string; line: string; note: string; index: number }

export interface WindowCapture {
  name: string;
  source: string;
  view: string;
  count: string;
  /** Source and record count, as shown under the window title. */
  subtitle: string;
  details: string;
  notes: PinNote[];
  multiPlot: boolean;
  image: string;
}

export async function captureWindows(session: SessionDetail, windows: WindowState[], progress: (message: string) => void) {
  const captures: WindowCapture[] = [];
  await document.fonts.ready;
  for (const [index, win] of windows.entries()) {
    const number = index + 1;
    const profile = session.profiles.find((p) => p.id === win.profileId)!;
    const source = session.files.find((file) => file.id === profile.file_id)?.name || 'All session files';
    const name = win.title || profile.name;
    progress(`Capturing ${number} of ${windows.length}: ${name}`);
    const { body, content } = await windowContent(win);
    const view = body.querySelector<HTMLSelectElement>('.chart-toolbar > select')?.selectedOptions[0]?.text
      || win.view[0].toUpperCase() + win.view.slice(1);
    const count = `${profile.match_count.toLocaleString()} / ${profile.scanned_count.toLocaleString()}`;

    const config = profile.config;
    const filter = config.mode === 'regex' ? `Regex: /${profile.regex}/${profile.flags}`
      : config.criteria?.map((c) => `${c.operator} “${c.text}”`).join(config.criteria_mode === 'any' ? ' OR ' : ' AND ');
    const someip = config.someip
      ? `SOME/IP ${[
          config.someip.service_id != null ? `0x${config.someip.service_id.toString(16).toUpperCase().padStart(4, '0')}` : '',
          config.someip.method_id != null ? `0x${config.someip.method_id.toString(16).toUpperCase().padStart(4, '0')}` : '',
          config.someip.interface_version != null ? `v${config.someip.interface_version}` : '',
        ].filter(Boolean).join(' ')}`
      : '';
    const details = [config.epoch_fields ? `${config.gnss_message || 'Positioning'} columns: ${config.epoch_fields.join(', ')}` : [someip, filter].filter(Boolean).join(' · '),
      describeConditions(config)];
    if (win.view === 'table' || win.view === 'chart') {
      if (!config.epoch_fields && win.search) details.push(`Row filter: ${win.search}`);
      details.push(body.querySelector('.table-bar .pill, .chart-toolbar > .pill')?.textContent || '');
    }
    if (win.view === 'table') {
      if (win.sortField) details.push(`Sorted by ${win.sortField} (${win.sortDir})`);
      details.push('Visible rows only');
    } else if (win.view === 'chart') {
      if (win.chartType === 'map' || win.chartType === 'route3d') {
        details.push(`Latitude: ${win.yFields[0]}`, `Longitude: ${win.yFields[1]}`, win.yFields[2] && `Altitude: ${win.yFields[2]}`);
        if (win.chartType === 'route3d') details.push('Longitude and latitude in degrees, recorded altitude in meters, grid at 0 m');
      } else if (win.chartType === 'satellite') {
        details.push('GNSS satellite sky view', 'Azimuth 0° = north (clockwise); elevation 90° at centre');
        if (!config.epoch_fields && win.satelliteColumns) {
          details.push(...Object.entries(win.satelliteColumns)
            .filter(([, column]) => column)
            .map(([key, column]) => `${key}: ${column}`));
        }
      } else if (win.chartType === 'timeline') {
        const dur = win.timelineDuration && profile.numeric_fields.includes(win.timelineDuration) ? win.timelineDuration : '';
        details.push(`X: ${win.xField || 'time'}`, 'Y: matched filter', `Duration: ${dur || 'Instant'}`);
      } else {
        const split = config.subpackets && win.chartType === 'line' && win.splitSubpackets !== false;
        const packet = split && win.xField === 'line' && !profile.numeric_fields.includes('time');
        details.push(`X: ${packet ? 'packet' : win.xField || 'time'}`, `Y: ${win.yFields.join(', ')}`);
        if (split) details.push('Separate lines per observation');
      }
    } else {
      for (const label of body.querySelectorAll('.chart-toolbar label:not(.pin-toggle)')) {
        const values = Array.from(label.querySelectorAll<HTMLInputElement | HTMLSelectElement>('select,input'), (input) => input.value);
        if (values.some(Boolean)) details.push(`${label.querySelector('span')?.textContent}: ${values.join(' – ')}`);
      }
    }
    const plotKeys = Array.from(body.querySelectorAll<HTMLElement>('[data-plot-key]'), (el) => el.dataset.plotKey!).filter(Boolean);
    const groups: Array<{ label: string; pins: BookmarkRecord[] }> = [];
    for (const key of plotKeys) {
      const pins = windowPins(session.bookmarks, win.id, profile.id, key);
      if (pins.length) {
        const label = key.startsWith('analytics:') ? key.split(':').slice(2).join(':') : '';
        groups.push({ label, pins });
      }
    }
    const multiPlot = groups.length > 1 || groups.some((g) => g.label);
    const notes = groups.flatMap(({ label, pins }) =>
      pins.map((b, i): PinNote => {
        const pin = b.pin!;
        const xText = pin.plot === 'map'
          ? `${pin.x.toFixed(6)}°, ${pin.y.toFixed(6)}°`
          : b.time_val != null
            ? seconds(b.time_val)
            : format(pin.x);
        const yText = pin.plot === 'map'
          ? (b.time_val != null ? seconds(b.time_val) : '—')
          : pin.plot.startsWith('pie:')
            ? `${format(pin.y)}%`
            : format(pin.y);
        const lineText = b.line_no != null ? String(b.line_no) : '—';
        return { label, series: pin.series || '—', x: xText, value: yText, line: lineText, note: b.note, index: i + 1 };
      }),
    );
    captures.push({
      name,
      source,
      view,
      count,
      subtitle: `${source} · ${config.epoch_fields ? `${profile.match_count.toLocaleString()} ${config.gnss_message ? 'samples' : 'epochs'}` : `${count} matched / scanned`}`,
      details: details.filter(Boolean).join(' · '),
      notes,
      multiPlot,
      image: await capture(content),
    });
  }
  return captures;
}

export function notesTable({ notes, multiPlot }: Pick<WindowCapture, 'notes' | 'multiPlot'>) {
  if (!notes.length) return '';
  const rows = notes.map((n) => `<tr><td><span class="pin-num">${n.index}</span></td>${multiPlot ? `<td>${escape(n.label)}</td>` : ''}` +
    `<td>${escape(n.series)}</td><td>${escape(n.x)}</td><td>${escape(n.value)}</td>` +
    `<td>${escape(n.line)}</td><td>${escape(n.note)}</td></tr>`);
  return `<div class="pin-notes"><h3>Pinned notes (${notes.length})</h3><table><thead><tr><th>#</th>` +
    `${multiPlot ? '<th>Plot</th>' : ''}<th>Signal</th><th>Timestamp / X</th><th>Value</th><th>Line</th><th>Note</th>` +
    `</tr></thead><tbody>${rows.join('')}</tbody></table></div>`;
}

export function reportFileName(sessionName: string, suffix: string) {
  return `${sessionName.replace(/[^\p{L}\p{N}._-]+/gu, '_')}-${suffix}.html`;
}

function htmlFile(sessionName: string, suffix: string, parts: BlobPart[]) {
  return new File(parts, reportFileName(sessionName, suffix), { type: 'text/html;charset=utf-8' });
}

export function downloadHtml(sessionName: string, suffix: string, parts: BlobPart[]) {
  const file = htmlFile(sessionName, suffix, parts);
  downloadBlob(file, file.name);
}

/** Extra sections for the end of the session report, with the styles they need. */
export interface ReportAppendix { styles: string; html: string }

export async function buildReport(session: SessionDetail, windows: WindowState[], progress: (message: string) => void, appendix?: ReportAppendix) {
  const title = escape(session.name);
  const generated = new Date();
  const captures = await captureWindows(session, windows, progress);
  const summary = captures.map((c, index) => `<tr><td><a href="#window-${index + 1}">${index + 1}. ${escape(c.name)}</a></td><td>${escape(c.source)}</td>
      <td>${escape(c.view)}</td><td>${c.count}</td></tr>`);
  const sections = captures.flatMap((c, index) => [`<section id="window-${index + 1}"><small>${index + 1} · ${escape(c.view)}</small><h2>${escape(c.name)}</h2>
      <p>${escape(c.subtitle)}</p><p>${escape(c.details)}</p>
      <img alt="${escape(c.name)} — ${escape(c.view)} capture" src="`, c.image, `">${notesTable(c)}</section>`]);
  return htmlFile(session.name, 'report', [`<!doctype html><html lang="en"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:">
    <title>${title} — Analysis report</title><style>${styles}${appendix?.styles ?? ''}</style></head><body>
    <header><small>Tracebay · Session report</small><h1>${title}</h1>
    <p>${generated.toISOString()} · ${windows.length} ${windows.length === 1 ? 'window' : 'windows'}</p>
    ${session.description ? `<p>${escape(session.description)}</p>` : ''}</header>
    <nav><table><thead><tr><th>Window</th><th>Source log</th><th>View</th><th>Matched / scanned</th></tr></thead>
    <tbody>${summary.join('')}</tbody></table></nav>`, ...sections, appendix?.html ?? '', '</body></html>']);
}
