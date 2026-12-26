// ── Beat Book — "How this book was made" ────────────────────────────────────
// Turns a book's build record (<stem>.manifest.json) into the timeline shown in
// the reader's side panel. Nothing here keeps state. Exposes window.BuildRecord;
// load after reader-html.js and before reader.js.
(function () {
  "use strict";

  const { fmtSim, quoteHtml, escapeHtml } = window.ReaderHtml;

  // ── "How this book was made" panel (from <stem>.manifest.json) ──────────
  function fmtSeconds(sec) {
    if (typeof sec !== 'number') return '';
    if (sec < 90) return `${Math.round(sec)} s`;
    return `${Math.floor(sec / 60)} min ${Math.round(sec % 60)} s`;
  }
  function fmtNum(n) { return typeof n === 'number' ? n.toLocaleString() : '—'; }
  function sumUsage(calls) {
    const t = { input: 0, output: 0, cacheRead: 0 };
    (calls || []).forEach(c => {
      const u = c.usage || {};
      t.input += (u.input_tokens || 0) + (u.cache_creation_input_tokens || 0);
      t.cacheRead += u.cache_read_input_tokens || 0;
      t.output += u.output_tokens || 0;
    });
    return t;
  }
  function hostLink(url) {
    try { return new URL(url).hostname.replace(/^www\./, ''); } catch (e) { return url; }
  }
  function safeHref(url) { return /^https?:\/\//i.test(url || '') ? escapeHtml(url) : '#'; }

  // ── "How this book was made": the build record as a timeline ────────────
  // The stages in the order they ran. Each stage opens to
  // an activity feed of what its agent did, turn by turn. Records made
  // before steps were timestamped keep the order, without clock times.
  function fmtClock(sec) {
    if (typeof sec !== 'number' || !isFinite(sec) || sec < 0) return '';
    const s = Math.round(sec);
    return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, '0')}`;
  }
  function fmtTokens(calls) {
    const u = sumUsage(calls);
    if (!u.input && !u.cacheRead && !u.output) return '';
    return `${fmtNum(u.input + u.cacheRead)} in / ${fmtNum(u.output)} out`;
  }
  function plural(n, one, many) { return `${fmtNum(n)} ${n === 1 ? one : (many || one + 's')}`; }
  function groupBy(items, key) {
    const out = new Map();
    items.forEach(x => { const k = key(x); if (!out.has(k)) out.set(k, []); out.get(k).push(x); });
    return out;
  }

  // Feather-style icons, matching the app's other inline SVGs.
  const BT_ICON = {
    inbox: '<polyline points="22 12 16 12 14 15 10 15 8 12 2 12"/><path d="M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z"/>',
    pen: '<path d="M12 20h9"/><path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z"/>',
    scissors: '<circle cx="6" cy="6" r="3"/><circle cx="6" cy="18" r="3"/><line x1="20" y1="4" x2="8.12" y2="15.88"/><line x1="14.47" y1="14.48" x2="20" y2="20"/><line x1="8.12" y1="8.12" x2="12" y2="12"/>',
    globe: '<circle cx="12" cy="12" r="10"/><line x1="2" y1="12" x2="22" y2="12"/><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"/>',
    link: '<path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/>',
    check: '<polyline points="20 6 9 17 4 12"/>',
    x: '<line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/>',
    search: '<circle cx="11" cy="11" r="8"/><line x1="21" y1="21" x2="16.65" y2="16.65"/>',
    file: '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="16" y1="13" x2="8" y2="13"/><line x1="16" y1="17" x2="8" y2="17"/>',
    list: '<line x1="8" y1="6" x2="21" y2="6"/><line x1="8" y1="12" x2="21" y2="12"/><line x1="8" y1="18" x2="21" y2="18"/><line x1="3" y1="6" x2="3.01" y2="6"/><line x1="3" y1="12" x2="3.01" y2="12"/><line x1="3" y1="18" x2="3.01" y2="18"/>',
    added: '<path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><polyline points="22 4 12 14.01 9 11.01"/>',
    rejected: '<circle cx="12" cy="12" r="10"/><line x1="15" y1="9" x2="9" y2="15"/><line x1="9" y1="9" x2="15" y2="15"/>',
    flag: '<path d="M4 15s1-1 4-1 5 2 8 2 4-1 4-1V3s-1 1-4 1-5-2-8-2-4 1-4 1z"/><line x1="4" y1="22" x2="4" y2="15"/>',
    alert: '<path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/>',
    step: '<circle cx="12" cy="12" r="3"/>',
    chevron: '<polyline points="6 9 12 15 18 9"/>',
  };
  function btIcon(name) {
    return `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${BT_ICON[name] || ''}</svg>`;
  }

  // ── Building blocks ──
  function btChip(text) { return `<span class="bt-chip">${text}</span>`; }

  function btKv(rows) {
    const items = rows.filter(r => r && r[1]).map(([k, v]) => `<div><dt>${escapeHtml(k)}</dt><dd>${v}</dd></div>`).join('');
    return items ? `<dl class="bt-kv">${items}</dl>` : '';
  }

  // One line in a stage's activity feed.
  function btEvent(icon, html, tone) {
    return `<li class="bt-ev${tone ? ' bt-ev-' + tone : ''}"><span class="bt-ev-icon">${btIcon(icon)}</span><div class="bt-ev-body">${html}</div></li>`;
  }
  function btBreak(label, clock) {
    return `<li class="bt-break"><span>${escapeHtml(label)}</span>${clock ? `<time>${escapeHtml(clock)}</time>` : ''}</li>`;
  }
  function btFeed(items) { return items ? `<ol class="bt-feed">${items}</ol>` : ''; }

  function btStage(s) {
    return `<li class="bt-stage bt-hue-${s.hue}${s.status ? ' bt-' + s.status : ''}">
      <details${s.open ? ' open' : ''}>
        <summary class="bt-stage-head">
          <span class="bt-badge">${btIcon(s.icon)}</span>
          <span class="bt-stage-main">
            <span class="bt-stage-title">${escapeHtml(s.title)}</span>
            ${s.sub ? `<span class="bt-stage-sub">${s.sub}</span>` : ''}
            ${(s.chips || []).length ? `<span class="bt-chips">${s.chips.join('')}</span>` : ''}
          </span>
          <span class="bt-chevron">${btIcon('chevron')}</span>
        </summary>
        <div class="bt-stage-body">${s.body || ''}</div>
      </details>
    </li>`;
  }

  function btEgress(m, stageNames) {
    const rows = ((m.egress || {}).rows || []).filter(r => stageNames.includes(r.stage));
    if (!rows.length) return '';
    return rows.map(r => `${escapeHtml(r.sends)} <span class="bt-arrow">→</span> ${r.to && r.to.local ? '<span class="mf-local">stays on this machine</span>' : `<strong>${escapeHtml((r.to && r.to.service) || '')}</strong>`}`).join('<br>');
  }

  // Long quotes start clamped to a few lines, with a button to show them all.
  function btQuote(f) {
    const long = (f.quote || '').length > 280;
    return `<blockquote class="bt-quote${long ? ' bt-clamped' : ''}"><span class="bt-quote-text">“${quoteHtml(f)}”</span></blockquote>`
      + (long ? '<button type="button" class="bt-quote-toggle" aria-expanded="false" data-reader-action="toggle-quote">Show full quote</button>' : '');
  }
  function toggleQuote(btn) {
    const q = btn.previousElementSibling;
    const open = q.classList.toggle('bt-clamped') === false;
    btn.setAttribute('aria-expanded', String(open));
    btn.textContent = open ? 'Show less' : 'Show full quote';
  }

  function btPrompt(label, text) {
    return text ? `<details class="bt-more"><summary>${escapeHtml(label)}</summary><pre>${escapeHtml(text)}</pre></details>` : '';
  }

  // ── Stage feeds ──
  function writerFeed(m, rel) {
    const agent = m.agent || {};
    const titles = {};
    [...(agent.stories_read || []), ...(agent.stories_scanned_only || [])].forEach(s => { titles[s.index] = s.title; });
    const calls = groupBy(agent.model_calls || [], c => c.turn);
    const tools = groupBy(agent.tool_calls || [], c => c.turn);
    const turns = [...new Set([...calls.keys(), ...tools.keys()])].sort((a, b) => a - b);
    const fw = agent.final_write || {};
    return turns.map(turn => {
      const mc = calls.get(turn) || [], tc = tools.get(turn) || [];
      const first = Math.min(...[...mc, ...tc].map(x => x.t).filter(t => typeof t === 'number'));
      const rows = tc.map(t => {
        const i = t.input || {};
        switch (t.tool) {
          case 'view_topics': return btEvent('list', 'Looked at the list of topics');
          case 'list_stories_in_topic': return btEvent('list', `Listed the stories in <strong>${escapeHtml(i.topic || '')}</strong>`);
          case 'read_stories_in_topic': return btEvent('list', `Skimmed a 2,000-character excerpt of every story in <strong>${escapeHtml(i.topic || '')}</strong>`);
          case 'read_story': return btEvent('file', `<span class="bt-verb">Read</span> ${escapeHtml(titles[i.index] || `Story ${i.index}`)}`);
          case 'search_stories': return btEvent('search', `Searched your stories for “${escapeHtml(i.query || '')}”`);
          case 'generate_beat_book': return '';
          default: return btEvent('step', escapeHtml(t.tool));
        }
      });
      if (mc.some(c => c.phase === 'write')) {
        rows.push(btEvent('pen', `Wrote the draft${fw.chars ? ` <span class="bt-muted">· ${fmtNum(fw.chars)} characters${fw.continuation_rounds ? ` over ${plural(fw.continuation_rounds + 1, 'request')}` : ''}</span>` : ''}${fw.truncated ? '<div class="bt-warn">It hit the output limit and may be cut off.</div>' : ''}`, 'key'));
      }
      return btBreak(`Turn ${turn + 1}`, rel(first)) + (rows.join('') || btEvent('step', '<span class="bt-muted">Planned its next step</span>'));
    }).join('');
  }

  function researchEvent(r, e) {
    const link = (url, title) => `<a href="${safeHref(url)}" target="_blank" rel="noopener">${escapeHtml(title || hostLink(url))}</a>`;
    switch (e.kind) {
      case 'search': return btEvent('search', `Searched the web for “${escapeHtml((r.web_searches || [])[e.i] || '')}”`);
      case 'fetch': {
        const p = (r.pages_read || [])[e.i] || {};
        return btEvent('file', `<span class="bt-verb">Read</span> ${link(p.final_url || p.url, p.title)} <span class="bt-muted">· ${escapeHtml(hostLink(p.url || ''))}${p.cached ? ' · saved copy' : ''}</span>`);
      }
      case 'repeat_fetch': return btEvent('file', '<span class="bt-muted">Asked again for a page it had already read</span>');
      case 'fetch_error': return btEvent('alert', `Couldn't open a page <span class="bt-muted">· ${escapeHtml((r.fetch_errors || [])[e.i] || '')}</span>`, 'warn');
      case 'fact_accepted': {
        const f = (r.facts_accepted || [])[e.i] || {};
        return btEvent('added', `<div class="bt-ev-label">Fact added</div>
          <p class="bt-fact">${escapeHtml(f.fact || '')}</p>
          ${btQuote(f)}
          <div class="bt-muted">${link(f.final_url || f.url, f.source_name || f.title)} · placed in ${escapeHtml(f.section || 'the book')}</div>`, 'ok');
      }
      case 'fact_rejected': {
        const f = (r.facts_rejected || [])[e.i] || {};
        return btEvent('rejected', `<div class="bt-ev-label">Fact rejected</div>
          <p class="bt-fact">${escapeHtml(f.fact || '')}</p>
          <div class="bt-reason">${escapeHtml(f.reason || '')}</div>`, 'no');
      }
      case 'finalize': return btEvent('flag', `Finished${r.summary ? `<blockquote class="bt-quote bt-summary-quote">${escapeHtml(r.summary)}</blockquote>` : ''}`, 'key');
      default: return '';
    }
  }

  function researchFeed(m, rel) {
    const r = m.research || {};
    if ((r.events || []).length) {
      const calls = groupBy(r.model_calls || [], c => c.turn);
      const events = groupBy(r.events, e => e.turn);
      return [...new Set([...calls.keys(), ...events.keys()])].map(turn => {
        const evs = events.get(turn) || [], mc = calls.get(turn) || [];
        const first = Math.min(...[...mc, ...evs].map(x => x.t).filter(t => typeof t === 'number'));
        return btBreak(turn === 'finalize' ? 'Extra turn to finish' : `Turn ${turn}`, rel(first))
          + (evs.map(e => researchEvent(r, e)).join('') || btEvent('step', '<span class="bt-muted">Planned its next step</span>'));
      }).join('');
    }
    // Older records: no order within the stage, so group by kind.
    const group = (label, kind, list) => (list || []).length ? btBreak(label) + list.map((_, i) => researchEvent(r, { kind, i })).join('') : '';
    return group('Searches', 'search', r.web_searches) + group('Pages read', 'fetch', r.pages_read)
      + group('Facts added', 'fact_accepted', r.facts_accepted) + group('Rejected', 'fact_rejected', r.facts_rejected)
      + (r.finalized ? researchEvent(r, { kind: 'finalize' }) : '');
  }

  const CITE_STEP = {
    embedding_sources: 'Turned every passage in your stories into an embedding',
    embedding_beatbook: "Turned the book's sentences into embeddings",
    calibrating: 'Set the match cutoff for these stories',
    matching: 'Matched each claim to its closest passages',
    highlighting: 'Found the words that carry each match',
    anchors: 'Looked for claims whose names, figures and dates appear together in one story',
    sorting: 'Sorted unmatched claims into facts, analysis and suggestions',
    ideas: 'Checked each story idea against the coverage',
  };

  // ── The panel ──
  function renderTimeline(m) {
    const t0 = m.started_at;
    const rel = t => (typeof t === 'number' && isFinite(t) && t0) ? fmtClock(Math.max(0, t - t0)) : '';
    const agent = m.agent || {}, research = m.research || {}, stages = m.stages || {};
    const cites = m.citations || {}, stats = cites.stats || {}, corpus = m.corpus || {};
    const cal = cites.calibration || {};
    const webOff = research.skipped || m.web_research === false;
    const chatEffort = ((m.providers || {}).chat || {}).effort || '';
    const accepted = research.facts_accepted || [], rejected = research.facts_rejected || [];
    const read = agent.stories_read || [], scanned = agent.stories_scanned_only || [];
    const problems = [...(m.errors || []), ...(m.draft_check && !m.draft_check.ok ? m.draft_check.problems : [])];
    const failed = m.status === 'failed';
    const took = (k) => stages[k] && typeof stages[k].seconds === 'number' ? fmtSeconds(stages[k].seconds) : '';
    const list = [];

    // Stories and settings
    list.push(btStage({
      hue: 'neutral', icon: 'inbox', title: 'Stories and settings', sub: 'Before the build started',
      chips: [btChip(plural(corpus.num_stories || 0, 'story', 'stories')), btChip(escapeHtml(m.style || '')),
              btChip(`about ${fmtNum(m.target_words)} words`), btChip(webOff ? (m.update ? 'No web research in this update' : 'Web research off') : 'Web research on'),
              m.custom_instructions ? btChip('Custom instructions') : ''],
      body: btKv([
        ['Topics', escapeHtml((m.selected_topics || []).join(', '))],
        ['Custom instructions', m.custom_instructions
          ? `<span class="bt-instructions">${escapeHtml(m.custom_instructions)}</span>${m.update ? ' <span class="muted">(given when the book was built)</span>' : ''}` : ''],
        ['Stories in those topics', agent.stories_in_scope != null ? fmtNum(agent.stories_in_scope) : ''],
        ['Sent', btEgress(m, ['Parse PDFs and URLs', 'Read scanned PDFs', 'Find stories in documents', 'Group stories into topics', 'Name the topics'])],
        ['Note', (m.settings_from_shell || []).length ? `These settings came from the shell that started the server, not .env: ${m.settings_from_shell.map(escapeHtml).join(', ')}` : ''],
      ]),
    }));

    // Explore and write
    if (stages.write || (agent.model_calls || []).length) {
      const explore = (agent.model_calls || []).filter(c => c.phase !== 'write');
      const write = (agent.model_calls || []).filter(c => c.phase === 'write');
      list.push(btStage({
        hue: 'neutral', icon: 'pen', title: 'Read your stories and write the draft',
        sub: [took('write'), escapeHtml(agent.write_model || '')].filter(Boolean).join(' · '),
        chips: [btChip(`${fmtNum(read.length)} read in full`), scanned.length ? btChip(`${fmtNum(scanned.length)} skimmed`) : '', btChip(plural(agent.turns || 0, 'turn'))],
        body: btFeed(writerFeed(m, rel)) + btKv([
          ['Explored with', explore.length ? `${escapeHtml(agent.explore_model || '')}${fmtTokens(explore) ? ` <span class="bt-muted">· ${fmtTokens(explore)} tokens</span>` : ''}` : ''],
          ['Wrote with', write.length ? `${escapeHtml(agent.write_model || '')}${chatEffort ? ` <span class="bt-muted">· ${escapeHtml(chatEffort)} effort</span>` : ''}${fmtTokens(write) ? ` <span class="bt-muted">· ${fmtTokens(write)} tokens</span>` : ''}` : ''],
          ['Sent', btEgress(m, ['Write the beat book'])],
        ]) + btPrompt('Instructions given to the writing model', agent.write_system_prompt),
      }));
    }

    // Trim
    if (m.trim) {
      const tr = m.trim;
      list.push(btStage({
        hue: 'neutral', icon: 'scissors', title: 'Trim the draft to length',
        sub: took('trim'),
        chips: [btChip(`${fmtNum(tr.words_before)} words, target ${fmtNum(tr.target_words)}`), tr.used ? btChip(plural((tr.removed || []).length, 'passage') + ' cut') : btChip('Not used')],
        body: `<p class="bt-p">${escapeHtml(tr.reason || '')}</p>`
          + btFeed((tr.used ? (tr.removed || []) : []).map(x => btEvent('scissors', `${escapeHtml(x.text || '')} <span class="bt-muted">· ${escapeHtml(x.section || '')}</span>`)).join('')),
      }));
    }

    // Web research
    if (webOff && m.update) {
      // Adding stories never searches the web; facts from earlier research stay in the book.
      const kept = (research.prior_facts || []).length;
      list.push(btStage({ hue: 'neutral', status: 'skipped', icon: 'globe', title: 'Web research', sub: 'Not part of this update',
        body: `<p class="bt-p">Adding stories does not search the web. ${kept ? `The ${plural(kept, 'web fact', 'web facts')} already in the book ${kept === 1 ? 'was' : 'were'} kept.` : ''} Use Update, then Refresh web research, to look for what is new.</p>` }));
    } else if (webOff) {
      list.push(btStage({ hue: 'neutral', status: 'skipped', icon: 'globe', title: 'Web research', sub: 'Turned off for this book',
        body: '<p class="bt-p">Nothing was added from the web. Everything in the book comes from your stories and the writing model.</p>' }));
    } else if ((research.model_calls || []).length) {
      const diff = (m.research_changes || {}).unified_diff;
      list.push(btStage({
        hue: 'neutral', icon: 'globe', title: 'Web research',
        sub: [took('research'), escapeHtml(research.model || '')].filter(Boolean).join(' · '),
        chips: [btChip(plural((research.web_searches || []).length, 'search', 'searches')), btChip(`${plural((research.pages_read || []).length, 'page')} read`),
                btChip(`${plural(accepted.length, 'fact')} added`), rejected.length ? btChip(`${fmtNum(rejected.length)} rejected`) : ''],
        body: `<p class="bt-p bt-muted">The research model can't edit the book. It submits each fact with a quote from a page it read, and the app checks the quote before adding the fact.</p>`
          + btFeed(researchFeed(m, rel)) + btKv([
            ['Model', `${escapeHtml(research.model || '')}${fmtTokens(research.model_calls) ? ` <span class="bt-muted">· ${fmtTokens(research.model_calls)} tokens</span>` : ''}`],
            ['Sent', btEgress(m, ['Add web research'])],
          ]) + (diff ? `<details class="bt-more"><summary>Changes to the draft</summary><pre class="mf-diff">${diff.split('\n').map(l => `<span class="${l.startsWith('+') && !l.startsWith('+++') ? 'd-add' : l.startsWith('-') && !l.startsWith('---') ? 'd-del' : ''}">${escapeHtml(l)}</span>`).join('\n')}</pre></details>` : ''),
      }));
    } else {
      list.push(btStage({ hue: 'neutral', status: 'error', icon: 'globe', title: 'Web research', sub: 'Did not run, or failed',
        body: '<p class="bt-p">The book is the unrevised draft.</p>' }));
    }

    // Citations
    if (stages.citations || stats.claims) {
      const sorting = stats.claim_sorting || null;
      list.push(btStage({
        hue: 'neutral', icon: 'link', title: 'Match claims to your stories',
        sub: [took('citations'), escapeHtml(((m.providers || {}).embeddings || {}).model || '')].filter(Boolean).join(' · '),
        chips: [btChip(`${fmtNum(stats.cited)} of ${fmtNum(stats.claims)} matched`), stats.unsupported ? btChip(`${fmtNum(stats.unsupported)} unsourced facts`) : '',
                stats.analysis ? btChip(`${fmtNum(stats.analysis)} analysis`) : '', stats.guidance ? btChip(`${fmtNum(stats.guidance)} tips`) : ''],
        body: btFeed((cites.steps || []).map(s => btEvent('step', `${escapeHtml(CITE_STEP[s.stage] || s.stage)}${rel(s.t) ? ` <span class="bt-muted">· ${rel(s.t)}</span>` : ''}`)).join('')) + btKv([
          ['Matched', `${fmtNum(stats.cited)} of ${fmtNum(stats.claims)} claims${stats.cited_by_anchors ? `, ${fmtNum(stats.cited_by_anchors)} of them on the names, figures and dates they state` : ''}`],
          ['Sorted', sorting ? `${escapeHtml(sorting.model || '')} labeled the rest: ${fmtNum(sorting.fact)} facts, ${fmtNum(sorting.analysis)} analysis, ${fmtNum(sorting.suggestion)} suggestions` : ''],
          ['Cutoff', typeof cal.threshold === 'number' ? `${fmtSim(cal.threshold)}. <span class="bt-muted">A passage must be at least this similar to count as a match. It's set from how similar unrelated passages in your stories are.</span>` : ''],
          ['Story ideas', ideaRow(stats.idea_check)],
          ['Sent', btEgress(m, ['Match citations', 'Sort unsourced claims', 'Check story ideas'])],
        ]),
      }));
    }

    // Outcome
    list.push(btStage({
      hue: failed || problems.length ? 'danger' : 'done', icon: failed ? 'x' : (problems.length ? 'alert' : 'check'),
      title: failed ? 'Build failed' : (problems.length ? 'Book ready, with problems' : 'Book ready'),
      sub: m.finished_at ? `Finished at ${rel(m.finished_at)}` : '',
      body: problems.length ? `<ul class="bt-problems">${problems.map(e => `<li>${escapeHtml(e)}</li>`).join('')}</ul>` : '<p class="bt-p bt-muted">No problems were recorded.</p>',
      open: problems.length > 0,
    }));

    return `<div class="bt"><ol class="bt-stages">${list.join('')}</ol></div>`;
  }

  // What the idea check found, for the build record.
  function ideaRow(ic) {
    if (!ic || !ic.ideas) return '';
    const judged = (ic.covered || 0) + (ic.partial || 0) + (ic.open || 0);
    if (!judged) return `${fmtNum(ic.ideas)} ideas; the check did not run${(ic.errors || []).length ? `: ${escapeHtml(ic.errors[0])}` : ''}.`;
    const hits = (ic.results || []).filter(r => r.verdict !== 'open');
    const dropped = ic.unverified ? ` ${fmtNum(ic.unverified)} more ${ic.unverified === 1 ? 'was' : 'were'} called covered, but the quote was not in the story, so ${ic.unverified === 1 ? 'it counts' : 'they count'} as open.` : '';
    return `${escapeHtml(ic.model || 'A model')} compared ${fmtNum(judged)} ideas with the closest stories: ${fmtNum(ic.covered || 0)} already covered and marked in the book, ${fmtNum(ic.partial || 0)} that a story answers in part, ${fmtNum(ic.open || 0)} open.${dropped}`
      + (hits.length ? `<ul class="bt-ideas">${hits.map(r => `<li><strong>${r.verdict === 'covered' ? 'Covered' : 'In part'}:</strong> ${escapeHtml(String(r.idea || '').replace(/[*_`]+/g, '').slice(0, 110))}… <span class="bt-muted">in “${escapeHtml(r.article_title || 'Untitled')}”</span></li>`).join('')}</ul>` : '');
  }

  window.BuildRecord = { hostLink, safeHref, toggleQuote, renderTimeline };
})();
