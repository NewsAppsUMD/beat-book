// demo.js — what the page adds when the server is a hosted demo: the invite
// screen, the visitor's own Anthropic key, the limits, and when their books
// will be deleted. On a local install it only adds a header to requests.
//
// The key is kept in sessionStorage: this tab, until it is closed. It is sent
// with the requests that use a model and nothing else.
(() => {
  const KEY = "beatbook.anthropicKey";
  const plainFetch = window.fetch.bind(window);
  const getKey = () => { try { return sessionStorage.getItem(KEY) || ""; } catch (e) { return memoryKey; } };
  let memoryKey = "";                  // when the browser blocks sessionStorage
  function setKey(value) {
    memoryKey = value;
    try { value ? sessionStorage.setItem(KEY, value) : sessionStorage.removeItem(KEY); } catch (e) {}
    renderPanel();
  }
  let config = { demo: false };

  function send(url, opts, key) {
    const headers = new Headers(opts.headers || {});
    headers.set("X-Beatbook", "1");
    if (key) headers.set("X-Anthropic-Key", key);
    return plainFetch(url, { ...opts, headers });
  }

  // Every request the app makes to its own server goes through here. One the
  // server refuses for want of a key is sent again once the visitor gives one.
  window.fetch = async (url, opts = {}) => {
    if (typeof url !== "string" || !url.startsWith("/") || url.startsWith("//")) return plainFetch(url, opts);
    const usesKey = config.demo && (opts.method || "GET").toUpperCase() === "POST";
    let resp = await send(url, opts, usesKey ? getKey() : "");
    if (!config.demo || resp.status !== 401) return resp;
    const why = await resp.clone().json().catch(() => ({}));
    if (why.code === "gate") openGate("Your workspace has expired or was deleted. Enter the invite code to start again.");
    else if (why.code === "key" && usesKey) {
      const key = await openKey(getKey() ? why.error : "");
      if (key) resp = await send(url, opts, key);
    }
    return resp;
  };

  // ── Dialogs ───────────────────────────────────────────────────────────────
  const KEY_FIELD = `
    <label for="demo-key">Your Anthropic API key</label>
    <input id="demo-key" type="password" autocomplete="off" spellcheck="false" placeholder="sk-ant-…" required
      aria-describedby="demo-key-help">
    <p class="demo-help" id="demo-key-help">Claude's work on your books is billed to this key. It stays in this browser tab
      and in the server's memory while a book is being made; it is never saved. Consider making a separate key with a
      spending limit, and deleting it when you're done.
      <a href="https://console.anthropic.com/settings/keys" target="_blank" rel="noopener">Get a key</a></p>`;

  function dialog(id, title, body, button) {
    document.getElementById(id)?.remove();
    const wrap = document.createElement("div");
    wrap.id = id;
    wrap.className = "demo-overlay";
    wrap.innerHTML = `<form class="demo-dialog" role="dialog" aria-modal="true" aria-labelledby="${id}-title">
      <h1 id="${id}-title">${title}</h1>${body}
      <p class="demo-error" role="alert" hidden></p>
      <div class="demo-actions"><button type="submit" class="btn primary">${button}</button></div></form>`;
    document.body.appendChild(wrap);
    const form = wrap.querySelector("form"), error = wrap.querySelector(".demo-error");
    form.querySelector("input")?.focus();
    return {
      wrap, form,
      fail(text) { error.textContent = text; error.hidden = !text; },
      busy(on) { form.querySelector("[type=submit]").disabled = on; },
    };
  }

  async function post(url, body, key) {
    try {
      const r = await send(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) }, key);
      const data = await r.json().catch(() => ({}));
      return r.ok ? "" : (data.error || "That didn't work. Try again.");
    } catch (e) { return "Couldn't reach the server. Try again."; }
  }

  function openGate(note) {
    if (document.getElementById("demo-gate")) return;
    const l = config.limits;
    const d = dialog("demo-gate", "Beat Book demo", `
      <p>Turn a set of news stories into a reporting guide for a beat, with every claim linked to its source.</p>
      <p class="demo-note" ${note ? "" : "hidden"}></p>
      <label for="demo-code">Invite code</label>
      <input id="demo-code" autocomplete="off" spellcheck="false" required>
      ${KEY_FIELD}
      <h2>Before you upload</h2>
      <ul>
        <li>Up to ${l.max_files} files of ${l.max_file_mb} MB (${l.max_upload_mb} MB in all) or ${l.max_urls} links at a time,
          ${l.max_stories} stories to a book, and ${l.max_books} books.</li>
        <li>Your stories and books are stored on this demo's server, and deleted after ${l.workspace_days} days without a visit.
          You can delete them sooner.</li>
        <li>Story text is sent to Anthropic under your key, and to this demo's embedding provider under the demo's own account.
          Don't upload confidential material.</li>
      </ul>`, "Start");
    d.wrap.querySelector(".demo-note").textContent = note || "";
    d.form.addEventListener("submit", async (e) => {
      e.preventDefault();
      d.fail(""); d.busy(true);
      const key = d.form.querySelector("#demo-key").value.trim();
      const problem = await post("/api/enter", { code: d.form.querySelector("#demo-code").value })
        || await post("/api/check-key", {}, key);
      d.busy(false);
      if (problem) return d.fail(problem);
      setKey(key);
      location.reload();
    });
  }

  let keyAsked = null;                 // one dialog however many requests are waiting for it
  function openKey(note) {
    if (keyAsked) return keyAsked;
    keyAsked = new Promise((resolve) => {
      const d = dialog("demo-key-dialog", "Your Anthropic key", KEY_FIELD, "Use this key");
      d.fail(note || "");
      const finish = (key) => { document.removeEventListener("keydown", onEsc); d.wrap.remove(); keyAsked = null; resolve(key); };
      const onEsc = (e) => { if (e.key === "Escape") finish(""); };
      document.addEventListener("keydown", onEsc);
      const cancel = document.createElement("button");
      cancel.type = "button"; cancel.className = "btn"; cancel.textContent = "Cancel";
      cancel.addEventListener("click", () => finish(""));
      d.form.querySelector(".demo-actions").prepend(cancel);
      d.form.addEventListener("submit", async (e) => {
        e.preventDefault();
        d.fail(""); d.busy(true);
        const key = d.form.querySelector("#demo-key").value.trim();
        const problem = await post("/api/check-key", {}, key);
        d.busy(false);
        if (problem) return d.fail(problem);
        setKey(key);
        finish(key);
      });
    });
    return keyAsked;
  }

  // ── The sidebar's note ────────────────────────────────────────────────────
  function renderPanel() {
    const sidebar = document.getElementById("sidebar");
    if (!config.demo || !config.entered || !sidebar) return;
    let panel = document.getElementById("demo-panel");
    if (!panel) {
      panel = document.createElement("div");
      panel.id = "demo-panel";
      panel.className = "demo-panel";
      sidebar.appendChild(panel);
    }
    const day = new Date(config.expires_at * 1000).toLocaleDateString(undefined, { month: "long", day: "numeric" });
    panel.innerHTML = `
      <p>Your books are kept until <strong>${day}</strong>, or longer if you come back before then. Download any you want to keep.</p>
      <button type="button" class="btn-link" data-do="key">${getKey() ? "Change your key" : "Add your Anthropic key"}</button>
      ${getKey() ? '<button type="button" class="btn-link" data-do="forget">Forget your key</button>' : ""}
      <button type="button" class="btn-link" data-do="delete">Delete everything now</button>`;
    panel.querySelector('[data-do="key"]').addEventListener("click", () => openKey(""));
    panel.querySelector('[data-do="forget"]')?.addEventListener("click", () => setKey(""));
    panel.querySelector('[data-do="delete"]').addEventListener("click", async () => {
      if (!window.confirm("Delete all your books and stories from this server?\n\nThis can't be undone.")) return;
      const r = await send("/api/workspace", { method: "DELETE" }).catch(() => null);
      if (!r || !r.ok) { alert(((r && await r.json().catch(() => ({}))) || {}).error || "Couldn't delete them. Try again."); return; }
      setKey("");
      location.reload();
    });
  }

  window.BeatBookDemo = {
    ready: plainFetch("/api/demo-config", { cache: "no-store" }).then(r => r.json()).then((c) => {
      config = c;
      if (config.demo) {
        document.body.classList.add("demo");
        config.entered ? renderPanel() : openGate("");
      }
      return config;
    }).catch(() => config),
  };
})();
