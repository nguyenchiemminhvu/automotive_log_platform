import MarkdownIt from 'markdown-it';

// Model output and fetched pages are untrusted: no raw HTML, and no images that
// could send data to a remote server merely by being displayed.
const markdown = new MarkdownIt({ html: false, breaks: true }).disable('image');

markdown.renderer.rules.link_open = (tokens, index, options, _env, self) => {
  tokens[index].attrSet('target', '_blank');
  tokens[index].attrSet('rel', 'noopener noreferrer');
  return self.renderToken(tokens, index, options);
};

export const renderMarkdown = (text: string) => markdown.render(text);

export function Markdown({ text }: { text: string }) {
  return <div className="ai-md" dangerouslySetInnerHTML={{ __html: renderMarkdown(text) }} />;
}
