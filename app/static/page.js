// Sends forms without losing what was typed, and brings in news without disturbing the reader.
// Moving around the workbench changes what is on the page instead of following links: a browser that
// opens followed links elsewhere (Edge's split screen) then has nothing to move.
"use strict";
const $ = id => document.getElementById(id);
let here = location.pathname;
// A full load of one of our own pages, asked for as a form, which is not taken for a link
function leave(path) {
  const url = new URL(path, location.origin);
  const form = Object.assign(document.createElement("form"), { action: url.pathname, hidden: true });
  for (const [name, value] of url.searchParams) form.append(Object.assign(document.createElement("input"), { name, value }));
  document.body.append(form);
  form.submit();
}
const toLogin = (next = here) => leave("/login?next=" + encodeURIComponent(next));
const isLogin = response => new URL(response.url).pathname === "/login";

let fading;
function notice(text, stay = false) {
  clearTimeout(fading);
  $("notice").textContent = text;
  $("notice").hidden = !text;
  if (text && !stay) fading = setTimeout(() => notice(""), 8000);  // it covers the buttons at the top
}
addEventListener("click", event => { if (event.target.id === "notice") notice(""); });

const parse = async response => new DOMParser().parseFromString(await response.text(), "text/html");
let sent = 0;  // news asked for before the last sent form or the last move is old news

// Drafts: one for each text box, kept in this browser until the text is really sent
const TYPED = "textarea, input:not([type]), input[type=datetime-local]";
const draftKey = box => `draft:${here}:${new URL(box.form.action).pathname}`
  + (box.matches("textarea") ? "" : ":" + box.name);
const boxes = () => [...document.querySelectorAll("form[method=post]")].flatMap(f => [...f.querySelectorAll(TYPED)]);
const keys = new WeakMap();  // a box stays with its page, even when an answer arrives after leaving it
function keep(box) {
  const key = keys.get(box) ?? draftKey(box);
  try {
    box.value ? localStorage.setItem(key, box.value) : localStorage.removeItem(key);
  } catch { /* private window: no drafts */ }
}
function drafts() {
  for (const box of boxes()) {
    keys.set(box, draftKey(box));
    try { box.value = localStorage.getItem(keys.get(box)) || box.value; } catch { /* same */ }
    box.addEventListener("input", () => keep(box));
  }
  restoreSeen();
  marks();
}

// What is marked in 待決策事項 is a draft too: kept by the words, which stay when the list is drawn or numbered anew.
// It goes once the user has said something, from here or elsewhere: it was marked for the questions as they were then
const marksKey = () => `draft:${here}:marks`;
let marked = {}, said = "";
function need(form) {  // words are not needed when there are pictures or marks to send
  const box = form.querySelector("textarea");
  if (box) box.required = !pasted.get(form)?.length && !(form.id === "reply" && document.querySelector(".ask input:checked"));
}
function marks() {
  const list = document.querySelector(".ask");
  let kept = {};
  try { kept = JSON.parse(localStorage.getItem(marksKey())) || {}; } catch { /* private window */ }
  said = list?.dataset.said ?? "";
  marked = kept.said === said && kept.picks || {};
  for (const input of document.querySelectorAll(".ask input[type=checkbox]")) {
    input.checked = marked[input.dataset.question] === input.dataset.option;
  }
  if ($("reply")) need($("reply"));
}
function keepMarks() {
  try { localStorage.setItem(marksKey(), JSON.stringify({ said, picks: marked })); } catch { /* private window */ }
}
// A code in the reply box stands for what was on the screen when it was typed, however the list changes afterwards
const CODED = /^\s*\d[a-z](?![a-z0-9])/i;
const onScreen = () => document.querySelector(".ask input[name=seen]")?.value ?? "";
const seenKey = () => `draft:${here}:seen`;
let seen = null;  // null: no code is waiting to be sent
function bind(text) {
  seen = CODED.test(text) ? seen ?? onScreen() : null;
  try {
    seen === null ? localStorage.removeItem(seenKey()) : localStorage.setItem(seenKey(), seen);
  } catch { /* private window */ }
}
function restoreSeen() {
  try { seen = localStorage.getItem(seenKey()); } catch { seen = null; }
  const box = document.querySelector("#reply textarea");
  if (box && CODED.test(box.value)) seen ??= "";  // nobody knows what it was typed for
}
addEventListener("input", event => { if (event.target.matches("#reply textarea")) bind(event.target.value); });
// One answer to a question, and a second click takes it back. 「其它」 puts its number and letter in the reply box
addEventListener("change", event => {
  const input = event.target;
  if (!input.matches(".ask input[type=checkbox]")) return;
  const question = input.closest("fieldset"), box = document.querySelector("#reply textarea");
  for (const other of question.querySelectorAll("input")) if (other !== input) other.checked = false;
  if (input.checked) marked[input.dataset.question] = input.dataset.option;
  else delete marked[input.dataset.question];
  keepMarks();
  const code = question.querySelector("[data-code]"), bare = code.dataset.code + ".";
  const lines = box.value.split("\n").filter(line => line.trim() !== bare);
  const add = input === code && input.checked && !lines.some(line => line.trim().startsWith(code.dataset.code));
  const text = add ? [lines.join("\n").trimEnd(), bare + " "].filter(Boolean).join("\n") : lines.join("\n");
  if (text !== box.value) {
    box.value = text;
    box.dispatchEvent(new Event("input", { bubbles: true }));  // kept as a draft
  }
  need($("reply"));
  if (add) box.focus();
  else if (input.checked && question.matches("[data-go]")) sendWhenAllPicked(input, box);
});
// The questions about a change go off by themselves once each has an answer, unless there are words to go with them
function sendWhenAllPicked(last, box) {
  const all = [...document.querySelectorAll(".ask fieldset[data-go]")];
  if (box.value.trim() || pasted.get($("reply"))?.length
      || !all.every(f => f.querySelector("input:checked:not([data-code])"))) return;
  if (all.some(f => f.querySelector("input[data-gone]:checked")) && !confirm("這項改動會整個丟掉，救不回來。要退回嗎？")) {
    last.checked = false;
    delete marked[last.dataset.question];
    keepMarks();
    need($("reply"));
    return;
  }
  $("reply").requestSubmit();
}

// Pictures pasted or attached to a message, until it is sent
const pasted = new WeakMap();
function showPasted(form) {
  const files = pasted.get(form) ?? [];
  let row = form.querySelector(".pictures");
  if (!row) form.prepend(row = Object.assign(document.createElement("div"), { className: "pictures" }));
  row.replaceChildren(...files.map(file => {
    const item = document.createElement("span"), image = new Image(), remove = document.createElement("button");
    const reader = new FileReader();
    reader.onload = () => { image.src = reader.result; };
    reader.readAsDataURL(file);
    image.alt = "要送出的圖片";
    remove.type = "button";
    setIcon(remove, "close", "移除圖片").addEventListener("click", () => {
      pasted.set(form, files.filter(f => f !== file));
      showPasted(form);
    });
    item.append(image, remove);
    return item;
  }));
  need(form);
}
function addPictures(form, files) {
  pasted.set(form, [...(pasted.get(form) ?? []), ...files]);
  showPasted(form);
}
addEventListener("paste", event => {
  const form = event.target.closest?.(".send");
  const files = [...event.clipboardData.files].filter(f => f.type.startsWith("image/"));
  // a copied table brings a picture of itself along: the text is what is wanted
  if (!form || !files.length || event.clipboardData.types.includes("text/plain")) return;
  event.preventDefault();
  addPictures(form, files);
});
// The button beside the box opens the file picker
addEventListener("click", event => {
  event.target.closest(".attach")?.form.querySelector("input[type=file]").click();
});
addEventListener("change", event => {
  const picker = event.target;
  if (!picker.matches(".send input[type=file]")) return;
  const chosen = [...picker.files], files = chosen.filter(f => picker.accept.split(",").includes(f.type));
  picker.value = "";  // so that the same file can be chosen again
  if (files.length < chosen.length) notice("只收 PNG、JPG、GIF、WebP 圖片");
  if (files.length) addPictures(picker.form, files);
  picker.form.querySelector("textarea").focus();  // so that Enter sends
});

addEventListener("submit", async event => {
  const form = event.target;
  if (form.method !== "post" || here === "/login") return;
  event.preventDefault();
  if (form.dataset.busy) return;
  if (form.id === "reply") {  // the questions of a review go only all together
    const all = [...document.querySelectorAll(".ask fieldset[data-all]")];
    const answered = all.filter(f => f.querySelector("input:checked")).length;
    if (answered && answered < all.length) return notice("審查的題目要全部選完才能送出");
  }
  form.dataset.busy = "1";
  const from = here;
  try {
    const typed = new FormData(form, event.submitter), files = pasted.get(form) ?? [];
    for (const file of files) typed.append("images", file);
    if (form.id === "reply") typed.set("seen", seen ?? onScreen());
    const response = await fetch(form.action, { method: "POST", body: files.length ? typed : new URLSearchParams(typed) });
    if (isLogin(response)) return toLogin();
    if (!response.ok) {
      const reason = await response.json().catch(() => ({}));
      if (form.id === "reply" && response.status === 409) {
        await news();  // show what is there now; sending again is then about that
        seen = null;
        bind(form.querySelector("textarea").value);
      }
      return notice(typeof reason.detail === "string" ? reason.detail : "沒有完成，請檢查填的內容");
    }
    for (const box of form.querySelectorAll(TYPED)) { box.value = ""; keep(box); }
    if (files.length) { pasted.delete(form); showPasted(form); }
    if (form.id === "reply") { marked = {}; keepMarks(); bind(""); need(form); }
    if (!form.isConnected) return;  // the user has gone elsewhere meanwhile: stay there
    if (form.closest("#claude, .connect")) document.activeElement.blur();  // answered: what is in use would stay
    // in the conversation everything is live, and what is open beside it stays open
    if ((new URL(response.url).pathname !== from && !form.closest("#box, #me")) || !form.closest("#talk, #box, #me")) return await go(response.url);
    sent += 1;
    notice("");
    for (const more of document.querySelectorAll(".more[open]")) more.open = false;
    update(await parse(response));
    if ($("log")) $("log").scrollTop = $("log").scrollHeight;
  } catch {
    notice("送不出去，內容還在，請稍後再試");
  } finally {
    delete form.dataset.busy;
  }
});

addEventListener("keydown", event => {
  // Shift+Enter is a new line; while an input method is open, Enter only picks the word (229: Safari says so afterwards)
  if (event.key !== "Enter" || event.shiftKey || event.isComposing || event.keyCode === 229 || !event.target.matches("textarea")) return;
  event.preventDefault();
  if (!event.repeat) event.target.form.requestSubmit();
});

// A button without words: the picture is in the style sheet, the name is for tooltips and screen readers
function setIcon(element, icon, name) {
  element.dataset.icon = icon;
  element.ariaLabel = element.title = name;
  return element;
}

// Copy. The page is not served over https, where the modern clipboard is not available
function copy(text) {
  if (navigator.clipboard) return navigator.clipboard.writeText(text);
  const box = document.createElement("textarea");
  box.value = text;
  box.className = "offscreen";
  document.body.append(box);
  box.select();
  document.execCommand("copy");
  box.remove();
}
addEventListener("click", async event => {
  const button = event.target.closest(".copy");
  if (!button) return;
  const table = button.parentElement.querySelector("table");
  await copy(table
    ? [...table.rows].map(row => [...row.cells].map(cell => cell.innerText).join("\t")).join("\n")
    : button.parentElement.querySelector("pre").textContent);
  setIcon(button, "check", "已複製");
  setTimeout(() => setIcon(button, "copy", "複製"), 1500);
});

// Layout: which parts are open. The style sheet decides what that means at each width
const body = document.body.dataset;
function openPanel(title, content) {
  $("panel-title").textContent = title;
  $("panel-body").replaceChildren(content);
  body.panel = "open";
  body.view = "panel";
}
function closePanel() {
  delete body.panel;
  body.view = "talk";
  $("panel-body").replaceChildren();
}
// Opens one artifact beside the conversation, with a way to its neighbours on the same card
async function show(id) {
  const wait = document.createElement("p");
  wait.textContent = "載入中…";
  const button = document.querySelector(`[data-artifact="${id}"]`);
  openPanel(button.querySelector("b").textContent, wait);
  if (!lost) notice("");
  const all = [...document.querySelectorAll("[data-artifact]")];
  const choice = document.createElement("select");
  choice.setAttribute("aria-label", "這張卡的成品");
  for (const other of all) choice.append(new Option(other.querySelector("b").textContent, other.dataset.artifact));
  choice.value = id;
  choice.hidden = all.length < 2;
  choice.addEventListener("change", () => show(choice.value));
  const link = (icon, name, path, tab) => {
    const a = setIcon(document.createElement("a"), icon, name);
    a.href = `/artifacts/${id}${path}`;
    if (tab) a.target = "_blank";
    return a;
  };
  $("panel-tools").replaceChildren(choice, link("download", "下載", "/raw"), link("tab", "開新分頁", "", true));
  let content;
  try {
    const response = await fetch(`/artifacts/${id}/part`);
    if (isLogin(response)) return toLogin();
    if (!response.ok) throw new Error(response.status);
    content = (await parse(response)).querySelector(".part");
  } catch {
    content = document.createElement("p");
    content.textContent = "打不開，請再試一次";
  }
  if (choice.isConnected) $("panel-body").replaceChildren(content);  // not if another was opened meanwhile
}

// A download that fails says why, and leaves the page where it is
async function download(link) {
  try {
    const response = await fetch(link.href);
    if (isLogin(response)) return toLogin();
    if (!response.ok) return notice((await response.json().catch(() => ({}))).detail || "無法下載");
    const name = response.headers.get("Content-Disposition").split("''")[1];
    const url = URL.createObjectURL(await response.blob());
    Object.assign(document.createElement("a"), { href: url, download: decodeURIComponent(name) }).click();
    setTimeout(() => URL.revokeObjectURL(url), 60000);
    notice("");
  } catch {
    notice("無法下載，請再試一次");
  }
}

function sort(th) {
  const body = th.closest("table").tBodies[0], column = th.cellIndex;
  const down = th.dataset.sorted === "up";
  for (const other of th.parentElement.cells) delete other.dataset.sorted;
  th.dataset.sorted = down ? "down" : "up";
  const value = row => row.cells[column]?.textContent.trim() ?? "";
  const number = text => text ? Number(text.replace(/[,%]/g, "")) : NaN;
  const rows = [...body.rows].map(row => [value(row), number(value(row)), row]);
  rows.sort((a, b) => {
    const byNumber = Number.isNaN(a[1]) - Number.isNaN(b[1]);
    if (byNumber) return byNumber;  // what is not a number goes last, either way up
    const order = Number.isNaN(a[1]) ? a[0].localeCompare(b[0], "zh-Hant") : a[1] - b[1];
    return down ? -order : order;
  });
  body.append(...rows.map(row => row[2]));
}

addEventListener("click", event => {
  const artifact = event.target.closest("[data-artifact], [data-artifact-open]");
  if (artifact) show(artifact.dataset.artifact ?? artifact.dataset.artifactOpen);
  if (event.target.matches(".sortable th")) sort(event.target);
  if (event.target.matches(".part img")) event.target.classList.toggle("full");
  const file = event.target.closest("a[href$='/raw']");
  if (file) { event.preventDefault(); download(file); }
  if (event.target.closest("#menu")) body.menu = "open";
  else if (event.target.closest("#shade")) delete body.menu;
  const tab = event.target.closest("[data-view]:not(body)");
  if (tab) body.view = tab.dataset.view;
  if (event.target.closest("#panel .close")) closePanel();
  const me = document.querySelector("#me details[open]");
  if (me && (!me.contains(event.target) || event.target.closest("a"))) me.open = false;
  for (const more of document.querySelectorAll(".more[open]")) {
    // the messages to move are ticked while the menu is open
    if (!more.contains(event.target) && !event.target.closest("#log")) more.open = false;
  }
});
addEventListener("keydown", event => { if (event.key === "Escape") delete body.menu; });

// Settings float over whatever is open. /settings has the same window, over the home page
function openBox(box, tab) {
  if (!box.isConnected) document.body.append(box);
  const pick = name => {
    for (const button of box.querySelectorAll("[data-tab]")) button.ariaSelected = button.dataset.tab === name;
    for (const part of box.querySelectorAll("section")) part.hidden = part.id !== name;
  };
  const names = [...box.querySelectorAll("[data-tab]")].map(b => b.dataset.tab);
  pick(names.includes(tab) ? tab : names[0]);
  box.addEventListener("click", event => {
    const button = event.target.closest("[data-tab]");
    if (button) pick(button.dataset.tab);
    if (event.target === box || event.target.closest(".close")) box.close();
  });
  box.addEventListener("close", () => {
    document.body.prepend($("notice"));
    here === "/settings" ? go("/") : box.remove();
  });
  box.append($("notice"));  // what is behind the window cannot be seen
  box.showModal();
}
addEventListener("click", async event => {
  const link = event.target.closest("a[href^='/settings']");
  if (!link || event.ctrlKey || event.metaKey || event.shiftKey) return;
  event.preventDefault();
  if ($("box")) return;
  delete body.menu;
  try {
    const response = await fetch("/settings");
    if (isLogin(response)) return toLogin();
    const box = (await parse(response)).getElementById("box");
    if (!$("box")) openBox(document.adoptNode(box), new URL(link.href).hash.slice(1));
  } catch { notice("打不開設定，請稍後再試"); }
});

const setPanel = width => document.body.style.setProperty("--panel", width + "px");
function resizable() {
  const divider = $("divider");
  if (!divider) return;
  try { if (+localStorage.getItem("panel-width")) setPanel(+localStorage.getItem("panel-width")); } catch { /* same */ }
  divider.addEventListener("pointerdown", event => {
    divider.setPointerCapture(event.pointerId);
    const right = $("panel").getBoundingClientRect().right;
    const move = e => setPanel(Math.round(right - e.clientX - divider.offsetWidth / 2));
    divider.addEventListener("pointermove", move);
    divider.addEventListener("pointerup", () => {
      divider.removeEventListener("pointermove", move);
      try { localStorage.setItem("panel-width", $("panel").offsetWidth); } catch { /* same */ }
    }, { once: true });
  });
}

function elapsed() {
  for (const line of document.querySelectorAll(".running")) {
    const seconds = Math.max(0, Math.round((Date.now() - new Date(line.dataset.since)) / 1000));
    line.textContent = `${line.dataset.what || "處理中"}，已 ${seconds < 60 ? "" : Math.floor(seconds / 60) + " 分 "}${seconds % 60} 秒`;
  }
}
setInterval(elapsed, 1000);

// News, every 5 seconds, or every second while an answer is on its way
const pause = () => document.querySelector(".running, .pending") && !document.hidden ? 1000 : 5000;
const inUse = part => (part.contains(document.activeElement) && document.activeElement.matches("input:not([type=checkbox]), select, textarea"))
  || (!getSelection().isCollapsed && getSelection().containsNode(part, true));

// While the mouse or a finger is down nothing is redrawn: what was pressed must still be there on release
let pressed = false;
addEventListener("pointerdown", event => { pressed = !event.button; }, true);
for (const type of ["pointerup", "pointercancel", "contextmenu", "blur"]) addEventListener(type, () => { pressed = false; });
addEventListener("pointermove", event => { if (!event.buttons) pressed = false; });  // released where we could not see

function update(fresh) {
  if (pressed) return;  // the next round of news brings it
  if (fresh.title) document.title = fresh.title;
  for (const part of document.querySelectorAll("[data-live]")) {
    const next = fresh.getElementById(part.id);
    if (next && part.innerHTML !== next.innerHTML && !inUse(part)) {
      const open = new Map([...part.querySelectorAll("details")].map((d, i) => [d.id || i, d.open]));
      const name = e => e.href || (e.form?.action ?? "") + (e.ariaLabel || e.textContent.replace(/\d/g, ""));  // the same card or button, wherever it is now
      const focused = part.contains(document.activeElement) && name(document.activeElement);
      const topic = box => box.form.action + " " + box.value;  // what the user chose to leave out stays unticked
      const unticked = new Set([...part.querySelectorAll(".topic input:not(:checked)")].map(topic));
      const levels = new Map([...part.querySelectorAll(".level select")].map(s => [s.getAttribute("form"), s.value]));
      const field = e => e.form.action + " " + e.name;  // half filled in to connect a source: stays
      const filled = new Map([...part.querySelectorAll(".connect :is(input, select)")].filter(e => e.value !== e.defaultValue).map(e => [field(e), e.value]));
      part.innerHTML = next.innerHTML;
      for (const e of part.querySelectorAll(".connect :is(input, select)")) {
        if (filled.has(field(e)) && (e.tagName !== "SELECT" || [...e.options].some(o => o.value === filled.get(field(e))))) e.value = filled.get(field(e));
      }
      for (const s of part.querySelectorAll(".level select")) s.value = levels.get(s.getAttribute("form")) ?? s.value;
      for (const box of part.querySelectorAll(".topic input")) if (unticked.has(topic(box))) box.checked = false;
      if (focused) {
        [...part.querySelectorAll("a, button, summary")].find(e => name(e) === focused)?.focus({ preventScroll: true });
      }
      part.querySelectorAll("details").forEach((d, i) => { d.open = open.get(d.id || i) ?? d.open; });
      elapsed();
      marks();
    }
  }
  const log = $("log"), next = fresh.getElementById("log");
  if (!log || !next) return;
  const atEnd = log.scrollHeight - log.scrollTop - log.clientHeight < 40;
  const turns = root => [...root.querySelectorAll("[data-turn]")];
  const shown = new Set(turns(log).map(t => t.dataset.turn)), wanted = new Set(turns(next).map(t => t.dataset.turn));
  for (const turn of turns(log)) if (!wanted.has(turn.dataset.turn)) turn.remove();
  // turns are never edited, so those already shown stay as they are; new ones go where they belong
  let after = $("waiting");
  for (const turn of turns(next).reverse()) {
    if (shown.has(turn.dataset.turn)) after = log.querySelector(`[data-turn="${turn.dataset.turn}"]`);
    else { after.before(turn); after = turn; }
  }
  if (atEnd) log.scrollTop = log.scrollHeight;
}

let lost = false;
async function news() {
  const before = sent;
  try {
    const response = await fetch(here, { signal: AbortSignal.timeout(10000), headers: {
      "X-Theme": matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light", ...(document.hidden && { "X-Hidden": "1" }) } });
    if (isLogin(response)) return toLogin();
    if (!response.ok) throw new Error(response.status);
    const fresh = await parse(response);
    if (before === sent) update(fresh);
    if ($("box") && here !== "/settings") {
      const box = await fetch("/settings", { signal: AbortSignal.timeout(10000) });
      const now = await parse(box);
      if (before === sent && now.getElementById("box")) update(now);
    }
    if (lost) notice("");
    lost = false;
  } catch {
    lost = true;
    notice("連線中斷，重試中", true);
  }
}
let timer;
function later() {
  clearTimeout(timer);
  timer = setTimeout(watch, pause());
}
async function watch() {
  if (document.querySelector("[data-live]")) await news();
  later();
}

// What each page needs once it is in place
function setUp() {
  drafts();
  if ($("box")) openBox($("box"), location.hash.slice(1));
  resizable();
  elapsed();
  if ($("log")) $("log").scrollTop = $("log").scrollHeight;
  later();
}

// Another page of the workbench, put in place of this one
let going = 0;
const PAGES = /^\/($|new$|settings$|calendar(\/[\d-]+)?$|cards\/\d+$|artifacts\/\d+$)/;
const assets = root => [...root.querySelectorAll("script[src], link[rel=stylesheet]")]
  .map(e => e.getAttribute("src") ?? e.getAttribute("href")).join();
async function go(address, back = false) {
  const turn = ++going, url = new URL(address, location.origin);
  try {
    const response = await fetch(url, { signal: AbortSignal.timeout(10000), headers: {
      "X-Theme": matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light" } });
    if (turn !== going) return;  // something else was chosen meanwhile
    if (isLogin(response)) return toLogin(url.pathname);
    if (!response.ok) throw new Error(response.status);
    const fresh = await parse(response);
    if (turn !== going) return;
    const path = new URL(response.url).pathname;
    const newer = assets(fresh) !== assets(document);
    const scrolled = $("cards")?.scrollTop;  // the part of the list that scrolls
    if (!back) history[path === here ? "replaceState" : "pushState"](null, "", path + url.hash);
    // a new version went live: take all of it, by reloading what is now the address
    if (newer) return location.reload();
    here = path;
    sent += 1;
    lost = false;
    clearTimeout(fading);
    document.title = fresh.title;
    document.body.className = fresh.body.className;
    for (const key of ["menu", "panel", "view"]) delete body[key];
    document.body.replaceChildren(...fresh.body.childNodes);
    if ($("cards") && scrolled) $("cards").scrollTop = scrolled;
    scrollTo(0, 0);
    setUp();
    document.querySelector("[autofocus]")?.focus();
  } catch {
    if (turn === going) notice("打不開，請稍後再試");
  }
}
addEventListener("click", event => {
  const link = event.target.closest("a[href]");
  if (!(link instanceof HTMLAnchorElement) || !inPlace(link) || link.download) return;
  if (event.defaultPrevented || event.button || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  if (link.origin !== location.origin || !PAGES.test(link.pathname)) return;
  event.preventDefault();
  go(link.href);
});
addEventListener("popstate", () => { if (location.pathname !== here) go(location.href, true); });
removeEventListener("click", hold);
if (here !== "/login") setUp();
clicked?.click();  // chosen before the page was ready
