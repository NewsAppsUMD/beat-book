// ── Beat Book — App shell + wizard + library ───────────────────────────────
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);

  // ── DOM refs: shell ──────────────────────────────────────────────────────
  const appShell      = document.querySelector(".app-shell");
  const bookListEl    = $("book-list");
  const libraryGrid   = $("library-grid");
  const libraryEmpty  = $("library-empty");

  // ── DOM refs: wizard (inside #view-create) ───────────────────────────────
  const dropZone        = $("drop-zone");
  const fileInput       = $("file-input");
  const fileListEl      = $("file-list");
  const urlInput        = $("url-input");
  const uploadBtn       = $("upload-btn");
  const uploadStatus    = $("upload-status");
  const ingestStep      = $("ingest-step");
  const ingestDetail    = $("ingest-detail");

  const previewTitle    = $("preview-title");
  const previewSummary  = $("preview-summary");
  const previewExcluded = $("preview-excluded");
  const previewSources  = $("preview-sources");
  const previewRunBtn   = $("preview-run-btn");
  const previewBackBtn  = $("preview-back-btn");
  const previewIncluded = $("preview-included-count");
  const previewStatus   = $("preview-status");
  const previewProgressStep   = $("preview-progress-step");
  const previewProgressBar    = $("preview-progress-bar");
  const previewProgressDetail = $("preview-progress-detail");

  const generatingLabel   = $("generating-label");
  const generatingDetail  = $("generating-detail");
  const generatingStats   = $("generating-stats");
  const generatingElapsed = $("generating-elapsed");
  const generatingActions = $("generating-actions");
  const stepperEl         = $("stepper");
  const shimmerBar        = document.querySelector(".shimmer-bar");
  const shimmerFill       = document.querySelector(".shimmer-bar-fill");

  // ── DOM refs: search palette ─────────────────────────────────────────────
  const searchPalette = $("search-palette");
  const searchInput   = $("search-input");
  const searchResults = $("search-results");

  // ── Content type vocabulary ──────────────────────────────────────────────
  const CONTENT_TYPES = [
    { value: "article", label: "Article" }, { value: "document", label: "Document" },
    { value: "dataset", label: "Dataset" }, { value: "report", label: "Report" },
    { value: "transcript", label: "Transcript" }, { value: "press_release", label: "Press Release" },
    { value: "post", label: "Post" }, { value: "other", label: "Other" },
  ];

  // ── State ────────────────────────────────────────────────────────────────
  let selectedFiles = [];
  let previewState = [];
  let pendingSession = null;          // /process result awaiting topic selection
  let currentView = "library";
  const books = new Map();            // id → record
  let folders = [];                   // [{id, name}], by name
  const bookSockets = new Map();      // id → WebSocket
  let uiGenBookId = null;             // book whose progress the stepper is showing
  let currentBookId = null;          // book open in the reader
  const stats = { storiesRead: 0, searches: 0, topicsListed: 0 };
  let working = false;                // client-bound phases only (ingest/process)
  let pollTimer = null;
  let elapsedTimer = null, elapsedStart = null;
  const MB = 1024 * 1024;
  let maxFileMb = 25;                 // a hosted demo takes less (see demo.js)
  let demoLimits = null;
  let embedConfig = null;  // fetched from /api/embed-config
  let updateTargetBookId = null;      // book the upload wizard is adding stories to
  const updateFailures = new Map();   // id → why an update didn't go through
  const updateResults = new Map();    // id → summary of the update that just finished

  function setWorking(on) { working = on; }
  window.addEventListener("beforeunload", (e) => {
    // Only guard the synchronous client-bound phases — generation is server-side.
    if (working) { e.preventDefault(); e.returnValue = ""; }
  });

  function escapeHtml(s) {
    return String(s).replace(/[&<>"']/g, c => (
      { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  }

  // ═══════════════════════════════════════════════════════════════════════
  // VIEW ROUTER
  // ═══════════════════════════════════════════════════════════════════════
  function showView(name) {
    currentView = name;
    if (appShell) appShell.dataset.view = name;
    document.querySelectorAll(".view").forEach(v => v.classList.remove("active"));
    const target = $(`view-${name}`);
    if (target) target.classList.add("active");
    if (appShell) appShell.classList.remove("sidebar-open");
  }

  // Wizard-internal screen router (upload → preview → topic → generating).
  function switchScreen(name) {
    document.querySelectorAll("#view-create .screen").forEach(s => s.classList.remove("active"));
    const t = $(`${name}-screen`);
    if (t) t.classList.add("active");
  }

  // ═══════════════════════════════════════════════════════════════════════
  // BOOKS — store, sidebar, library
  // ═══════════════════════════════════════════════════════════════════════
  function sortedBooks() {
    return [...books.values()].sort((a, b) => (b.created_at || 0) - (a.created_at || 0));
  }

  function isUnread(b) { return b.status === "ready" && !b.opened_at; }

  function dotClass(b) {
    if (b.status === "generating" || b.status === "updating") return "generating";
    if (b.status === "queued") return "queued";
    if (b.status === "failed") return "failed";
    if (isUnread(b)) return "ready";
    return "";
  }

  async function fetchBooks() {
    try {
      const [resp, fresp] = await Promise.all([fetch("/books"), fetch("/folders")]);
      if (!resp.ok) return;
      const list = await resp.json();
      if (fresp.ok) folders = await fresp.json();
      // Replace store contents, preserving nothing stale.
      const ids = new Set();
      for (const rec of list) { books.set(rec.id, { ...books.get(rec.id), ...rec }); ids.add(rec.id); }
      for (const id of [...books.keys()]) if (!ids.has(id)) books.delete(id);
      renderSidebar();
      renderLibrary();
      renderFolderChoice();
      reconnectActive();
      maybePoll();
    } catch (e) { /* offline / transient */ }
  }

  // ── Folders and stacks ─────────────────────────────────────────────────────
  // A folder is the reporter's own grouping. A stack is automatic: two or more
  // books in one folder that were built from the same stories.
  const UNFILED = "unfiled";
  const openState = (() => {
    // Folders are open and stacks closed unless the reporter changed them.
    let saved = {};
    try { saved = JSON.parse(localStorage.getItem("beatbook.open") || "{}") || {}; } catch (e) {}
    return {
      isOpen(key, byDefault) { return key in saved ? !!saved[key] : byDefault; },
      set(key, open) { saved[key] = open; try { localStorage.setItem("beatbook.open", JSON.stringify(saved)); } catch (e) {} },
    };
  })();
  const folderKey = (id) => `f:${id || UNFILED}`;
  const stackKey = (folderId, group) => `g:${folderId || UNFILED}:${group}`;

  function organizedBooks() {
    const known = new Set(folders.map(f => f.id));
    const byFolder = new Map();
    for (const b of sortedBooks()) {
      const fid = known.has(b.folder_id) ? b.folder_id : null;
      if (!byFolder.has(fid)) byFolder.set(fid, []);
      byFolder.get(fid).push(b);
    }
    const section = (folder) => {
      const list = byFolder.get(folder ? folder.id : null) || [];
      const groups = new Map();
      for (const b of list) if (b.source_group) groups.set(b.source_group, (groups.get(b.source_group) || 0) + 1);
      const items = [], stacks = new Map();
      for (const b of list) {                       // newest first, so a stack sits where its newest build would
        if (b.source_group && groups.get(b.source_group) > 1) {
          let st = stacks.get(b.source_group);
          if (!st) { st = { stack: b.source_group, books: [] }; stacks.set(b.source_group, st); items.push(st); }
          st.books.push(b);
        } else items.push({ book: b });
      }
      return { folder, items, count: list.length };
    };
    const sections = folders.map(section);
    const loose = section(null);
    if (loose.count || !sections.length) sections.push(loose);
    return sections;
  }

  function modelLabel(m) {
    if (!m) return "";
    const c = /^claude-([a-z]+)-(\d+)-(\d+)/.exec(m);
    return c ? `${c[1][0].toUpperCase()}${c[1].slice(1)} ${c[2]}.${c[3]}` : m.replace(/^ollama\//, "");
  }
  // What distinguishes one build of the same stories from another.
  function buildLabel(b) {
    return [modelLabel(b.write_model), b.style,
            b.web_research === false ? "no web research" : (b.web_research ? "web research" : ""),
            b.custom_instructions ? "custom instructions" : ""].filter(Boolean).join(" · ");
  }
  function stackDot(list) {
    for (const cls of ["generating", "queued", "failed", "ready"]) if (list.some(b => dotClass(b) === cls)) return cls;
    return "";
  }

  function sidebarBook(b, nested) {
    const item = document.createElement("div");
    item.className = "book-item" + (nested ? " nested" : "") + (isUnread(b) ? " unread" : "") + (b.id === currentBookId ? " active" : "");
    item.dataset.id = b.id;
    item.innerHTML =
      `<span class="status-dot ${dotClass(b)}" title="${escapeHtml(b.status)}"></span>` +
      `<span class="book-title" title="${escapeHtml(nested ? buildLabel(b) : "")}">${escapeHtml(b.title || "Untitled")}</span>` +
      (b.warning ? `<span class="book-warning" title="${escapeHtml("May be damaged: " + b.warning)}">⚠</span>` : "") +
      `<button class="book-item-menu" aria-label="More actions">⋯</button>`;
    item.addEventListener("click", () => activateBook(b.id));
    item.querySelector(".book-item-menu").addEventListener("click", (e) => openBookMenu(b.id, e));
    return item;
  }

  function renderSidebar() {
    bookListEl.innerHTML = "";
    if (books.size === 0 && folders.length === 0) {
      bookListEl.innerHTML = `<div class="sidebar-empty-note">No beat books yet.</div>`;
      return;
    }
    for (const sec of organizedBooks()) {
      const fid = sec.folder ? sec.folder.id : null;
      let open = true;
      if (folders.length) {
        open = openState.isOpen(folderKey(fid), true);
        const head = document.createElement("div");
        head.className = "folder-row" + (open ? " open" : "");
        head.innerHTML =
          `<span class="twisty" aria-hidden="true"></span>` +
          `<span class="folder-name">${escapeHtml(sec.folder ? sec.folder.name : "Unfiled")}</span>` +
          `<span class="folder-count">${sec.count}</span>` +
          (sec.folder ? `<button class="book-item-menu" aria-label="Folder actions">⋯</button>` : "");
        head.setAttribute("role", "button");
        head.setAttribute("aria-expanded", String(open));
        head.addEventListener("click", () => { openState.set(folderKey(fid), !open); renderSidebar(); });
        const menu = head.querySelector(".book-item-menu");
        if (menu) menu.addEventListener("click", (e) => openFolderMenu(sec.folder.id, e));
        bookListEl.appendChild(head);
        if (open && !sec.count) {
          const note = document.createElement("div");
          note.className = "sidebar-empty-note folder-empty";
          note.textContent = "Empty. Use a book's ⋯ menu to move it here.";
          bookListEl.appendChild(note);
        }
      }
      if (!open) continue;
      for (const it of sec.items) {
        if (it.book) { bookListEl.appendChild(sidebarBook(it.book, false)); continue; }
        const key = stackKey(fid, it.stack);
        // A stack holding the open book stays open, so the reader can see where they are.
        const sOpen = openState.isOpen(key, false) || it.books.some(b => b.id === currentBookId);
        const row = document.createElement("div");
        row.className = "book-item stack-row" + (sOpen ? " open" : "") + (it.books.some(isUnread) ? " unread" : "");
        row.innerHTML =
          `<span class="twisty" aria-hidden="true"></span>` +
          `<span class="book-title">${escapeHtml(it.books[0].title || "Untitled")}</span>` +
          `<span class="stack-count" title="${it.books.length} books built from the same stories">${it.books.length}</span>` +
          `<span class="status-dot ${stackDot(it.books)}"></span>` +
          `<button class="book-item-menu" aria-label="Actions for these builds">⋯</button>`;
        row.setAttribute("role", "button");
        row.setAttribute("aria-expanded", String(sOpen));
        row.addEventListener("click", () => { openState.set(key, !sOpen); renderSidebar(); });
        row.querySelector(".book-item-menu").addEventListener("click", (e) => openStackMenu(it.books.map(b => b.id), e));
        bookListEl.appendChild(row);
        if (sOpen) for (const b of it.books) bookListEl.appendChild(sidebarBook(b, true));
      }
    }
  }

  function libraryCard(b, inStack) {
    const card = document.createElement("div");
    card.className = "library-card" + (inStack ? " in-stack" : "");
    card.dataset.id = b.id;
    const created = b.created_at ? new Date(b.created_at * 1000).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" }) : "";
    const counts = [];
    if (b.num_stories) counts.push(`${b.num_stories} ${b.num_stories === 1 ? "story" : "stories"}`);
    if (b.num_topics) counts.push(`${b.num_topics} ${b.num_topics === 1 ? "topic" : "topics"}`);
    // Once a ready book has been opened, drop the status chip — just date + details.
    const opened = b.status === "ready" && b.opened_at;
    const statusHtml = opened ? "" :
      `<span class="library-card-status ${b.status}"><span class="status-dot ${dotClass(b)}"></span>${escapeHtml(statusLabel(b))}</span>`;
    const label = inStack ? buildLabel(b) : "";
    card.innerHTML =
      `<div class="library-card-title">${escapeHtml(b.title || "Untitled")}</div>` +
      `<div class="library-card-meta">` +
        statusHtml +
        (created ? `<span>${created}</span>` : "") +
        (counts.length ? `<span>${counts.join(" · ")}</span>` : "") +
      `</div>` +
      (label ? `<div class="library-card-build">${escapeHtml(label)}</div>` : "") +
      (b.warning ? `<div class="library-card-warning" title="${escapeHtml(b.warning)}">⚠ May be damaged. Open it to see why.</div>` : "");
    card.addEventListener("click", () => activateBook(b.id));
    return card;
  }

  function renderLibrary() {
    if (books.size === 0) {
      libraryGrid.innerHTML = "";
      libraryEmpty.hidden = false;
      return;
    }
    libraryEmpty.hidden = true;
    libraryGrid.innerHTML = "";
    for (const sec of organizedBooks()) {
      const fid = sec.folder ? sec.folder.id : null;
      if (folders.length) {
        if (!sec.count) continue;                    // an empty folder shows in the sidebar only
        const h = document.createElement("h2");
        h.className = "library-section";
        h.innerHTML = `${escapeHtml(sec.folder ? sec.folder.name : "Unfiled")} <span>${sec.count}</span>`;
        libraryGrid.appendChild(h);
      }
      for (const it of sec.items) {
        if (it.book) { libraryGrid.appendChild(libraryCard(it.book, false)); continue; }
        const key = stackKey(fid, it.stack);
        const sOpen = openState.isOpen(key, false);
        const newest = it.books[0];
        const card = document.createElement("div");
        card.className = "library-card library-stack" + (sOpen ? " open" : "");
        const n = newest.num_stories;
        card.innerHTML =
          `<div class="library-card-title">${escapeHtml(newest.title || "Untitled")}</div>` +
          `<div class="library-card-meta">` +
            `<span class="library-stack-count">${it.books.length} builds</span>` +
            (n ? `<span>${n} ${n === 1 ? "story" : "stories"}</span>` : "") +
            (it.books.some(isUnread) ? `<span class="library-card-status ready"><span class="status-dot ready"></span>New</span>` : "") +
          `</div>` +
          `<div class="library-card-build">${sOpen ? "Hide the builds" : "Built from the same stories. Show them."}</div>`;
        card.setAttribute("role", "button");
        card.setAttribute("aria-expanded", String(sOpen));
        card.addEventListener("click", () => { openState.set(key, !sOpen); renderLibrary(); renderSidebar(); });
        libraryGrid.appendChild(card);
        if (sOpen) for (const b of it.books) libraryGrid.appendChild(libraryCard(b, true));
      }
    }
  }

  function statusLabel(b) {
    if (b.status === "generating") return "Generating…";
    if (b.status === "updating") return "Updating…";
    if (b.status === "queued") return "Queued";
    if (b.status === "failed") return "Failed";
    if (isUnread(b)) return "New";
    return "Ready";
  }

  // Click on a sidebar item or library card.
  function activateBook(id) {
    const b = books.get(id);
    if (!b) return;
    if (b.status === "ready") openBook(id);
    else showGeneratingFor(id);   // generating / queued / failed → show progress/error
  }

  async function openBook(id) {
    const b = books.get(id);
    if (!b || (b.status !== "ready" && b.status !== "updating") || !b.stem) return;
    currentBookId = id;
    showView("reader");
    window.Reader.open(b.stem, {
      title: b.title, id, warning: b.warning || "",
      version: b.version || 1, lastUpdate: b.last_update || null, updateError: b.update_error || "",
      updating: b.status === "updating",
      onUpdate: (kind) => beginUpdate(id, kind),
    });
    if (isUnread(b)) {
      b.opened_at = Date.now() / 1000;       // optimistic
      renderSidebar(); renderLibrary();
      try { await fetch(`/books/${id}`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ opened: true }) }); }
      catch (e) { /* best effort */ }
    } else {
      renderSidebar();
    }
  }

  function showGeneratingFor(id) {
    const b = books.get(id);
    if (!b) return;
    currentBookId = id;
    uiGenBookId = id;
    resetStats();
    showView("create");
    switchScreen("generating");
    if (b.status === "failed") {
      setGenerating("Something went wrong", b.error || "This beat book failed to generate.");
      setShimmerIndeterminate();
      showGeneratingActions(null);
    } else {
      setGenerating(b.status === "updating" ? "Updating your beat book" : "Generating your beat book", "Reattaching to progress…");
      setShimmerIndeterminate();
      showGeneratingActions(null);
    }
    connectBookWs(id);
    renderSidebar();
  }

  function setBookStatus(id, status, error) {
    const b = books.get(id);
    if (!b) return;
    b.status = status;
    if (error !== undefined) b.error = error;
    renderSidebar(); renderLibrary(); maybePoll();
  }

  function onBookReady(id, msg) {
    const b = books.get(id);
    if (!b) return;
    b.status = "ready";
    b.stem = msg.stem || b.stem;
    if (!b.opened_at) b.opened_at = null;   // keep unread until opened
    renderSidebar(); renderLibrary(); maybePoll();
    if (id === uiGenBookId && currentView === "create") {
      markAllStagesDone();
      setShimmerDeterminate(1);
      stopElapsed();
      const res = updateResults.get(id);
      setGenerating(res ? "Your beat book is updated" : "Your beat book is ready", res ? describeUpdate(res) : "");
      showGeneratingActions(id);
    }
    if (updateResults.delete(id)) fetchBooks();      // pull the new version number and update details
  }

  // ── Updating a finished book ─────────────────────────────────────────────
  function describeUpdate(res) {
    const bits = [];
    if (res.stories_added) bits.push(plural(res.stories_added, "story", "stories") + " added");
    if (res.facts_added) bits.push(plural(res.facts_added, "web fact", "web facts") + " added");
    if (res.duplicates && res.duplicates.length) bits.push(plural(res.duplicates.length, "duplicate", "duplicates") + " skipped");
    if (res.version) bits.push(`now version ${res.version}`);
    return bits.join(" · ");
  }

  function describeUpdateStart(msg) {
    if (msg.kind === "research") return "Looking for what's new on the web…";
    const dups = (msg.duplicates || []).length;
    let text = `Adding ${plural(msg.stories_added || 0, "story", "stories")}`;
    if (dups) text += `, skipping ${dups} already in the book`;
    text += ". Reading them now…";
    return text;
  }

  function onUpdateFailed(id) {
    const text = updateFailures.get(id);
    updateFailures.delete(id);
    const b = books.get(id);
    if (b) b.update_error = text || "";
    if (id === uiGenBookId && currentView === "create") {
      stopElapsed(); setShimmerIndeterminate();
      setGenerating("The update didn't go through", text || "Your beat book is unchanged.");
      showGeneratingActions(id);
    }
  }

  function showGeneratingActions(readyId) {
    if (!generatingActions) return;
    generatingActions.hidden = false;
    if (readyId) {
      generatingActions.innerHTML =
        `<button class="btn primary done-open-btn" id="gen-open-btn">Open beat book →</button>`;
      const btn = $("gen-open-btn");
      if (btn) btn.addEventListener("click", () => openBook(readyId));
    } else {
      generatingActions.innerHTML =
        `<button class="btn-link" id="generating-to-library">Working in the background — back to library</button>`;
      const btn = $("generating-to-library");
      if (btn) btn.addEventListener("click", () => showView("library"));
    }
  }

  // ── Reconnectable per-book progress socket ───────────────────────────────
  function connectBookWs(id) {
    const existing = bookSockets.get(id);
    if (existing && existing.readyState <= 1) return;   // already connected/connecting
    const proto = location.protocol === "https:" ? "wss" : "ws";
    const ws = new WebSocket(`${proto}://${location.host}/ws/books/${id}`);
    bookSockets.set(id, ws);
    ws.onmessage = (evt) => {
      let msg; try { msg = JSON.parse(evt.data); } catch (e) { return; }
      const drive = (id === uiGenBookId) && currentView === "create";
      switch (msg.type) {
        case "status":
          if (msg.status) setBookStatus(id, msg.status);
          if (drive && msg.status === "generating") { setGenerating("Generating your beat book", "Reviewing your coverage…"); setStage("review"); }
          if (drive && msg.status === "updating") { setGenerating("Updating your beat book", "Reading the book and its stories…"); setStage("review"); }
          if (msg.status === "ready" && updateFailures.has(id)) onUpdateFailed(id);
          break;
        case "queue_position":
          if (drive) setGenerating("Waiting in line", `${plural(msg.ahead, "book is", "books are")} ahead of yours. You can close this page; your book will be in the library.`);
          break;
        case "update_started":
          if (drive) { setGenerating("Updating your beat book", describeUpdateStart(msg)); setStage(msg.kind === "research" ? "research" : "review"); setShimmerIndeterminate(); }
          break;
        case "update_done":
          updateFailures.delete(id);       // an earlier warning, not a failure
          updateResults.set(id, msg);
          break;
        case "update_unchanged":
          updateFailures.delete(id);
          if (drive) { stopElapsed(); markAllStagesDone(); setShimmerDeterminate(1); setGenerating("Nothing to update", msg.text || "Your beat book is unchanged."); showGeneratingActions(id); }
          break;
        case "message":
          if (drive && msg.text) setGenerating("Agent", msg.text);
          break;
        case "tool_status":
          if (drive) {
            bumpStats(msg.tool_name, msg.story_count);
            if (msg.tool_name === "generate_beat_book") { setStage("write"); setGenerating("Writing beat book", formatToolDetail(msg)); }
            else { setGenerating("Reviewing coverage", formatToolDetail(msg)); }
          }
          break;
        case "agent_progress":
          if (drive) {
            const pct = typeof msg.pct === "number" ? Math.max(0, Math.min(100, msg.pct)) : 0;
            setGenerating(`${msg.label || "Reviewing coverage"} — ${pct}%`, "");
            setStage("review"); setShimmerDeterminate(pct / 100);
          }
          break;
        case "research_skipped":
          if (drive) markResearchSkipped();
          break;
        case "research_started":
          if (drive) { setGenerating("Researching context", "Opening the sandbox for the research agent…"); setStage("research"); setShimmerIndeterminate(); }
          break;
        case "research_tool_status":
          if (drive) setGenerating("Researching context", formatToolDetail(msg));
          break;
        case "research_progress":
          if (drive) setGenerating("Researching context", msg.detail || msg.stage || "");
          break;
        case "research_complete":
          if (drive) setGenerating("Research complete", "Handing off to citation matcher…");
          break;
        case "beat_book_markdown_saved":
          // An update saves its text after citing it, so the build's "now matching citations" would be wrong.
          if (drive && !(books.get(id) && books.get(id).status === "updating")) { stagesReached.add("write"); stagesReached.add("research"); setGenerating("Matching citations", "Embedding source passages…"); setStage("cite"); setShimmerDeterminate(0.02); }
          break;
        case "citation_progress":
          if (drive) { setGenerating("Matching citations", msg.detail || msg.stage || ""); if (typeof msg.fraction === "number") setShimmerDeterminate(msg.fraction); }
          break;
        case "beat_book":
          onBookReady(id, msg);
          break;
        case "error":
          // A failed update leaves the book ready and unchanged; the server follows this with status "ready".
          // The server tags these, so a socket that connects after the update has finished (and so first hears
          // "ready") still reads the error as the update's, not as a failed book.
          if (msg.update || (books.get(id) && books.get(id).status === "updating")) { updateFailures.set(id, msg.text || "The update didn't go through."); break; }
          setBookStatus(id, "failed", msg.text);
          if (drive) { setGenerating("Something went wrong", msg.text || "Please try again."); setShimmerIndeterminate(); showGeneratingActions(null); }
          break;
      }
    };
    ws.onclose = () => { if (bookSockets.get(id) === ws) bookSockets.delete(id); };
    ws.onerror = () => {};
  }

  function reconnectActive() {
    for (const b of books.values()) {
      if ((b.status === "generating" || b.status === "queued" || b.status === "updating") && !bookSockets.has(b.id)) {
        connectBookWs(b.id);
      }
    }
  }

  function maybePoll() {
    const anyActive = [...books.values()].some(b => b.status === "generating" || b.status === "queued" || b.status === "updating");
    if (anyActive && !pollTimer) {
      pollTimer = setInterval(() => { if (!document.hidden) fetchBooks(); }, 25000);
    } else if (!anyActive && pollTimer) {
      clearInterval(pollTimer); pollTimer = null;
    }
  }

  // ── Book item menu (rename / delete) ─────────────────────────────────────
  let bookMenuEl = null;
  function closeBookMenu() {
    if (bookMenuEl) { bookMenuEl.remove(); bookMenuEl = null; document.removeEventListener("click", closeBookMenu); }
  }
  // A small menu under the button that was clicked. actions: [label, fn, cssClass].
  function openMenu(actions, ev, anchor) {
    if (ev) ev.stopPropagation();
    const r = anchor || ev.currentTarget.getBoundingClientRect();
    closeBookMenu();
    bookMenuEl = document.createElement("div");
    bookMenuEl.className = "book-menu";
    bookMenuEl.innerHTML = actions.map((a, i) => `<button class="book-menu-item ${a[2] || ""}" data-i="${i}">${escapeHtml(a[0])}</button>`).join("");
    document.body.appendChild(bookMenuEl);
    bookMenuEl.style.top = `${Math.min(r.bottom + 4, window.innerHeight - bookMenuEl.offsetHeight - 8)}px`;
    bookMenuEl.style.left = `${Math.min(r.left, window.innerWidth - 220)}px`;
    bookMenuEl.querySelectorAll(".book-menu-item").forEach(btn => btn.addEventListener("click", (e) => {
      e.stopPropagation(); const i = +btn.dataset.i; closeBookMenu(); actions[i][1]();
    }));
    setTimeout(() => document.addEventListener("click", closeBookMenu), 0);
  }
  function openBookMenu(id, ev) {
    const b = books.get(id);
    if (!b) { ev.stopPropagation(); return; }
    const anchor = ev.currentTarget.getBoundingClientRect();
    const actions = [];
    if (b.status === "ready" || b.status === "updating") actions.push(["Open", () => openBook(id)]);
    actions.push(["Rename", () => renameBook(id)]);
    actions.push(["Move to folder…", () => openMoveMenu([id], anchor)]);
    actions.push(["Delete", () => deleteBook(id), "danger"]);
    openMenu(actions, ev);
  }
  function openStackMenu(ids, ev) {
    const anchor = ev.currentTarget.getBoundingClientRect();
    openMenu([[`Move all ${ids.length} builds…`, () => openMoveMenu(ids, anchor)]], ev);
  }
  function openFolderMenu(folderId, ev) {
    openMenu([["Rename folder", () => renameFolder(folderId)],
              ["Delete folder", () => deleteFolder(folderId), "danger"]], ev);
  }
  // Second step of "Move to folder": pick where.
  function openMoveMenu(ids, anchor) {
    const here = new Set(ids.map(id => (books.get(id) || {}).folder_id || null));
    const actions = folders.filter(f => !(here.size === 1 && here.has(f.id)))
      .map(f => [f.name, () => moveBooks(ids, f.id)]);
    if (!(here.size === 1 && here.has(null))) actions.push(["Unfiled", () => moveBooks(ids, null)]);
    actions.push(["New folder…", async () => { const f = await newFolder(); if (f) moveBooks(ids, f.id); }]);
    openMenu(actions, null, anchor);
  }

  async function folderCall(method, url, body) {
    try {
      const r = await fetch(url, { method, headers: { "Content-Type": "application/json" }, body: body ? JSON.stringify(body) : undefined });
      const data = await r.json().catch(() => ({}));
      if (!r.ok) { alert(data.error || "That didn't work."); return null; }
      return data;
    } catch (e) { alert("Couldn't reach the server."); return null; }
  }
  function sortFolders() { folders.sort((a, b) => a.name.toLowerCase().localeCompare(b.name.toLowerCase())); }
  async function newFolder() {
    const name = window.prompt("Name the new folder", "");
    if (name == null || !name.trim()) return null;
    const f = await folderCall("POST", "/folders", { name });
    if (!f) return null;
    folders.push(f); sortFolders(); renderSidebar(); renderLibrary(); renderFolderChoice();
    return f;
  }
  async function renameFolder(id) {
    const f = folders.find(x => x.id === id); if (!f) return;
    const name = window.prompt("Rename folder", f.name);
    if (name == null || !name.trim() || name.trim() === f.name) return;
    const got = await folderCall("PATCH", `/folders/${id}`, { name });
    if (!got) return;
    f.name = got.name; sortFolders(); renderSidebar(); renderLibrary(); renderFolderChoice();
  }
  async function deleteFolder(id) {
    const f = folders.find(x => x.id === id); if (!f) return;
    const n = [...books.values()].filter(b => b.folder_id === id).length;
    const what = n ? ` Its ${n === 1 ? "book goes" : `${n} books go`} back to Unfiled; nothing is deleted.` : "";
    if (!window.confirm(`Delete the folder “${f.name}”?${what}`)) return;
    if (!await folderCall("DELETE", `/folders/${id}`)) return;
    folders = folders.filter(x => x.id !== id);
    for (const b of books.values()) if (b.folder_id === id) delete b.folder_id;
    renderSidebar(); renderLibrary(); renderFolderChoice();
  }
  async function moveBooks(ids, folderId) {
    for (const id of ids) {
      const got = await folderCall("PATCH", `/books/${id}`, { folder_id: folderId });
      if (!got) break;
      const b = books.get(id);
      if (b) { if (folderId) b.folder_id = folderId; else delete b.folder_id; }
    }
    if (folderId) openState.set(folderKey(folderId), true);
    renderSidebar(); renderLibrary();
  }

  // The wizard's folder choice. Hidden until a folder exists.
  function renderFolderChoice() {
    const wrap = $("folder-choice"), sel = $("folder-select");
    if (!wrap || !sel) return;
    const keep = sel.value;
    wrap.hidden = folders.length === 0;
    sel.innerHTML = `<option value="">Choose for me</option>` +
      folders.map(f => `<option value="${escapeHtml(f.id)}">${escapeHtml(f.name)}</option>`).join("");
    if ([...sel.options].some(o => o.value === keep)) sel.value = keep;
  }

  async function renameBook(id) {
    const b = books.get(id); if (!b) return;
    const t = window.prompt("Rename beat book", b.title || "");
    if (t == null) return;
    const title = t.trim(); if (!title) return;
    b.title = title; renderSidebar(); renderLibrary();
    if (currentBookId === id) { const rt = $("reader-title"); if (rt) rt.textContent = title; }
    try { await fetch(`/books/${id}`, { method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ title }) }); } catch (e) {}
  }
  async function deleteBook(id) {
    const b = books.get(id); if (!b) return;
    if (!window.confirm(`Delete “${b.title || "Untitled"}”? This removes its files and can't be undone.`)) return;
    try {
      const r = await fetch(`/books/${id}`, { method: "DELETE" });
      if (!r.ok) { const e = await r.json().catch(() => ({})); alert(e.error || "Delete failed."); return; }
    } catch (e) { alert("Delete failed."); return; }
    const sock = bookSockets.get(id); if (sock) { try { sock.close(); } catch (e) {} bookSockets.delete(id); }
    books.delete(id);
    if (currentBookId === id) { currentBookId = null; showView("library"); }
    renderSidebar(); renderLibrary(); maybePoll();
  }

  // ═══════════════════════════════════════════════════════════════════════
  // NEW BEAT BOOK / wizard reset
  // ═══════════════════════════════════════════════════════════════════════
  function resetWizard() {
    selectedFiles = []; renderFileList();
    urlInput.value = ""; refreshUploadButton();
    uploadStatus.hidden = true; uploadBtn.disabled = true;
    previewState = []; pendingSession = null;
    const instructionsEl = $("custom-instructions-input");
    if (instructionsEl) { instructionsEl.value = ""; }
    const countEl = $("custom-instructions-count");
    if (countEl) countEl.textContent = "";
    previewSources.innerHTML = ""; previewExcluded.innerHTML = ""; previewExcluded.hidden = true;
    if (generatingActions) generatingActions.hidden = true;
    resetStats(); stopElapsed();
  }

  function newBook() {
    closeSearch();
    uiGenBookId = null; currentBookId = null;
    updateTargetBookId = null; applyUpdateMode();
    resetWizard();
    switchScreen("upload");
    showView("create");
    renderSidebar();
    uploadBtn.disabled = selectedFiles.length === 0 && !urlInput.value.trim();
  }

  // The upload and preview screens double as "add stories to an existing book".
  const uploadTitleEl = $("upload-title"), uploadSubtitleEl = $("upload-subtitle");
  const UPLOAD_TITLE = uploadTitleEl.textContent;
  let UPLOAD_SUBTITLE = uploadSubtitleEl.textContent;
  const RUN_BTN_TEXT = previewRunBtn.textContent;

  function applyUpdateMode() {
    const b = updateTargetBookId ? books.get(updateTargetBookId) : null;
    uploadTitleEl.textContent = b ? "Add stories" : UPLOAD_TITLE;
    uploadSubtitleEl.textContent = b
      ? `Add newer coverage to “${b.title || "this beat book"}”. The stories are read the same way, then worked into the book without changing anything it already says. The current version is kept.`
      : UPLOAD_SUBTITLE;
    previewRunBtn.textContent = b ? "Add to beat book" : RUN_BTN_TEXT;
    const picker = $("embed-model-selector");        // an update uses the model the book's citations were made with
    if (picker) picker.classList.toggle("update-hidden", !!b);
    if (b) previewSummary.textContent = previewSummary.textContent.replace("then run the pipeline.", "then add them to the beat book.");
  }

  function beginUpdate(id, kind) {
    if (kind === "stories") startAddStories(id);
    else if (kind === "research") refreshResearch(id);
  }

  function startAddStories(id) {
    const b = books.get(id);
    if (!b || b.status !== "ready") return;
    closeSearch();
    uiGenBookId = null; currentBookId = null;
    resetWizard();
    updateTargetBookId = id;
    applyUpdateMode();
    switchScreen("upload");
    showView("create");
    renderSidebar();
  }

  async function refreshResearch(id) {
    const b = books.get(id);
    if (!b || b.status !== "ready") return;
    if (!window.confirm("Refresh web research for this beat book?\n\nA research agent will search the web for newer facts and add the ones it can verify. Nothing already in the book changes, and the current version is kept. This uses your research provider and costs money.")) return;
    await submitUpdate(id, { kind: "research" }, "Refreshing web research");
  }

  async function submitUpdate(id, body, label) {
    resetStats(); resetStages();
    uiGenBookId = id; currentBookId = id;
    setGenerating(label, "Sending to the queue…");
    setStage("review"); setShimmerIndeterminate(); startElapsed();
    showView("create"); switchScreen("generating");
    showGeneratingActions(null);
    try {
      const resp = await fetch(`/books/${encodeURIComponent(id)}/updates`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
      const data = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        stopElapsed(); setShimmerIndeterminate();
        setGenerating("Couldn't start the update", data.error || "The server refused the update.");
        showGeneratingActions(id);
        return;
      }
      setWorking(false);
      updateTargetBookId = null; applyUpdateMode();
      await fetchBooks();                            // pulls the book's new "updating" status
      connectBookWs(id);
    } catch (err) {
      stopElapsed(); setShimmerIndeterminate();
      setGenerating("Couldn't start the update", err.message);
      showGeneratingActions(id);
    }
  }

  $("new-book-btn").addEventListener("click", newBook);
  $("library-empty-new").addEventListener("click", newBook);
  $("reader-back").addEventListener("click", () => { currentBookId = null; showView("library"); renderSidebar(); });
  $("sidebar-toggle").addEventListener("click", () => appShell.classList.toggle("sidebar-open"));
  $("sidebar-backdrop").addEventListener("click", () => appShell.classList.remove("sidebar-open"));

  // ═══════════════════════════════════════════════════════════════════════
  // SEARCH PALETTE
  // ═══════════════════════════════════════════════════════════════════════
  function openSearch() {
    searchPalette.hidden = false;
    searchInput.value = "";
    renderSearchResults("");
    setTimeout(() => searchInput.focus(), 0);
  }
  function closeSearch() { searchPalette.hidden = true; }

  function renderSearchResults(query) {
    const q = query.trim().toLowerCase();
    const matches = sortedBooks().filter(b => !q || (b.title || "").toLowerCase().includes(q));
    let html = `<div class="search-result new-row" data-new="1">` +
      `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 5v14M5 12h14"/></svg>` +
      `<span class="search-result-title">New Beat Book</span></div>`;
    if (matches.length) {
      html += `<div class="search-section-label">Beat books</div>`;
      html += matches.map(b =>
        `<div class="search-result" data-id="${b.id}">` +
        `<span class="status-dot ${dotClass(b)}"></span>` +
        `<span class="search-result-title">${escapeHtml(b.title || "Untitled")}</span></div>`).join("");
    } else if (q) {
      html += `<div class="search-empty">No beat books match “${escapeHtml(query)}”.</div>`;
    }
    searchResults.innerHTML = html;
    searchResults.querySelectorAll(".search-result").forEach(el => {
      el.addEventListener("click", () => {
        if (el.dataset.new) { newBook(); return; }
        closeSearch(); activateBook(el.dataset.id);
      });
    });
  }

  $("open-search-btn").addEventListener("click", openSearch);
  if ($("new-folder-btn")) $("new-folder-btn").addEventListener("click", () => newFolder());
  $("search-close").addEventListener("click", closeSearch);
  $("search-backdrop").addEventListener("click", closeSearch);
  searchInput.addEventListener("input", () => renderSearchResults(searchInput.value));
  document.addEventListener("keydown", (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") { e.preventDefault(); searchPalette.hidden ? openSearch() : closeSearch(); }
    else if (e.key === "Escape" && !searchPalette.hidden) closeSearch();
  });

  // ═══════════════════════════════════════════════════════════════════════
  // WIZARD: file selection
  // ═══════════════════════════════════════════════════════════════════════
  dropZone.addEventListener("dragover", (e) => { e.preventDefault(); dropZone.classList.add("drag-over"); });
  dropZone.addEventListener("dragleave", () => dropZone.classList.remove("drag-over"));
  dropZone.addEventListener("drop", (e) => { e.preventDefault(); dropZone.classList.remove("drag-over"); addFiles([...e.dataTransfer.files]); });
  dropZone.addEventListener("click", (e) => {
    if (e.target.closest("label.file-btn") || e.target.matches("input")) return;
    fileInput.click();
  });
  fileInput.addEventListener("change", () => { addFiles([...fileInput.files]); fileInput.value = ""; });
  urlInput.addEventListener("input", refreshUploadButton);

  function addFiles(files) {
    for (const f of files) {
      if (f.size > maxFileMb * MB) { alert(`${f.name} is larger than ${maxFileMb} MB. Please split or compress it before uploading.`); continue; }
      if (!selectedFiles.find(x => x.name === f.name && x.size === f.size)) selectedFiles.push(f);
    }
    renderFileList();
  }
  function removeFile(idx) { selectedFiles.splice(idx, 1); renderFileList(); }
  function renderFileList() {
    if (selectedFiles.length === 0) { fileListEl.hidden = true; }
    else {
      fileListEl.hidden = false;
      fileListEl.innerHTML = selectedFiles.map((f, i) =>
        `<div class="file-item"><span class="name">${escapeHtml(f.name)}</span><span>${(f.size / 1024).toFixed(1)} KB</span>` +
        `<button type="button" data-remove="${i}" aria-label="Remove" style="background:none;border:none;color:var(--text-faint);cursor:pointer;font-size:1.1rem;line-height:1;padding:0 0.3rem;">×</button></div>`).join("");
      fileListEl.querySelectorAll("[data-remove]").forEach(btn =>
        btn.addEventListener("click", () => removeFile(parseInt(btn.dataset.remove, 10))));
    }
    refreshUploadButton();
  }
  function refreshUploadButton() {
    const hasUrls = urlInput.value.split("\n").some(line => line.trim().length > 0);
    uploadBtn.disabled = selectedFiles.length === 0 && !hasUrls;
  }

  // ═══════════════════════════════════════════════════════════════════════
  // WIZARD: ingest
  // ═══════════════════════════════════════════════════════════════════════
  uploadBtn.addEventListener("click", async () => {
    const urls = urlInput.value.split("\n").map(l => l.trim()).filter(Boolean);
    if (selectedFiles.length === 0 && urls.length === 0) return;
    if (demoLimits) {
      const mb = selectedFiles.reduce((sum, f) => sum + f.size, 0) / MB;
      const { max_files: files, max_upload_mb: total, max_urls: links } = demoLimits;
      const problem = selectedFiles.length > files ? `This demo takes up to ${files} files at a time.`
        : mb > total ? `This demo takes up to ${total} MB at a time. These files come to ${mb.toFixed(1)} MB.`
        : urls.length > links ? `This demo takes up to ${links} links at a time.` : "";
      if (problem) { alert(problem); return; }
    }

    setWorking(true);
    uploadBtn.disabled = true;
    uploadStatus.hidden = false;
    const totalSources = selectedFiles.length + urls.length;
    ingestStep.textContent = `Reading ${totalSources} ${totalSources === 1 ? "source" : "sources"}…`;
    ingestDetail.textContent = "Extracting text, then identifying stories with an LLM.";

    const form = new FormData();
    for (const f of selectedFiles) form.append("files", f);
    if (urls.length) form.append("urls", urls.join("\n"));

    try {
      const resp = await fetch("/ingest/start", { method: "POST", body: form });
      const data = await resp.json();
      if (!resp.ok) {
        ingestStep.textContent = data.error || "Ingestion failed"; ingestDetail.textContent = "";
        uploadBtn.disabled = false; setWorking(false); return;
      }
      const es = new EventSource(`/ingest/stream/${data.job_id}`);
      es.onmessage = (evt) => {
        const msg = JSON.parse(evt.data || "{}");
        if (msg.type === "job_started") {
          ingestStep.textContent = `Reading ${msg.total_sources} ${msg.total_sources === 1 ? "source" : "sources"}…`;
          ingestDetail.textContent = "Extracting text, then identifying stories with an LLM.";
        } else if (msg.type === "source_started") { ingestStep.textContent = `Processing ${msg.source_label}`; ingestDetail.textContent = ""; }
        else if (msg.type === "source_progress") { ingestStep.textContent = `Processing ${msg.source_label}`; ingestDetail.textContent = msg.detail || "Working…"; }
        else if (msg.type === "source_done") { ingestDetail.textContent = `${msg.excluded ? "Excluded" : "Entries"}: ${msg.num_entries}`; }
        else if (msg.type === "error") { ingestStep.textContent = msg.error || "Ingestion failed"; ingestDetail.textContent = ""; es.close(); uploadBtn.disabled = false; setWorking(false); uploadStatus.hidden = true; }
        else if (msg.type === "done") { es.close(); renderPreview(msg); applyUpdateMode(); switchScreen("preview"); $("create-scroll").scrollTo({ top: 0 }); setWorking(false); uploadStatus.hidden = true; }
      };
      es.onerror = () => { ingestStep.textContent = "Ingestion connection lost."; ingestDetail.textContent = ""; es.close(); uploadBtn.disabled = false; setWorking(false); uploadStatus.hidden = true; };
    } catch (err) {
      ingestStep.textContent = `Ingestion failed: ${err.message}`; uploadBtn.disabled = false; setWorking(false); uploadStatus.hidden = true;
    }
  });

  // ═══════════════════════════════════════════════════════════════════════
  // WIZARD: preview rendering
  // ═══════════════════════════════════════════════════════════════════════
  function renderPreview(data) {
    previewState = (data.sources || []).map(src => ({
      source_label: src.source_label, kind: src.kind, excluded: src.excluded,
      skip_reason: src.skip_reason, extract_error: src.extract_error, char_count: src.char_count,
      stories: (src.stories || []).map(s => ({
        title: s.title || "", date: s.date || "", author: s.author || "", organization: s.organization || "",
        language: s.language || "", link: s.link || "", content: s.content || "", content_type: s.content_type || "article",
        metadata: s.metadata || {}, reasoning: s.reasoning || "", included: true,
      })),
    }));

    const totalItems = previewState.reduce((sum, src) => sum + src.stories.length, 0);
    const includedSources = previewState.filter(src => !src.excluded);
    previewTitle.textContent = totalItems === 1 ? "We found 1 item" : `We found ${totalItems} items`;
    previewSummary.textContent = `From ${includedSources.length} ${includedSources.length === 1 ? "source" : "sources"}. Review and tag each item, deselect anything you don't want, then run the pipeline.`;

    const excluded = previewState.filter(src => src.excluded);
    if (excluded.length === 0) { previewExcluded.hidden = true; previewExcluded.innerHTML = ""; }
    else {
      previewExcluded.hidden = false;
      previewExcluded.innerHTML = excluded.map(src => {
        const reason = src.skip_reason || "", detail = src.extract_error || "";
        const text = (reason && detail && detail !== reason) ? `${reason} — ${detail}` : (reason || detail || "Excluded.");
        return `<div class="preview-excluded-item"><span class="excluded-label">${escapeHtml(src.source_label)}</span><span>${escapeHtml(text)}</span></div>`;
      }).join("");
    }

    previewSources.innerHTML = "";
    includedSources.forEach((src) => {
      const card = document.createElement("div");
      card.className = "preview-source";
      card.dataset.srcIdx = previewState.indexOf(src);
      const header = document.createElement("div");
      header.className = "preview-source-header";
      header.innerHTML = `<span class="preview-source-label">${escapeHtml(src.source_label)}</span><span class="preview-source-meta">${src.stories.length} ${src.stories.length === 1 ? "story" : "stories"} · ${src.char_count.toLocaleString()} chars</span>`;
      card.appendChild(header);
      const list = document.createElement("div");
      list.className = "preview-stories";
      src.stories.forEach((story, storyIdx) => list.appendChild(buildStoryRow(previewState.indexOf(src), storyIdx, story)));
      card.appendChild(list);
      previewSources.appendChild(card);
    });

    refreshIncludedCount();
  }

  function buildStoryRow(srcIdx, storyIdx, story) {
    const row = document.createElement("div");
    row.className = "preview-story";
    if (!story.included) row.classList.add("excluded");

    const topRow = document.createElement("div");
    topRow.className = "preview-story-row";
    const toggleLabel = document.createElement("label");
    toggleLabel.className = "preview-story-toggle";
    const toggle = document.createElement("input");
    toggle.type = "checkbox"; toggle.checked = story.included;
    toggle.addEventListener("change", () => {
      previewState[srcIdx].stories[storyIdx].included = toggle.checked;
      row.classList.toggle("excluded", !toggle.checked); refreshIncludedCount();
    });
    toggleLabel.appendChild(toggle); toggleLabel.appendChild(document.createTextNode("Include"));
    topRow.appendChild(toggleLabel);

    const fields = document.createElement("div");
    fields.className = "preview-story-fields";
    const r1 = document.createElement("div"); r1.className = "preview-story-fields-row";
    r1.appendChild(buildField("Title", "title", story.title, "title-input", srcIdx, storyIdx));
    r1.appendChild(buildTypeSelect(srcIdx, storyIdx, story.content_type));
    fields.appendChild(r1);
    const r2 = document.createElement("div"); r2.className = "preview-story-fields-row";
    r2.appendChild(buildField("Organization", "organization", story.organization, "", srcIdx, storyIdx, "Issuing org / publication"));
    r2.appendChild(buildField("Date", "date", story.date, "", srcIdx, storyIdx, "YYYY-MM-DD"));
    r2.appendChild(buildField("Author", "author", story.author, "", srcIdx, storyIdx, "Byline / individual"));
    fields.appendChild(r2);
    const r3 = document.createElement("div"); r3.className = "preview-story-fields-row";
    r3.appendChild(buildField("Language", "language", story.language, "", srcIdx, storyIdx, "Language (detected)"));
    fields.appendChild(r3);
    topRow.appendChild(fields);
    row.appendChild(topRow);

    const content = document.createElement("div");
    content.className = "preview-story-content";
    content.textContent = story.content; content.title = "Click to expand";
    content.addEventListener("click", () => content.classList.toggle("expanded"));
    row.appendChild(content);

    const foot = document.createElement("div");
    foot.className = "preview-story-foot";
    if (story.reasoning) { const r = document.createElement("span"); r.className = "preview-reasoning"; r.textContent = story.reasoning; foot.appendChild(r); }
    const meta = story.metadata || {};
    const metaKeys = Object.keys(meta).filter(k => meta[k] !== null && meta[k] !== "");
    if (metaKeys.length > 0) {
      const metaRow = document.createElement("div"); metaRow.className = "preview-metadata-chips";
      metaKeys.forEach(k => {
        const pill = document.createElement("span"); pill.className = "metadata-chip";
        const val = Array.isArray(meta[k]) ? meta[k].join(", ") : String(meta[k]);
        pill.textContent = `${k.replace(/_/g, " ")}: ${val}`; metaRow.appendChild(pill);
      });
      foot.appendChild(metaRow);
    }
    row.appendChild(foot);
    return row;
  }

  function buildTypeSelect(srcIdx, storyIdx, currentType) {
    const sel = document.createElement("select"); sel.className = "type-select";
    CONTENT_TYPES.forEach(({ value, label }) => {
      const opt = document.createElement("option"); opt.value = value; opt.textContent = label;
      if (value === currentType) opt.selected = true; sel.appendChild(opt);
    });
    sel.addEventListener("change", () => { previewState[srcIdx].stories[storyIdx].content_type = sel.value; });
    return sel;
  }
  function buildField(_label, key, value, extraClass, srcIdx, storyIdx, placeholder) {
    const input = document.createElement("input");
    input.type = "text"; input.value = value;
    if (extraClass) input.classList.add(extraClass);
    if (placeholder) input.placeholder = placeholder;
    input.addEventListener("input", () => { previewState[srcIdx].stories[storyIdx][key] = input.value; });
    return input;
  }
  function refreshIncludedCount() {
    const total = previewState.reduce((sum, src) => sum + src.stories.filter(s => s.included).length, 0);
    previewIncluded.textContent = total === 0 ? "Nothing selected" : `${total} ${total === 1 ? "item" : "items"} selected`;
    previewRunBtn.disabled = total === 0;
  }
  previewBackBtn.addEventListener("click", () => { switchScreen("upload"); uploadBtn.disabled = selectedFiles.length === 0 && !urlInput.value.trim(); });

  // ═══════════════════════════════════════════════════════════════════════
  // WIZARD: pipeline (/process)
  // ═══════════════════════════════════════════════════════════════════════
  const STEP_LABELS = { waiting: "Waiting for your turn", embedding: "Generating embeddings", reducing: "Reducing dimensions", clustering: "Clustering stories", labeling: "Labeling topics" };
  const STEP_WEIGHTS = { embedding: 0.30, reducing: 0.10, clustering: 0.10, labeling: 0.50 };
  const STEP_ORDER = ["embedding", "reducing", "clustering", "labeling"];
  function calcOverall(step, fraction) {
    if (!STEP_ORDER.includes(step)) return 0;
    let total = 0;
    for (const s of STEP_ORDER) { if (s === step) { total += STEP_WEIGHTS[s] * fraction; break; } total += STEP_WEIGHTS[s]; }
    return Math.min(total, 1);
  }

  previewRunBtn.addEventListener("click", async () => {
    const stories = [];
    for (const src of previewState) for (const s of src.stories) {
      if (!s.included) continue;
      stories.push({ title: s.title, content: s.content, date: s.date, author: s.author, organization: s.organization, language: s.language || "", link: s.link, content_type: s.content_type || "article", metadata: s.metadata || {} });
    }
    if (stories.length === 0) return;

    if (updateTargetBookId) {                       // adding to an existing book: no topics to pick, no new pipeline
      await submitUpdate(updateTargetBookId, { kind: "stories", stories }, "Updating your beat book");
      return;
    }

    setWorking(true);
    previewRunBtn.disabled = true; previewBackBtn.disabled = true;
    previewStatus.hidden = false; previewProgressStep.textContent = "Preparing…";
    previewProgressBar.style.width = "0%"; previewProgressDetail.textContent = "";

    try {
      const embedModelSel = $("embed-model-select");
      const embedModel = (embedConfig && embedModelSel && embedModelSel.value) ? embedModelSel.value : null;
      const processBody = { stories };
      if (embedModel) processBody.embed_model = embedModel;
      const resp = await fetch("/process", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(processBody) });
      if (!resp.ok) { const err = await resp.json().catch(() => ({})); previewProgressStep.textContent = err.error || "Pipeline failed"; previewRunBtn.disabled = false; previewBackBtn.disabled = false; setWorking(false); return; }

      const reader = resp.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split("\n"); buffer = lines.pop();
        for (const line of lines) {
          if (!line.startsWith("data: ")) continue;
          const msg = JSON.parse(line.slice(6));
          if (msg.type === "progress") {
            previewProgressStep.textContent = STEP_LABELS[msg.step] || msg.step;
            previewProgressDetail.textContent = msg.detail || "";
            previewProgressBar.style.width = `${Math.round(calcOverall(msg.step, msg.fraction) * 100)}%`;
          } else if (msg.type === "done") {
            previewProgressStep.textContent = "Done."; previewProgressBar.style.width = "100%";
            previewProgressDetail.textContent = `${msg.num_stories} stories · ${msg.num_topics} topics`;
            setTimeout(() => startTopicSelect(msg), 400);
          } else if (msg.type === "error") {
            setWorking(false); previewProgressStep.textContent = "Pipeline failed";
            previewProgressDetail.textContent = msg.error || ""; previewProgressBar.style.width = "0%";
            previewRunBtn.disabled = false; previewBackBtn.disabled = false;
          }
        }
      }
    } catch (err) {
      setWorking(false); previewProgressStep.textContent = `Pipeline failed: ${err.message}`;
      previewRunBtn.disabled = false; previewBackBtn.disabled = false;
    }
  });

  // ═══════════════════════════════════════════════════════════════════════
  // WIZARD: topic select → enqueue generation
  // ═══════════════════════════════════════════════════════════════════════
  function startTopicSelect(uploadData) {
    pendingSession = uploadData;
    const list = $("topic-list");
    list.innerHTML = "";
    const topics = uploadData.broad_topics || {};
    Object.entries(topics).sort((a, b) => b[1] - a[1]).forEach(([label, count]) => {
      const item = document.createElement("label");
      item.className = "topic-item selected";
      item.innerHTML = `<input type="checkbox" checked value="${escapeHtml(label)}"><span class="topic-item-label">${escapeHtml(label)}</span><span class="topic-item-count">${count} ${count === 1 ? "story" : "stories"}</span>`;
      item.querySelector("input").addEventListener("change", updateTopicBtn);
      item.addEventListener("change", () => item.classList.toggle("selected", item.querySelector("input").checked));
      list.appendChild(item);
    });
    updateTopicBtn();
    renderEgressPlan();
    switchScreen("topic");
    $("create-scroll").scrollTo({ top: 0 });
  }

  // Web research on/off: the viewer's last choice is remembered in this
  // browser, and the egress table follows it.
  // The reporter's own direction for the book. The server enforces the same limit.
  const instructionsInput = $("custom-instructions-input");
  const instructionsCount = $("custom-instructions-count");
  function showInstructionsCount() {
    if (!instructionsInput || !instructionsCount) return;
    const left = instructionsInput.maxLength - instructionsInput.value.length;
    instructionsCount.textContent = left <= 300 ? `${left.toLocaleString()} characters left.` : "";
  }
  if (instructionsInput) instructionsInput.addEventListener("input", showInstructionsCount);

  const researchToggle = $("web-research-toggle");
  function webResearchOn() { return !researchToggle || researchToggle.checked; }
  if (researchToggle) {
    try {
      const saved = localStorage.getItem("beatbook.webResearch");
      if (saved !== null) researchToggle.checked = saved === "on";
    } catch (e) { /* storage unavailable: keep the default */ }
    researchToggle.addEventListener("change", () => {
      try { localStorage.setItem("beatbook.webResearch", researchToggle.checked ? "on" : "off"); } catch (e) {}
      renderEgressPlan();
    });
  }

  // Show, from the server's current configuration, what each stage sends off
  // this machine and where — before the reporter commits to generating.
  async function renderEgressPlan() {
    const box = $("egress-plan");
    if (!box) return;
    let plan;
    try {
      const r = await fetch(`/api/egress-plan?web_research=${webResearchOn()}`);
      if (!r.ok) throw new Error();
      plan = await r.json();
    } catch (e) { box.hidden = true; return; }
    const hosts = plan.full_text_leaves_machine_to || [];
    const here = plan.hosted ? "This demo's server" : "This machine";
    $("egress-plan-summary").textContent = hosts.length
      ? `Where your material goes: story text is sent to ${hosts.join(", ")}`
      : "Where your material goes: story text stays on this machine";
    $("egress-plan-lede").textContent = plan.hosted
      ? "This demo runs on a server, which keeps your stories and books until they are deleted. The upload steps have already run."
      : "Each step below uses the providers set in the server's .env file. The upload steps have already run.";
    const rows = (plan.rows || []).map(r => {
      const where = r.to && r.to.local ? `<span class="mf-local">${here}</span>` : escapeHtml(`${r.to.service} · ${r.to.host}`);
      const done = r.phase === "ingest" || r.phase === "analyze";
      return `<tr class="${done ? "egress-phase-done" : ""}"><td>${escapeHtml(r.stage)}${done ? " (done)" : ""}</td><td>${escapeHtml(r.sends)}</td><td>${where}</td></tr>`;
    }).join("");
    $("egress-plan-table").innerHTML = `<table class="mf-table"><thead><tr><th>Step</th><th>What is sent</th><th>Where</th></tr></thead><tbody>${rows}</tbody></table>`;
    box.hidden = false;
  }

  function updateTopicBtn() {
    const checked = document.querySelectorAll("#topic-list input:checked").length;
    const btn = $("topic-generate-btn");
    btn.disabled = checked === 0;
    btn.textContent = checked === 0 ? "Select at least one topic" : "Generate beat book";
  }

  $("topic-select-all").addEventListener("click", () => { document.querySelectorAll("#topic-list input").forEach(cb => { cb.checked = true; cb.closest(".topic-item").classList.add("selected"); }); updateTopicBtn(); });
  $("topic-deselect-all").addEventListener("click", () => { document.querySelectorAll("#topic-list input").forEach(cb => { cb.checked = false; cb.closest(".topic-item").classList.remove("selected"); }); updateTopicBtn(); });

  document.querySelectorAll(".style-option").forEach(label => {
    label.addEventListener("click", () => {
      // Scope selection to the sibling group so the style and length
      // selectors highlight independently.
      const group = label.closest(".style-options") || document;
      group.querySelectorAll(".style-option").forEach(l => l.classList.remove("selected"));
      label.classList.add("selected");
    });
  });

  $("topic-generate-btn").addEventListener("click", async () => {
    const selected = [...document.querySelectorAll("#topic-list input:checked")].map(cb => cb.value);
    if (!pendingSession || selected.length === 0) return;

    // Prepare the generating screen optimistically.
    resetStats(); resetStages();
    setGenerating("Generating your beat book", "Sending to the queue…");
    setStage("review"); setShimmerIndeterminate(); startElapsed();
    switchScreen("generating");
    showGeneratingActions(null);

    try {
      const styleRadio = document.querySelector('input[name="style"]:checked');
      const style = styleRadio ? styleRadio.value : "narrative";
      const lengthRadio = document.querySelector('input[name="length"]:checked');
      const length = lengthRadio ? lengthRadio.value : "standard";
      const resp = await fetch("/books", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ session_id: pendingSession.session_id, selected_topics: selected, style, length, web_research: webResearchOn(), custom_instructions: instructionsInput ? instructionsInput.value.trim() : "", ...($("folder-select") && $("folder-select").value ? { folder_id: $("folder-select").value } : {}) }) });
      const data = await resp.json();
      if (!resp.ok) { setGenerating("Couldn't start", data.error || "Failed to enqueue generation."); setShimmerIndeterminate(); return; }
      setWorking(false);                          // generation is server-side now
      uiGenBookId = data.book_id;
      currentBookId = data.book_id;
      await fetchBooks();                          // pull the new provisional record
      connectBookWs(data.book_id);                 // (fetchBooks also reconnects, but be explicit)
    } catch (err) {
      setGenerating("Couldn't start", err.message); setShimmerIndeterminate();
    }
  });

  // ═══════════════════════════════════════════════════════════════════════
  // Generating screen helpers
  // ═══════════════════════════════════════════════════════════════════════
  function plural(n, single, multi) { return `${n} ${n === 1 ? single : multi}`; }
  function resetStats() { stats.storiesRead = 0; stats.searches = 0; stats.topicsListed = 0; renderStatsChips(); }
  function renderStatsChips() {
    if (!generatingStats) return;
    const parts = [];
    if (stats.storiesRead) parts.push(plural(stats.storiesRead, "story", "stories") + " read");
    if (stats.searches) parts.push(plural(stats.searches, "search", "searches") + " run");
    if (stats.topicsListed) parts.push(plural(stats.topicsListed, "topic", "topics") + " explored");
    generatingStats.innerHTML = parts.map(p => `<span class="chip">${p}</span>`).join("");
  }
  function bumpStats(toolName, storyCount) {
    if (toolName === "read_story" || toolName === "read_stories_in_topic") stats.storiesRead += storyCount || 0;
    else if (toolName === "search_stories") stats.searches++;
    else if (toolName === "list_stories_in_topic") stats.topicsListed++;
    renderStatsChips();
  }
  function setGenerating(label, detail) { if (label) generatingLabel.textContent = label; generatingDetail.textContent = detail || ""; }
  function formatToolDetail(msg) { return msg.detail ? `${msg.tool} — ${msg.detail}` : (msg.tool || ""); }

  function startElapsed() { if (elapsedTimer) return; elapsedStart = Date.now(); updateElapsed(); elapsedTimer = setInterval(updateElapsed, 1000); }
  function stopElapsed() { if (elapsedTimer) { clearInterval(elapsedTimer); elapsedTimer = null; } }
  function updateElapsed() {
    if (!generatingElapsed || !elapsedStart) return;
    const secs = Math.floor((Date.now() - elapsedStart) / 1000);
    generatingElapsed.textContent = `${Math.floor(secs / 60)}:${(secs % 60).toString().padStart(2, "0")}`;
  }

  const STAGE_ORDER = ["review", "write", "research", "cite"];
  const stagesReached = new Set();
  function setStage(stage) {
    if (!stepperEl) return;
    stagesReached.add(stage);
    stepperEl.querySelectorAll(".step").forEach(el => {
      const s = el.getAttribute("data-step");
      el.classList.remove("active", "done");
      if (stagesReached.has(s) && s !== stage) el.classList.add("done");
      else if (s === stage) el.classList.add("active");
    });
  }
  function markAllStagesDone() { if (stepperEl) stepperEl.querySelectorAll(".step").forEach(el => { el.classList.remove("active"); el.classList.add("done"); }); }
  const RESEARCH_SUB = "Browsing the web for additional reporting context";
  function markResearchSkipped() {
    const el = stepperEl && stepperEl.querySelector('.step[data-step="research"]');
    if (el) el.classList.add("skipped");
    const sub = $("research-step-sub");
    if (sub) sub.textContent = "Turned off for this book";
  }
  function resetStages() {
    stagesReached.clear();
    const el = stepperEl && stepperEl.querySelector('.step[data-step="research"]');
    if (el) el.classList.remove("skipped");
    const sub = $("research-step-sub");
    if (sub) sub.textContent = RESEARCH_SUB;
  }
  function setShimmerDeterminate(fraction) { if (shimmerBar && shimmerFill) { shimmerBar.classList.add("determinate"); shimmerFill.style.width = `${Math.min(Math.max(fraction, 0), 1) * 100}%`; } }
  function setShimmerIndeterminate() { if (shimmerBar && shimmerFill) { shimmerBar.classList.remove("determinate"); shimmerFill.style.width = ""; } }

  // ═══════════════════════════════════════════════════════════════════════
  // Boot
  // ═══════════════════════════════════════════════════════════════════════
  // An open tab keeps running the scripts it loaded. When the app has been
  // updated since, say so, instead of rendering new books with old code.
  let loadedVersion = null;
  async function checkVersion() {
    try {
      const v = (await (await fetch("/api/version", { cache: "no-store" })).json()).frontend;
      if (loadedVersion === null) { loadedVersion = v; return; }
      if (v !== loadedVersion && !document.getElementById("update-banner")) {
        const bar = document.createElement("div");
        bar.id = "update-banner";
        bar.className = "update-banner";
        bar.innerHTML = 'Beat Book has been updated. <button type="button" class="btn-link">Reload to use the new version</button>';
        bar.querySelector("button").addEventListener("click", () => location.reload());
        document.body.prepend(bar);
      }
    } catch (e) { /* offline or server restarting: try again on next focus */ }
  }
  checkVersion();
  window.addEventListener("focus", () => { fetchBooks(); checkVersion(); });
  document.addEventListener("visibilitychange", () => { if (!document.hidden) { fetchBooks(); checkVersion(); } });

  // Fetch embedding provider config (shows model selector when Ollama is active)
  fetch("/api/embed-config").then(r => r.json()).then(cfg => {
    embedConfig = cfg;
    const selector = $("embed-model-selector");
    const select = $("embed-model-select");
    select.innerHTML = "";
    if (cfg.provider === "openai") {
      // OpenAI has no model choice in this app — show it as a fixed,
      // non-selectable value rather than hiding the field entirely.
      const opt = document.createElement("option");
      opt.value = (cfg.models && cfg.models[0] && cfg.models[0].name) || cfg.default_model || "";
      opt.textContent = "OpenAI";
      opt.selected = true;
      select.appendChild(opt);
      select.disabled = true;
      selector.hidden = false;
    } else if (cfg.models && cfg.models.length > 1) {
      // Ollama with multiple pulled models — a real choice to make.
      for (const m of cfg.models) {
        const opt = document.createElement("option");
        opt.value = m.name;
        opt.textContent = m.name;
        if (m.name === cfg.default_model) opt.selected = true;
        select.appendChild(opt);
      }
      select.disabled = false;
      selector.hidden = false;
    } else if (cfg.models && cfg.models.length === 1) {
      // Ollama with exactly one pulled model — nothing to choose, but show
      // it as a fixed value rather than leaving the selector empty.
      const opt = document.createElement("option");
      opt.value = cfg.models[0].name;
      opt.textContent = cfg.models[0].name;
      opt.selected = true;
      select.appendChild(opt);
      select.disabled = true;
      selector.hidden = false;
    }
  }).catch(() => {});

  window.BeatBookDemo.ready.then(c => {
    if (!c.demo) return;
    demoLimits = c.limits;
    maxFileMb = c.limits.max_file_mb;
    UPLOAD_SUBTITLE = UPLOAD_SUBTITLE.replace("25 MB", `${maxFileMb} MB`);
    applyUpdateMode();
  });

  showView("library");
  fetchBooks().then(() => {
    // Deep-link / refresh-restore: #/book/<id> opens that book.
    const m = location.hash.match(/^#\/book\/([^/]+)$/);
    if (m && books.has(m[1])) activateBook(m[1]);
  });
})();
