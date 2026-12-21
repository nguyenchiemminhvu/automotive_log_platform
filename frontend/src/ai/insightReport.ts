import { downloadHtml, escape, styles, type ReportAppendix } from '../report';
import { aiApi } from './api';
import { renderMarkdown } from './Markdown';
import { readableResponse, splitSections } from './sections';
import type { Insight, InsightAttachment, InsightFollowUp } from './types';

const markdownStyles = `
.ai-md p{white-space:normal;color:inherit}.ai-md ul,.ai-md ol{padding-left:22px}
.ai-md pre{background:#f2f5fa;padding:10px 12px;border-radius:6px;white-space:pre-wrap}
.ai-md table{margin:10px 0}.ai-md td:last-child,.ai-md th:last-child{text-align:left;white-space:normal}
.comment{margin-top:16px;border-left:3px solid #087568;padding-left:14px}.comment h3{margin:0 0 6px;color:#087568;font-size:14px}
.ai-meta{margin:0 0 8px;color:#52647b;font-size:12px;white-space:normal}
`;

const markdown = (text: string) => `<div class="ai-md">${renderMarkdown(text)}</div>`;

/** The follow-up questions and answers, in order, without model reasoning. */
const conversation = (followups: InsightFollowUp[]) => followups.map((turn, index) => {
  const number = index + 1;
  return `<div class="comment"><h3>Follow-up ${number}</h3>${markdown(turn.question)}</div>
    <div class="comment"><h3>AI response</h3>
    <p class="ai-meta">${escape(turn.model)} · ${escape(turn.completed_at)}</p>
    ${markdown(turn.content)}
    ${turn.truncated ? '<p><b>The answer was cut off at the output limit.</b></p>' : ''}</div>`;
}).join('');

const attachmentStats = (a: InsightAttachment) => {
  const images = a.images ? `, ${a.images} image${a.images === 1 ? '' : 's'}` : '';
  return `${a.chars.toLocaleString()} characters${a.truncated ? ', truncated' : ''}${images}`;
};

/** The described issue and the model's saved answer (no reasoning), for the end of the session report. */
export async function loadInsightAppendix(sessionId: string): Promise<ReportAppendix | undefined> {
  const { insight } = await aiApi.insight(sessionId);
  if (!insight) return undefined;
  const response = readableResponse(insight.content, insight.windows.map((w) => w.title));
  const attached = insight.attachments ?? [];
  const attachmentSummary = attached.length
    ? `<p><b>Attached files:</b> ${attached.map((a) =>
        `${escape(a.name)} (${escape(a.format)}${a.ok ? `, ${attachmentStats(a)}` : ', not read'})`,
      ).join('; ')}</p>`
    : '';
  return {
    styles: markdownStyles,
    html: `<section><h2>AI Insight</h2>
      <p>${escape(insight.model)} · ${escape(insight.completed_at)}. AI-generated; verify findings against the logs.</p>
      <div class="comment"><h3>Issue description</h3>${markdown(insight.description.trim() || 'N/A')}${attachmentSummary}</div>
      <div class="comment"><h3>AI response</h3>${markdown(response)}
      ${insight.truncated ? '<p><b>The answer was cut off at the output limit.</b></p>' : ''}</div>
      ${conversation(insight.followups ?? [])}</section>`,
  };
}

export function downloadInsightReport(sessionName: string, insight: Insight) {
  const title = escape(sessionName);
  const sections = splitSections(insight.content, insight.windows.length);
  const windows = insight.windows.flatMap((win, index) => {
    const number = index + 1;
    const notes = win.notes.length
      ? `<div class="pin-notes"><h3>Pinned notes</h3><ul>${win.notes.map((note) => `<li>${escape(note)}</li>`).join('')}</ul></div>`
      : '';
    const comment = sections.windows[index]
      ? markdown(sections.windows[index])
      : '<p>The model gave no separate comment for this window. See the overall summary.</p>';
    return [`<section id="window-${number}"><small>${number} · ${escape(win.view)}</small><h2>${escape(win.title)}</h2>
      <p>${escape(win.details)}</p>${win.image ? `<img alt="${escape(win.title)} capture" src="` : ''}`,
      win.image, `${win.image ? '">' : ''}${notes}<div class="comment"><h3>AI comment</h3>${comment}</div></section>`];
  });
  const sources = insight.sources.length
    ? `<section><h2>Linked pages</h2><ul>${insight.sources.map((s) =>
        `<li>${escape(s.url)} — ${s.ok ? 'included' : `not fetched: ${escape(s.error)}`}</li>`).join('')}</ul></section>`
    : '';
  const followups = insight.followups ?? [];
  const followupSection = followups.length
    ? `<section><h2>Follow-up conversation</h2>${conversation(followups)}</section>`
    : '';
  const attachments = insight.attachments?.length
    ? `<section><h2>Attached files</h2><ul>${insight.attachments.map((a) =>
        `<li>${escape(a.name)} (${escape(a.format)}) — ${a.ok ? attachmentStats(a) : `not read: ${escape(a.error)}`}</li>`).join('')}</ul></section>`
    : '';
  downloadHtml(sessionName, 'ai-insight', [`<!doctype html><html lang="en"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:">
    <title>${title} — AI Insight report</title><style>${styles}${markdownStyles}@media print{section img{max-height:60vh}}</style></head><body>
    <header><small>Tracebay · AI Insight report</small><h1>${title}</h1>
    <p>${escape(insight.completed_at)} · ${escape(insight.model)} at ${escape(insight.endpoint)}</p>
    <p>AI-generated analysis. Verify findings against the logs.</p></header>
    <section><h2>Overall summary</h2>${markdown(sections.summary || 'The model gave no overall summary.')}
    ${insight.truncated ? '<p><b>The answer was cut off at the output limit.</b></p>' : ''}</section>
    ${insight.description.trim() ? `<section><h2>Problem description</h2>${markdown(insight.description)}</section>` : ''}
    <nav><table><thead><tr><th>Window</th><th>Source log</th><th>View</th></tr></thead><tbody>${insight.windows.map((win, i) =>
      `<tr><td><a href="#window-${i + 1}">${i + 1}. ${escape(win.title)}</a></td><td>${escape(win.source)}</td><td>${escape(win.view)}</td></tr>`).join('')}</tbody></table></nav>`,
    ...windows, followupSection, attachments, sources, '</body></html>']);
}
