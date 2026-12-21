const MARKER = /^[ \t>*#`]*={2,}[ \t]*(?:WINDOW[ \t]+(\d+)|SUMMARY)[ \t]*={2,}[ \t*#`:]*$/gim;

export interface Sections {
  /** Comment per window, by position. */
  windows: string[];
  summary: string;
  /** False when the model ignored the section markers; ``summary`` is then the whole answer. */
  split: boolean;
}

export function splitSections(content: string, windowCount: number): Sections {
  const markers = [...content.matchAll(MARKER)];
  const windows = Array<string>(windowCount).fill('');
  if (!markers.length) return { windows, summary: content.trim(), split: false };
  const summary = [content.slice(0, markers[0].index).trim()];
  markers.forEach((marker, index) => {
    const text = content.slice(marker.index + marker[0].length, markers[index + 1]?.index).trim();
    const position = Number(marker[1]) - 1;
    if (position >= 0 && position < windowCount) windows[position] = [windows[position], text].filter(Boolean).join('\n\n');
    else summary.push(text);
  });
  return { windows, summary: summary.filter(Boolean).join('\n\n'), split: true };
}

/** The whole answer with the machine markers turned into readable headings. */
export function readableResponse(content: string, titles: string[]) {
  return content.replace(MARKER, (_, number) =>
    number ? `## Window ${number}${titles[number - 1] ? `: ${titles[number - 1]}` : ''}` : '## Summary').trim();
}
