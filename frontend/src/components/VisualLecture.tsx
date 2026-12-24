import { useMemo } from 'react';
import createDOMPurify from 'dompurify';
import './VisualLecture.css';

export const VISUAL_LECTURE_MARKER = '<!-- codelab-visual-html:v1 -->';
export const MAX_VISUAL_LECTURE_BYTES = 4 * 1024 * 1024;
export const isVisualLecture = (content?: string | null): boolean =>
  !!content?.startsWith(VISUAL_LECTURE_MARKER);

const classes = new Set([
  'vl-hero', 'vl-kicker', 'vl-lead', 'vl-section', 'vl-grid', 'vl-grid-two',
  'vl-card', 'vl-violet', 'vl-blue', 'vl-teal', 'vl-amber', 'vl-badge', 'vl-note',
  'vl-warning', 'vl-success', 'vl-flow', 'vl-step', 'vl-arrow', 'vl-filename',
  'vl-name', 'vl-extension', 'vl-label', 'vl-table', 'vl-example', 'vl-example-title',
  'vl-summary', 'vl-checklist', 'vl-matrix', 'vl-result', 'vl-caption',
]);
const tags = [
  'article', 'section', 'header', 'h2', 'h3', 'h4', 'p', 'div', 'span', 'strong',
  'b', 'em', 'i', 'small', 'ul', 'ol', 'li', 'aside', 'figure', 'figcaption', 'img',
  'table', 'thead', 'tbody', 'tr', 'th', 'td', 'code', 'pre', 'blockquote', 'br', 'hr',
];
const raster = /^data:image\/(?:png|jpeg|webp);base64,[A-Za-z0-9+/]+={0,2}$/i;
function isRasterData(value: string): boolean {
  if (value.length > 2_800_000 || !raster.test(value)) return false;
  const separator = value.indexOf(',');
  const encoded = value.slice(separator + 1);
  if (encoded.length % 4 !== 0) return false;
  try {
    const header = atob(encoded.slice(0, 20));
    const mime = value.slice(0, separator).toLowerCase();
    if (mime === 'data:image/png;base64') return header.startsWith('\x89PNG\r\n\x1a\n');
    if (mime === 'data:image/jpeg;base64') return header.startsWith('\xff\xd8\xff');
    return header.startsWith('RIFF') && header.slice(8, 12) === 'WEBP';
  } catch { return false; }
}

// A separate sanitizer instance: HTML authored for a visual lesson may not
// affect the editor, other materials, styles, or remote resources.
const purifier = createDOMPurify(window);
purifier.addHook('uponSanitizeAttribute', (node, data) => {
  const name = data.attrName;
  if (name === 'class') {
    data.attrValue = data.attrValue.split(/\s+/).filter(c => classes.has(c)).join(' ');
    if (!data.attrValue) data.keepAttr = false;
  } else if (name === 'src') {
    if (node.nodeName !== 'IMG' || !isRasterData(data.attrValue))
      data.keepAttr = false;
  } else if (name === 'alt') {
    if (node.nodeName !== 'IMG') data.keepAttr = false;
    else data.attrValue = data.attrValue.slice(0, 500);
  } else if (name === 'scope') {
    if (node.nodeName !== 'TH' || !['row','col','rowgroup','colgroup'].includes(data.attrValue))
      data.keepAttr = false;
  } else if (name === 'colspan' || name === 'rowspan') {
    if (!['TH','TD'].includes(node.nodeName) || !/^[1-8]$/.test(data.attrValue))
      data.keepAttr = false;
  } else {
    data.keepAttr = false;
  }
});
purifier.addHook('afterSanitizeAttributes', node => {
  if (node.nodeName === 'IMG' && !(node as Element).hasAttribute('src'))
    (node as Element).remove();
});

function sanitize(source: string): string {
  return String(purifier.sanitize(source, {
    ALLOWED_TAGS: tags,
    ALLOWED_ATTR: ['class','src','alt','scope','colspan','rowspan'],
    ALLOW_DATA_ATTR: false,
    ALLOW_ARIA_ATTR: false,
    FORBID_TAGS: ['script','style','iframe','frame','object','embed','link','meta','base',
      'form','input','button','textarea','select','svg','math','video','audio','source',
      'picture','template','a'],
    FORBID_CONTENTS: ['script','style','iframe','frame','object','embed','link','meta',
      'base','form','input','button','textarea','select','svg','math','video','audio',
      'source','picture','template','head','title'],
    KEEP_CONTENT: true,
  })).trim();
}

function checkSize(source: string) {
  if (new TextEncoder().encode(source).length > MAX_VISUAL_LECTURE_BYTES)
    throw new Error('HTML-лекция превышает 4 МБ. Уменьшите изображения.');
}

/** Import local HTML as a safe, branded document; no arbitrary CSS or network URLs. */
export function importVisualLecture(source: string): string {
  checkSize(source);
  const fragment = sanitize(isVisualLecture(source) ? source.slice(VISUAL_LECTURE_MARKER.length) : source);
  if (!fragment.replace(/<[^>]*>/g, '').trim() && !/<img\s/i.test(fragment))
    throw new Error('В HTML-лекции нет поддерживаемого материала.');
  const result = VISUAL_LECTURE_MARKER + '\n' + fragment;
  checkSize(result);
  return result;
}

/** Sanitize again on read; never trust a marker or direct API writes. */
export function visualLectureBody(content: string): string {
  if (!isVisualLecture(content)) throw new Error('Неизвестный формат HTML-лекции.');
  checkSize(content);
  return sanitize(content.slice(VISUAL_LECTURE_MARKER.length));
}

/** The visual HTML is confined to this component and its own fixed CSS. */
export default function VisualLecture({ content }: { content: string }) {
  const result = useMemo(() => {
    try { return { html: visualLectureBody(content), error: '' }; }
    catch (error) { return { html: '', error: error instanceof Error ? error.message : 'Не удалось прочитать лекцию.' }; }
  }, [content]);
  if (result.error) return <p role="alert">{result.error}</p>;
  return <article className="visual-lecture" data-testid="visual-lecture"
    aria-label="Визуальная HTML-лекция"
    dangerouslySetInnerHTML={{ __html: result.html }} />;
}
