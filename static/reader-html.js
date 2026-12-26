// ── Beat Book — reader helpers ───────────────────────────────────────────────
// Escaping, the HTML sanitizer and the story-text formatting the reader uses.
// Nothing here keeps state. Exposes window.ReaderHtml; load before reader.js.
(function () {
  "use strict";

  function fmtSim(sim) { return typeof sim === 'number' ? sim.toFixed(2) : '—'; }

  // A quote made of several verbatim passages is shown joined with "…".
  function quoteHtml(f) {
    const parts = (f.quote_parts && f.quote_parts.length) ? f.quote_parts : [f.quote || ''];
    return parts.map(escapeHtml).join(' … ');
  }

  // ── Pure helpers (verbatim from the viewer) ─────────────────────────────
  function escapeHtml(s) {
    return String(s).replace(/[&<>"']/g, c => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
    })[c]);
  }

  // ── HTML sanitizer ──────────────────────────────────────────────────────
  // Everything is parsed inertly (DOMParser never runs scripts or loads
  // resources) and rebuilt from an allowlist before it reaches innerHTML.
  // Event-handler attributes are never allowed; the generated markup carries
  // data-reader-* attributes instead, which one delegated listener handles.
  const SAFE_TAGS = new Set(('a abbr b blockquote br code dd del details div dl dt em h1 h2 h3 h4 h5 h6 hr i img '
    + 'li mark ol p pre s small span strong sub summary sup table tbody td tfoot th thead time tr u ul button '
    + 'svg path circle line polyline').split(' '));
  const DROP_TAGS = new Set(['script', 'style', 'iframe', 'object', 'embed', 'link', 'meta', 'base', 'form',
    'input', 'textarea', 'select', 'template', 'noscript', 'math', 'foreignobject']);
  const SAFE_ATTRS = new Set(('class title alt href src colspan rowspan open type aria-hidden aria-label aria-expanded '
    + 'datetime data-reader-action data-n data-k data-article-id data-i '
    + 'viewbox fill stroke stroke-width stroke-linecap stroke-linejoin points d cx cy r x1 y1 x2 y2').split(' '));
  const SAFE_BUTTON_TYPES = new Set(['button']);
  const DELAY_STYLE_RE = /^\s*animation-delay:\s*[\d.]+s;?\s*$/;

  // http(s) and mailto only; anything else (javascript:, data:, vbscript:) is dropped.
  function safeUrl(url, allowMailto) {
    const u = String(url || '').trim();
    if (/^https?:\/\//i.test(u)) return u;
    if (allowMailto && /^mailto:/i.test(u)) return u;
    return null;
  }

  function sanitizeNode(node) {
    Array.from(node.childNodes).forEach(child => {
      if (child.nodeType === 3) return;                       // text
      if (child.nodeType !== 1) { child.remove(); return; }   // comments, etc.
      const tag = child.localName.toLowerCase();
      if (DROP_TAGS.has(tag)) { child.remove(); return; }
      sanitizeNode(child);
      if (!SAFE_TAGS.has(tag)) { child.replaceWith(...Array.from(child.childNodes)); return; }
      Array.from(child.attributes).forEach(attr => {
        const name = attr.name.toLowerCase();
        if (name === 'style' && DELAY_STYLE_RE.test(attr.value)) return;
        if (!SAFE_ATTRS.has(name)) { child.removeAttribute(attr.name); return; }
        if (name === 'href') {
          const ok = tag === 'a' ? (attr.value.trim() === '#' ? '#' : safeUrl(attr.value, true)) : null;
          if (ok === null) child.removeAttribute(attr.name); else child.setAttribute(attr.name, ok);
        } else if (name === 'src') {
          const ok = tag === 'img' ? safeUrl(attr.value) : null;
          if (ok === null) child.removeAttribute(attr.name); else child.setAttribute(attr.name, ok);
        } else if (name === 'type' && !(tag === 'button' && SAFE_BUTTON_TYPES.has(attr.value))) {
          child.removeAttribute(attr.name);
        }
      });
      if (tag === 'a' && child.hasAttribute('href') && child.getAttribute('href') !== '#') {
        child.setAttribute('target', '_blank');
        child.setAttribute('rel', 'noopener noreferrer');
      } else if (tag === 'a') {
        child.removeAttribute('target');
      }
    });
  }

  function sanitizeHtml(html) {
    const doc = new DOMParser().parseFromString(`<body>${html}`, 'text/html');
    sanitizeNode(doc.body);
    return doc.body.innerHTML;
  }

  function setHtml(el, html) { el.innerHTML = sanitizeHtml(html); }

  function prettifyTitle(stem) {
    return String(stem)
      .replace(/[_\-]+/g, ' ')
      .replace(/\bbeat book\b/i, '')
      .replace(/\s+/g, ' ')
      .trim()
      .replace(/\b\w/g, c => c.toUpperCase()) || 'Beat Book';
  }

  function formatAuthorName(author) {
    if (!author) return 'Unknown';
    let cleaned = author.replace(/\s*[\w.-]+@[\w.-]+\.\w+\s*/g, ' ').trim();
    const authors = cleaned.split(';').map(name =>
      name.trim().toLowerCase().replace(/\b\w/g, ch => ch.toUpperCase())
    ).filter(name => name.length > 0);
    return authors.join(', ') || 'Unknown';
  }

  function extractArticleContent(content) {
    if (!content) return '';
    let result = content;
    const marker = 'Read News Document';
    const markerIndex = result.indexOf(marker);
    if (markerIndex !== -1) result = result.substring(markerIndex + marker.length).trim();
    const copyrightIndex = result.indexOf('© Copyright');
    if (copyrightIndex !== -1) result = result.substring(0, copyrightIndex).trim();

    if (/<[a-z!\/][^>]*>|&lt;[a-z]/i.test(result)) {
      const decode = (s) => { const ta = document.createElement('textarea'); ta.innerHTML = s; return ta.value; };
      result = decode(decode(result));
      result = result.replace(/<\s*br\s*\/?\s*>/gi, '\n');
      result = result.replace(/<\/\s*(p|div|li|h[1-6]|blockquote|tr|article|section)\s*>/gi, '\n\n');
      result = result.replace(/<\s*(p|div|li|h[1-6]|blockquote|tr|article|section)(\s[^>]*)?>/gi, '\n\n');
      result = result.replace(/<[^>]+>/g, ' ');
      result = result.replace(/[ \t]+/g, ' ').replace(/ *\n */g, '\n').replace(/\n{3,}/g, '\n\n').trim();
    }
    if (/\n\s*\n/.test(result)) return result;

    const abbreviations = [
      ['U.S.', '<<US>>'], ['U.K.', '<<UK>>'], ['Ph.D.', '<<PHD>>'], ['M.D.', '<<MD>>'],
      ['Dr.', '<<DR>>'], ['Mr.', '<<MR>>'], ['Mrs.', '<<MRS>>'], ['Ms.', '<<MS>>'],
      ['Jr.', '<<JR>>'], ['Sr.', '<<SR>>']
    ];
    abbreviations.forEach(([abbr, ph]) => { result = result.replaceAll(abbr, ph); });
    result = result.replace(/\.([A-Z])/g, '.\n$1');
    abbreviations.forEach(([abbr, ph]) => { result = result.replaceAll(ph, abbr); });
    return result;
  }

  const TINY_PARA_CHARS = 30;
  const SLIVER_OVERLAP_CHARS = 30;
  const CHROME_LABEL_RE = /^(related|read more|read also|see also|related stories|related articles|recommended|more from|trending|advertisement|sponsored)$/i;

  function tidyPassageRanges(content, passage) {
    if (!passage || !content) return [];
    const pStart = passage.offset;
    const pEnd = passage.offset + passage.length;
    const paragraphs = [];
    const sepRe = /\n\s*\n+/g;
    let cursor = 0, m;
    while ((m = sepRe.exec(content)) !== null) {
      if (m.index > cursor) paragraphs.push({ start: cursor, end: m.index });
      cursor = m.index + m[0].length;
    }
    if (content.length > cursor) paragraphs.push({ start: cursor, end: content.length });

    const dropped = new Set();
    for (let i = 0; i < paragraphs.length; i++) {
      const p = paragraphs[i];
      const text = content.slice(p.start, p.end).trim();
      if (CHROME_LABEL_RE.test(text)) { dropped.add(i); if (i + 1 < paragraphs.length) dropped.add(i + 1); }
    }
    const ranges = [];
    for (let i = 0; i < paragraphs.length; i++) {
      if (dropped.has(i)) continue;
      const p = paragraphs[i];
      const overlapStart = Math.max(p.start, pStart);
      const overlapEnd = Math.min(p.end, pEnd);
      if (overlapEnd <= overlapStart) continue;
      const overlapLen = overlapEnd - overlapStart;
      const paraLen = p.end - p.start;
      if (paraLen < TINY_PARA_CHARS) continue;
      if (overlapLen < SLIVER_OVERLAP_CHARS && overlapLen / paraLen < 0.3) continue;
      if (overlapLen / paraLen >= 0.5) ranges.push({ offset: p.start, length: paraLen });
      else ranges.push({ offset: overlapStart, length: overlapLen });
    }
    return ranges;
  }

  // Two layers: the whole matched passage (light) and the sub-spans the
  // leave-one-out pass found carry the claim (strong).
  function renderLayered(content, bandRanges, keyRanges) {
    if ((!bandRanges || !bandRanges.length) && (!keyRanges || !keyRanges.length)) return escapeHtml(content);
    const cuts = new Set([0, content.length]);
    const all = [...(bandRanges || []), ...(keyRanges || [])];
    all.forEach(r => { cuts.add(Math.max(0, r.offset)); cuts.add(Math.min(content.length, r.offset + r.length)); });
    const points = [...cuts].sort((a, b) => a - b);
    const inside = (ranges, a, b) => (ranges || []).some(r => r.offset <= a && r.offset + r.length >= b);
    let out = '';
    for (let i = 0; i < points.length - 1; i++) {
      const a = points[i], b = points[i + 1];
      if (b <= a) continue;
      const text = escapeHtml(content.slice(a, b));
      if (inside(keyRanges, a, b)) out += `<mark class="passage-match passage-key">${text}</mark>`;
      else if (inside(bandRanges, a, b)) out += `<mark class="passage-match">${text}</mark>`;
      else out += text;
    }
    return out;
  }

  window.ReaderHtml = { fmtSim, quoteHtml, escapeHtml, setHtml, prettifyTitle, formatAuthorName, extractArticleContent, tidyPassageRanges, renderLayered };
})();
