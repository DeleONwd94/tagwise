// Seletor de pastas: janela do Windows (via servidor local) ou navegador interno.
window.T = (s, ...a) => ((window.T_DICT || {})[s] || s).replace(/\{(\d)\}/g, (m, i) => a[i]);
(function () {
  function toast(msg) {
    let t = document.getElementById("toast");
    if (!t) { t = document.createElement("div"); t.id = "toast"; t.className = "toast"; document.body.appendChild(t); }
    t.textContent = msg; t.classList.add("show");
    clearTimeout(t._h); t._h = setTimeout(() => t.classList.remove("show"), 2600);
  }
  window.mloToast = toast;

  // ---------- navegador interno de pastas ----------
  let onPick = null, current = "";
  function modal() { return document.getElementById("dir-modal"); }
  async function load(path) {
    const r = await fetch("/api/dirs?path=" + encodeURIComponent(path || ""));
    const d = await r.json();
    if (d.error) { toast(d.error); return; }
    current = d.path;
    document.getElementById("dm-crumb").textContent = d.path || (window.TAGWISE_SERVER ? T("Pastas permitidas") : T("Este computador"));
    document.getElementById("dm-choose").disabled = !d.path;
    const chips = document.getElementById("dm-chips");
    chips.innerHTML = "";
    d.shortcuts.forEach(s => {
      const b = document.createElement("button"); b.className = "chip"; b.type = "button";
      b.textContent = s.name; b.onclick = () => load(s.path); chips.appendChild(b);
    });
    const pc = document.createElement("button"); pc.className = "chip"; pc.type = "button";
    pc.textContent = window.TAGWISE_SERVER ? "🗂️ " + T("Pastas permitidas") : T("💻 Unidades"); pc.onclick = () => load(""); chips.appendChild(pc);
    const list = document.getElementById("dm-list");
    list.innerHTML = "";
    if (d.parent !== null) {
      const up = document.createElement("div"); up.className = "dir";
      up.innerHTML = "⬆️ <span>" + T(".. (voltar)") + "</span>"; up.onclick = () => load(d.parent); list.appendChild(up);
    }
    if (!d.dirs.length) list.insertAdjacentHTML("beforeend", '<p class="muted" style="padding:10px 12px">' + T("Nenhuma subpasta.") + '</p>');
    d.dirs.forEach(x => {
      const el = document.createElement("div"); el.className = "dir";
      el.innerHTML = "📁 <span></span>"; el.querySelector("span").textContent = x.name;
      el.onclick = () => load(x.path); list.appendChild(el);
    });
  }
  function openBrowser(cb, start) {
    onPick = cb; modal().classList.add("open"); load(start || "");
  }
  window.mloCloseDirs = () => modal().classList.remove("open");
  window.mloChooseDir = () => { if (current && onPick) onPick(current); window.mloCloseDirs(); };

  // ---------- janela nativa ----------
  async function pickFolder(cb, btn) {
    if (window.TAGWISE_SERVER) return openBrowser(cb);  // no servidor a janela do Windows não existe
    const old = btn ? btn.innerHTML : "";
    if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spin"></span> ' + T("Aguardando a janela..."); }
    try {
      const r = await fetch("/api/pick-folder", { method: "POST" });
      const d = await r.json();
      if (d.error) throw new Error(d.error);
      if (d.path) cb(d.path);
    } catch (e) {
      toast(T("Abrindo o navegador de pastas do app"));
      openBrowser(cb);
    } finally {
      if (btn) { btn.disabled = false; btn.innerHTML = old; }
    }
  }
  window.mloPick = pickFolder;
  window.mloBrowse = openBrowser;

  // ---------- lista de pastas de origem (tela inicial) ----------
  window.mloFolders = function (rootId) {
    const root = document.getElementById(rootId);
    const ta = root.querySelector("textarea");
    const list = root.querySelector(".folders");
    const empty = root.querySelector(".empty-drop");
    const submit = root.querySelector("button[type=submit]");
    function items() { return ta.value.split(/\r?\n/).map(s => s.trim()).filter(Boolean); }
    function render() {
      const it = items();
      list.innerHTML = "";
      it.forEach((p, i) => {
        const el = document.createElement("div"); el.className = "folder";
        el.innerHTML = '📁 <span class="p"></span><button type="button" title="' + T("Remover") + '">×</button>';
        el.querySelector(".p").textContent = p; el.querySelector(".p").title = p;
        el.querySelector("button").onclick = () => { const a = items(); a.splice(i, 1); ta.value = a.join("\n"); render(); };
        list.appendChild(el);
      });
      empty.style.display = it.length ? "none" : "block";
      submit.disabled = !it.length;
    }
    function add(p) {
      const a = items();
      if (!a.includes(p)) a.push(p);
      ta.value = a.join("\n"); render();
    }
    root.querySelector("[data-pick]").onclick = e => pickFolder(add, e.currentTarget);
    const nav = root.querySelector("[data-browse]");  // não existe no modo servidor
    if (nav) nav.onclick = () => openBrowser(add);
    const manual = root.querySelector("[data-manual]");
    root.querySelector("[data-add]").onclick = () => { if (manual.value.trim()) { add(manual.value.trim().replace(/^"|"$/g, "")); manual.value = ""; } };
    manual.addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); root.querySelector("[data-add]").click(); } });
    render();
  };

  // campo único de pasta (destino)
  window.mloPickInto = function (inputId, btn, browse) {
    const inp = document.getElementById(inputId);
    const set = p => { inp.value = p; inp.dispatchEvent(new Event("change")); };
    if (browse) openBrowser(set, inp.value); else pickFolder(set, btn);
  };

  window.mloOpen = async function (path) {
    const fd = new FormData(); fd.append("path", path);
    const r = await fetch("/api/open", { method: "POST", body: fd });
    if (!r.ok) toast(T("Não foi possível abrir a pasta"));
  };

  // player fixo embaixo: tocar/pausar, barra de progresso para avançar, ±10 s e volume
  const $ = id => document.getElementById(id);
  const audio = new Audio();
  let playBtn = null, dragging = false;
  const fmt = t => !isFinite(t) ? "0:00" : Math.floor(t / 60) + ":" + String(Math.floor(t % 60)).padStart(2, "0");
  const paint = el => el.style.setProperty("--p", (el.value / el.max * 100) + "%");
  const resetBtn = () => {
    if (playBtn && playBtn.isConnected) { playBtn.textContent = playBtn.dataset.label; playBtn.classList.remove("playing"); }
  };
  const syncBtns = () => {
    const on = !audio.paused;
    $("dk-play").textContent = on ? "❚❚" : "▶";
    if (playBtn) {
      playBtn.textContent = on ? "❚❚" + (playBtn.dataset.label.length > 2 ? T(" Pausar") : "") : playBtn.dataset.label;
      playBtn.classList.toggle("playing", on);
    }
  };
  window.mloPlay = function (btn, src) {
    const full = new URL(src, location.href).href;
    if (audio.src === full) { audio.paused ? audio.play() : audio.pause(); return; }
    resetBtn();
    playBtn = btn;
    btn.dataset.label = btn.dataset.label || btn.textContent;
    audio.src = full;
    $("dk-title").textContent = btn.dataset.title || T("Áudio");
    $("dk-src").textContent = btn.dataset.sub || "";
    $("dk-cur").textContent = $("dk-dur").textContent = "0:00";
    $("dk-seek").value = 0; paint($("dk-seek"));
    document.body.classList.add("has-deck");
    audio.play().catch(() => toast(T("Não foi possível tocar este áudio")));
  };
  if ($("deck")) {
    const seek = $("dk-seek"), vol = $("dk-vol");
    audio.volume = vol.value / 100; paint(vol);
    ["play", "pause", "ended"].forEach(ev => audio.addEventListener(ev, syncBtns));
    audio.addEventListener("loadedmetadata", () => { $("dk-dur").textContent = fmt(audio.duration); });
    audio.addEventListener("timeupdate", () => {
      if (dragging || !audio.duration) return;
      seek.value = audio.currentTime / audio.duration * 1000; paint(seek);
      $("dk-cur").textContent = fmt(audio.currentTime);
    });
    seek.addEventListener("input", () => {
      dragging = true; paint(seek);
      if (audio.duration) $("dk-cur").textContent = fmt(seek.value / 1000 * audio.duration);
    });
    seek.addEventListener("change", () => {
      if (audio.duration) audio.currentTime = seek.value / 1000 * audio.duration;
      dragging = false;
    });
    vol.addEventListener("input", () => { audio.volume = vol.value / 100; paint(vol); });
    $("dk-play").onclick = () => { if (audio.src) audio.paused ? audio.play() : audio.pause(); };
    $("dk-back").onclick = () => { audio.currentTime = Math.max(0, audio.currentTime - 10); };
    $("dk-fwd").onclick = () => { audio.currentTime = Math.min(audio.duration || 0, audio.currentTime + 10); };
    $("dk-close").onclick = () => {
      audio.pause(); resetBtn(); playBtn = null;
      audio.removeAttribute("src"); audio.load();
      document.body.classList.remove("has-deck");
    };
    // espaço = tocar/pausar (quando não estiver digitando)
    document.addEventListener("keydown", e => {
      if (e.code !== "Space" || !audio.src || e.target.closest("input,textarea,select,button,a")) return;
      e.preventDefault(); audio.paused ? audio.play() : audio.pause();
    });
  }

  // ---------- atualização: ao abrir, pergunta se há versão nova no GitHub ----------
  let upd = null;
  const store = (k, v) => { try { return v === undefined ? localStorage.getItem(k) : localStorage.setItem(k, v); } catch (e) { return null; } };
  window.mloCheckUpdate = async function (manual) {
    try {
      const r = await fetch("/api/update" + (manual ? "?force=1" : ""));
      upd = await r.json();
    } catch (e) { if (manual) toast(T("Sem conexão para procurar atualização")); return; }
    const verBtn = document.querySelector(".ver");
    if (!upd.newer) {
      if (manual) toast(upd.error ? T("Não foi possível verificar ({0})", upd.error) : T("Você já está na versão mais nova ({0})", upd.current));
      return;
    }
    if (verBtn) { verBtn.classList.add("has-upd"); verBtn.textContent = T("Atualizar para {0}", upd.latest); }
    if (!manual && store("tagwise-skip") === upd.latest) return;  // usuário já disse "agora não" para esta versão
    $("upd-title").textContent = T("Tagwise {0} disponível", upd.latest);
    $("upd-text").textContent = T("Você usa a versão {0}. ", upd.current) +
      (upd.can_install ? T("Deseja atualizar agora? O app fecha, instala e abre de novo sozinho.")
                       : T("Baixe o instalador novo na página do GitHub."));
    $("upd-notes").textContent = upd.notes || "";
    $("upd-go").textContent = upd.can_install ? T("Atualizar agora") : T("Abrir página de download");
    $("upd-go").disabled = false;
    $("upd-modal").classList.add("open");
  };
  window.mloUpdLater = function () {
    if (upd && upd.latest) store("tagwise-skip", upd.latest);
    $("upd-modal").classList.remove("open");
  };
  window.mloUpdGo = async function () {
    if (!upd.can_install) { window.open(upd.page, "_blank"); return mloUpdLater(); }
    const b = $("upd-go"); b.disabled = true; b.textContent = T("Baixando…");
    try {
      const r = await fetch("/api/update/install", { method: "POST" });
      const d = await r.json();
      if (!r.ok) throw new Error(d.error || T("erro"));
      b.textContent = T("Instalando… o app vai reabrir");
    } catch (e) { b.disabled = false; b.textContent = T("Tentar de novo"); toast(T("Falha: {0}", e.message)); }
  };
  if (!window.TAGWISE_SERVER && !(function () { try { return sessionStorage.getItem("tagwise-checked"); } catch (e) { return null; } })()) {
    try { sessionStorage.setItem("tagwise-checked", "1"); } catch (e) {}
    setTimeout(() => mloCheckUpdate(false), 1500);
  }

  // ao editar artista/título/álbum, refaz a busca online com os novos dados (sem precisar salvar)
  document.addEventListener("change", e => {
    const f = e.target.closest && e.target.closest("form[data-fid]");
    if (!f || !["artist", "title", "album"].includes(e.target.name)) return;
    const id = f.dataset.fid, v = n => (f.elements[n].value || "").trim();
    const q = document.getElementById("q-" + id);
    if (q) q.value = (v("artist") + " " + v("title")).trim();
    const b = document.getElementById("ob-" + id);
    if (b && window.htmx) htmx.trigger(b, "click");
  });

  // recarrega a página quando uma tarefa termina
  document.addEventListener("job-finished", () => {
    const el = document.querySelector("[data-reload-on-finish]");
    if (el && !el.dataset.done) { el.dataset.done = "1"; setTimeout(() => location.reload(), 300); }
  });
})();

// formulários demorados (ex.: prévia de milhares de músicas em pasta de rede): mostra que está trabalhando
document.addEventListener("submit", (e) => {
  const f = e.target;
  if (e.defaultPrevented || !f.dataset || !f.dataset.busy) return;
  const btn = f.querySelector("button[type=submit], button:not([type])");
  if (btn) { btn.disabled = true; btn.innerHTML = '<span class="spin"></span> ' + f.dataset.busy; }
  const note = document.getElementById("busy-note");
  if (note) note.hidden = false;
});


// instalar como app (PWA): só no modo servidor
if (window.TAGWISE_SERVER && "serviceWorker" in navigator) {
  navigator.serviceWorker.register("/sw.js", { scope: "/" }).catch(() => {});
  let deferred = null;
  const standalone = matchMedia("(display-mode: standalone)").matches || navigator.standalone;
  window.addEventListener("beforeinstallprompt", (e) => {
    e.preventDefault(); deferred = e;
    const b = document.querySelector("[data-install]");
    if (b) b.hidden = false;
  });
  window.addEventListener("appinstalled", () => {
    deferred = null;
    const b = document.querySelector("[data-install]");
    if (b) b.hidden = true;
  });
  document.addEventListener("click", (e) => {
    if (!e.target.closest("[data-install]") || !deferred) return;
    deferred.prompt(); deferred = null; e.target.closest("[data-install]").hidden = true;
  });
  document.addEventListener("DOMContentLoaded", () => {
    const ios = /iphone|ipad|ipod/i.test(navigator.userAgent);
    const tip = document.querySelector("[data-install-ios]");
    if (tip && ios && !standalone) tip.hidden = false;
  });
}
// ---------- ações sobre as músicas na revisão (v1.2.0.1) ----------
(function () {
  const $ = id => document.getElementById(id);
  let st = null;  // {act, ids, url, fd, need}
  function selected() { return [...document.querySelectorAll("input[name=ids][form=bulk]:checked")].map(b => b.value); }
  function nameOf(id) { const e = document.querySelector("#row-" + id + " .fn"); return e ? e.textContent.trim() : "#" + id; }
  function show(ids, on) { ids.forEach(i => { const e = $(i); if (e) e.hidden = !on; }); }
  function back() { const b = document.querySelector("#bulk input[name=back]"); return b ? b.value : location.pathname + location.search; }
  window.mloActClose = () => $("act-modal").classList.remove("open");

  async function send(act, ids, extra) {
    const job = ($("bulk").getAttribute("action").match(/review\/(\d+)/) || [])[1];
    const fd = new FormData();
    ids.forEach(i => fd.append("ids", i));
    fd.append("back", back());
    Object.entries(extra || {}).forEach(([k, v]) => fd.append(k, v));
    const r = await fetch("/review/" + job + "/" + act, { method: "POST", body: fd });
    if (r.status === 409) return { need: await r.json() };
    if (r.redirected) { location.href = r.url; return {}; }
    if (r.ok) { location.reload(); return {}; }
    let msg = r.status + "";
    try { const d = await r.json(); msg = d.detail || d.error || msg; } catch (e) { /* sem corpo */ }
    mloToast(typeof msg === "string" ? msg : JSON.stringify(msg));
    return {};
  }

  function step(name) {
    ["act-ask-discard", "act-ask-trash", "act-folder", "act-names-box", "act-confirm-discard", "act-confirm-delete"].forEach(i => $(i).hidden = true);
    name.forEach(i => $(i).hidden = false);
  }

  function names(ids) {
    const ul = $("act-names"); ul.innerHTML = "";
    ids.slice(0, 8).forEach(i => { const li = document.createElement("li"); li.textContent = nameOf(i); ul.appendChild(li); });
    if (ids.length > 8) { const li = document.createElement("li"); li.textContent = "… +" + (ids.length - 8); ul.appendChild(li); }
    $("act-count").textContent = ids.length + " ♪";
  }

  function askFolder(need) {
    step(["act-ask-" + (need.need === "trash_dir" ? "trash" : "discard"), "act-folder"]);
    $("act-dir").value = need.suggest;
    const go = $("act-go"); go.hidden = false; $("act-go-del").hidden = true;
    $("act-pick").onclick = e => mloPick(p => {
      const sep = p.includes("\\") ? "\\" : "/", name = need.suggest.split(/[\\/]/).pop();
      $("act-dir").value = p.replace(/[\\/]+$/, "") + sep + name;
    }, e.currentTarget);
    go.onclick = async () => {
      const fd = new FormData(); fd.append(need.need, $("act-dir").value.trim());
      const r = await fetch("/settings/folders", { method: "POST", body: fd });
      const d = await r.json();
      if (!r.ok) { mloToast(d.error || r.status + ""); return; }
      mloActClose(); run(st.act, st.ids, st.extra, true, st.label);
    };
  }

  async function run(act, ids, extra, confirmed, label) {
    st = { act, ids, extra, label };
    label = (label || act).replace(/^[^\p{L}]+/u, "");
    $("act-title").textContent = label;
    if ((act === "discard" || act === "delete") && !confirmed) {
      step(["act-names-box", "act-confirm-" + act]); names(ids);
      $("act-modal").classList.add("open");
      const go = $("act-go"), del = $("act-go-del"), fv = $("act-forever");
      fv.checked = false;
      const paint = () => { go.hidden = fv.checked; del.hidden = !fv.checked; };
      fv.onchange = paint; paint();
      const fire = () => run(act, ids, act === "delete" ? { forever: fv.checked ? "1" : "" } : {}, true, label);
      go.onclick = del.onclick = fire;
      return;
    }
    const btns = ["act-go", "act-go-del"].map($);
    btns.forEach(x => x.disabled = true);  // não deixa clicar duas vezes enquanto o pedido roda
    let res;
    try { res = await send(act, ids, extra); } finally { btns.forEach(x => x.disabled = false); }
    if (res.need) { $("act-modal").classList.add("open"); askFolder(res.need); }
  }

  document.addEventListener("click", e => {
    const b = e.target.closest("[data-act]");
    if (!b) return;
    e.preventDefault();
    document.querySelectorAll(".rowmenu .menu").forEach(m => m.hidden = true);
    const ids = b.dataset.ids ? b.dataset.ids.split(",") : selected();
    if (!ids.length) return;
    const extra = {};
    if (b.dataset.hold) { extra.hold = b.dataset.hold; const n = $("hold-note"); if (!b.dataset.ids && n && n.value && b.dataset.hold === "review") extra.note = n.value; }
    if (b.dataset.act === "fresh" && !confirm(b.dataset.confirm || b.title)) return;
    run(b.dataset.act, ids, extra, false, b.textContent.trim());
  });
  window.mloMenu = btn => {
    const m = btn.parentElement.querySelector(".menu");
    const open = m.hidden;
    document.querySelectorAll(".rowmenu .menu").forEach(x => x.hidden = true);
    m.hidden = !open;
  };
  document.addEventListener("click", e => { if (!e.target.closest(".rowmenu")) document.querySelectorAll(".rowmenu .menu").forEach(m => m.hidden = true); });
})();
