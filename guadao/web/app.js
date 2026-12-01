/* 挂刀助手界面。原生 JS，无构建、无外部依赖。 */
"use strict";

// ---------------- 基础 ----------------
const TOKEN = (() => {
  const u = new URL(location.href);
  const t = u.searchParams.get("t");
  if (t) {
    try { sessionStorage.setItem("guadao-token", t); } catch (e) {}
    u.searchParams.delete("t");
    history.replaceState(null, "", u.pathname + u.hash);
    return t;
  }
  try { return sessionStorage.getItem("guadao-token") || ""; } catch (e) { return ""; }
})();

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => Array.from(el.querySelectorAll(s));
const esc = (v) => String(v ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const yuan = (v) => (v === null || v === undefined || v === "" || isNaN(v)) ? "—" : "¥" + Number(v).toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const r3 = (v) => (v === null || v === undefined || isNaN(v) || !isFinite(v)) ? "—" : Number(v).toFixed(3);
// 买入平台：名称、商品页链接、另一个平台作为比价
function buyPlatform() {
  const m = (S.cfg && S.cfg.buy_market) || "buff163";
  return { buff163: { key: m, name: "BUFF", other: "悠悠" }, youpin: { key: m, name: "悠悠有品", other: "BUFF" },
           c5game: { key: m, name: "C5", other: "BUFF" } }[m] || { key: "buff163", name: "BUFF", other: "悠悠" };
}
function buyLinks(l, plat) {
  const main = plat.key === "youpin" ? l.youpin_url : plat.key === "buff163" ? l.buff_url : null;
  const other = plat.key === "youpin" ? l.buff_url : l.youpin_url || (plat.key === "c5game" ? l.buff_url : null);
  return `<div class="row" style="margin-top:6px">${main ? `<button class="btn sm" data-open="${esc(main)}">打开${plat.name}</button>`
      : `<span class="small muted">在${plat.name}搜索这个名字</span>`}${other ? `<button class="btn ghost sm" data-open="${esc(other)}">${plat.other}比价</button>` : ""}</div>`;
}

// 买入平台的实时价来源（BUFF / 悠悠）；C5 等没有公开接口的平台返回空字符串
const liveSrc = () => ({ buff163: "BUFF", youpin: "悠悠" }[(S.cfg && S.cfg.buy_market) || "buff163"] || "");
const ratioCls = (v) => !v ? "" : v <= 0.80 ? "ratio-good" : v <= 0.85 ? "ratio-mid" : v <= 0.90 ? "ratio-meh" : "ratio-bad";

async function api(path, body) {
  const opt = { method: body === undefined ? "GET" : "POST", headers: { "X-Guadao-Token": TOKEN } };
  if (body !== undefined) { opt.headers["Content-Type"] = "application/json"; opt.body = JSON.stringify(body); }
  let res;
  try { res = await fetch("/api/" + path, opt); }
  catch (e) { setConn(false); const err = new Error("连接不上挂刀助手后台。请按 ⌘Q 退出后重新打开 App。"); err.fromApi = true; throw err; }
  setConn(true);
  const j = await res.json().catch(() => ({ error: "后台返回了无法识别的内容" }));
  if (!res.ok || j.error) { const err = new Error(j.error || ("请求失败 " + res.status)); err.fromApi = true; throw err; }
  return j.data;
}

async function runJob(startPromise, onProgress) {
  const { job } = await startPromise;
  for (;;) {
    await new Promise((r) => setTimeout(r, 700));
    const j = await api("jobs/" + job);
    if (onProgress) onProgress(j);
    if (j.state === "done") return j.result;
    if (j.state === "error") { const err = new Error(j.error); err.fromApi = true; throw err; }  // 后台已记过日志
  }
}

function toast(msg, err = false) {
  const el = document.createElement("div");
  el.className = "toast" + (err ? " err" : "");
  el.textContent = msg;
  $("#toasts").appendChild(el);
  setTimeout(() => el.remove(), err ? 7000 : 3500);
}
// 界面里的报错：后台接口返回的错误（e.fromApi）后台已经记过日志，其余的上报到日志，方便排查
function reportError(message, stack) {
  try {
    fetch("/api/clientlog", { method: "POST", headers: { "X-Guadao-Token": TOKEN, "Content-Type": "application/json" },
      body: JSON.stringify({ message: String(message || "").slice(0, 1000), stack: String(stack || "").slice(0, 2000), page: (typeof S !== "undefined" && S.page) || "" }) }).catch(() => {});
  } catch (_) { /* 上报失败就算了 */ }
}
window.addEventListener("error", (ev) => reportError(ev.message, ev.error && ev.error.stack));
window.addEventListener("unhandledrejection", (ev) => { const r = ev.reason; if (isBug(r)) reportError(r.message, r.stack); });
// 只上报程序错误（TypeError、ReferenceError 等）。普通 Error 是我们自己抛给用户看的提示（没填单价之类），不算程序错误
const isBug = (e) => e instanceof Error && !e.fromApi && !e.userInput && e.constructor !== Error;
const fail = (e) => { if (isBug(e)) reportError(e.message, e.stack); toast((e && e.message) || String(e), true); };

function setConn(ok) {
  const c = $("#conn");
  c.className = "conn " + (ok ? "ok" : "bad");
  c.textContent = ok ? "已连接" : "连接中断";
}

function ask(title, body, okText = "确定", danger = true) {
  return new Promise((resolve) => {
    const d = $("#modal");
    $("#modalTitle").textContent = title;
    $("#modalBody").textContent = body;
    const ok = $("#modalOk");
    ok.textContent = okText;
    ok.className = "btn " + (danger ? "danger" : "primary");
    d.returnValue = "";
    d.onclose = () => resolve(d.returnValue === "ok");
    d.showModal();
  });
}

function openUrl(url) { if (url) api("open", { url }).catch(fail); }

// Steam 手续费（分），与后端 fees.py 一致
const MIN_FEE = 7;        // Steam 交易费最低值（和 fees.py 的 DEFAULT_MIN_FEE_FEN 一致）
const GAME_FEE_MIN = 1;   // 游戏方费用最低值（和 fees.py 的 GAME_FEE_MIN_FEN 一致）
const priceFromNet = (n) => n + Math.max(MIN_FEE, Math.floor(n * 5 / 100)) + Math.max(GAME_FEE_MIN, Math.floor(n * 10 / 100));
function netFromPrice(p) {
  if (p <= 0) return 0;
  let n = Math.floor(p / 1.15) + 3;
  while (n > 0 && priceFromNet(n) > p) n--;
  return n;
}
const netEach = (price) => netFromPrice(Math.round(price * 100)) / 100;
// v0.19：到手合计 → 买家支付单价（和 flow.price_for_net 一致）。每件到手相同时是精确的，否则是平均值
function priceForNet(netTotal, sold) {
  const fen = Math.round(netTotal * 100);
  if (!(sold > 0) || !(fen > 0)) return { price: 0, exact: false };
  if (fen % sold === 0) return { price: priceFromNet(fen / sold) / 100, exact: true };
  return { price: priceFromNet(Math.floor((2 * fen + sold) / (2 * sold))) / 100, exact: false };  // 和 flow.price_for_net 一致
}

// ---------------- 状态 ----------------
const S = {
  page: "overview",
  dash: null,
  batch: null,
  batches: [],         // 所有没完成的批次（v0.11 起可以几批同时进行）
  batchView: null,     // 正在看的批次号；"new" 是“新的一批”
  cfg: null,
  scan: { rows: null, running: false, prog: null, selected: new Set() },
  plan: null,          // { target, engine, lines, notes }
  planBusy: null,      // 进度
  receipt: null,
  waitInfo: null,
  suggest: null,
  sell: null,
  ledger: null,
  lastDone: null,
  buyDraft: {},
  buffQuotes: null,    // 下单页：每行的买入平台实时价（BUFF 或悠悠）
  watch: null,         // 成交页：挂单监控结果
  poor: null,          // 刚完成的批次里表现不好的饰品
  index: null, indexDays: 30, indexSeries: null, backups: null,
  wish: null, wishResults: null,
  wishDetail: null,    // 当前展开的游戏详情 {appid, data}
  wishSort: "added",
  sales: null, saleEdit: null,
  advice: null,
  blacklist: null,
  planTarget: null,    // 从愿望单带过来的目标余额        // 下单页未保存的输入，按行 id 保存，重新渲染时填回
  busy: false,
};

const STEPS = [
  ["plan", "选饰品"], ["buy", "下单"], ["receive", "收货"], ["wait", "交易保护期"],
  ["list", "上架"], ["confirm", "手机确认"], ["sell", "记录成交"], ["done", "完成"],
];

function stepper(status) {
  const idx = STEPS.findIndex((s) => s[0] === status);
  return `<div class="stepper">${STEPS.map((s, i) =>
    `<div class="${i < idx ? "past" : i === idx ? "now" : ""}"><span>${i + 1}. ${s[1]}</span></div>`).join("")}</div>`;
}

// ---------------- 路由 ----------------
function go(page) { location.hash = page; }

async function route() {
  const [pg, qs] = (location.hash || "#overview").slice(1).split("?");
  S.page = pg || "overview";
  if (S.page === "batch" && qs !== undefined) {
    const q = new URLSearchParams(qs);
    S.batchView = q.has("new") ? "new" : q.get("id") ? Number(q.get("id")) : null;
  }
  $$(".side a").forEach((a) => a.classList.toggle("on", a.dataset.nav === S.page));
  try {
    if (S.page === "overview") { await loadDash(); S.advice = await api("advice").catch(() => null); S.events = await api("events").catch(() => null); }
    if (S.page === "batch") await loadBatch();
    if (S.page === "ledger") { S.ledger = await api("ledger"); S.btStatus = await api("backtest").catch(() => null); S.btHist = await api("backtest/hist").catch(() => null); if (!S.cfg) S.cfg = await api("config").catch(() => null); }
    if (S.page === "market") { S.index = await api("index", { days: S.indexDays }); S.events = await api("events").catch(() => null); S.histStatus = await api("history").catch(() => null); }
    if (S.page === "wishlist") { S.wish = await api("wishlist"); S.sales = await api("sales"); }
    if (S.page === "setup") { S.blacklist = await api("blacklist"); S.backups = await api("backup").catch(() => null); S.btHist = await api("backtest/hist").catch(() => null); }
    if (S.page === "setup" || !S.cfg) S.cfg = await api("config");
  } catch (e) { fail(e); }
  render();
  $("#main").focus({ preventScroll: true });
  if (S.page === "batch" && S.batch && S.batch.status === "list" && !S.suggest && !S.busy) ACTIONS.suggest().catch(fail);
}

async function loadDash() {
  S.dash = await api("state");
  S.batches = S.dash.actives || [];
  $("#navDot").hidden = !S.batches.length;
}

// v0.11 起可以几批同时进行：S.batchView 是正在看的批次号，"new" 表示“新的一批”，null 表示默认（最新一批）
async function loadBatch() {
  S.batches = await api("batches");
  $("#navDot").hidden = !S.batches.length;
  const ids = S.batches.map((b) => b.id);
  let id = null;
  if (S.batchView !== "new") id = ids.includes(S.batchView) ? S.batchView : (ids.length ? ids[ids.length - 1] : null);
  const prev = S.batch ? S.batch.id : null;
  S.batch = id ? await api(`batch/${id}`) : null;
  if ((S.batch ? S.batch.id : null) !== prev) clearStepState();
}

// 每一批自己的步骤状态（收货检查、保护期库存、建议价、挂单监控、成交推算、下单草稿）：换批次时清掉
function clearStepState() {
  S.receipt = S.waitInfo = S.suggest = S.sell = S.watch = S.buffQuotes = null;
  S.buyDraft = {};
}

// 后台任务回来时，用户可能已经切到别的批次：只有还在同一批时才写结果
function sameBatch(id) { return !!(S.batch && S.batch.id === id); }

function setBatchView(v) {
  S.batchView = v;
  history.replaceState(null, "", v === "new" ? "#batch?new" : v ? `#batch?id=${v}` : "#batch");
}

function batchTabs() {
  const list = S.batches || [];
  if (!list.length) return "";
  const cur = S.batch ? S.batch.id : null;
  const days = (b) => b.status === "wait" && b.seconds_left ? ` · 剩 ${Math.ceil(b.seconds_left / 86400)} 天` : "";
  return `<div class="batch-tabs" role="tablist">${list.map((b) => `<button class="btab ${b.id === cur ? "on" : ""}" role="tab" aria-selected="${b.id === cur}" data-go="batch?id=${b.id}">第 ${b.id} 批 · ${esc(b.status_zh)}${days(b)}${b.kind && b.kind !== "skin" ? ` · ${esc(b.kind_label)}` : ""}</button>`).join("")}
    <button class="btab add ${cur ? "" : "on"}" data-go="batch?new">＋ 新的一批</button></div>`;
}

function render() {
  const m = $("#main");
  const pages = { overview: pOverview, batch: pBatch, market: pMarket, wishlist: pWishlist, ledger: pLedger, setup: pSetup };
  m.innerHTML = (pages[S.page] || pOverview)();
  after[S.page] && after[S.page]();
  fitOrderBox();
}
const after = {};

// ---------------- 总览 ----------------
function pOverview() {
  const d = S.dash;
  if (!d) return `<div class="page"><p class="muted">加载中…</p></div>`;
  const t = d.totals, acts = d.actives || [];
  const nudges = [];
  if (d.setup_done < SETUP.length) nudges.push(`首次准备清单完成了 ${d.setup_done}/${SETUP.length} 项。`);
  if (!d.has_profile) nudges.push("还没填写 Steam 个人资料链接，收货和成交只能手动核对。");
  return `<div class="page">
    <div class="page-head"><div><h1>总览</h1><p class="sub">把现金折价换成 Steam 余额。程序负责查价、算账、提醒，涉及账号的操作由你来做。</p></div>
      <div class="row">${acts.length ? `<button class="btn" data-go="batch?new">开始新的一批</button><button class="btn primary" data-go="batch?id=${acts[acts.length - 1].id}">继续第 ${acts[acts.length - 1].id} 批 →</button>` : `<button class="btn primary" data-go="batch?new">开始新的一批</button>`}</div></div>
    ${nudges.length ? `<div class="note">${nudges.map(esc).join(" ")} <button class="btn link" data-go="setup">去准备与设置</button></div>` : ""}
    ${acts.length ? acts.map(activeCard).join("") : `<div class="card flat"><h2>现在没有进行中的批次</h2><p class="muted">一批大约 7–9 天：第 1 天选饰品、下单、收货（约 10 分钟），约第 8 天上架、确认、记账（约 5 分钟）。</p></div>`}
    <div class="grid g4">
      <div class="stat"><span>完成批次</span><b>${t.batches}</b></div>
      <div class="stat"><span>现金支出</span><b>${yuan(t.cash)}</b></div>
      <div class="stat"><span>到手余额</span><b>${yuan(t.net)}</b></div>
      <div class="stat"><span>已卖部分比例 · 省下</span><b>${r3(t.ratio)} · ${t.saved ? yuan(t.saved) : "—"}</b></div>
    </div>
    ${t.unsold_cost > 0.005 ? `<p class="small ${t.cash_saved < 0 ? "ratio-bad" : "muted"}" style="margin:-4px 0 12px">把没卖掉、没到货的也算成本：全部现金比例 <b class="mono">${r3(t.cash_ratio)}</b>，${t.cash_saved >= 0 ? `相当于省下 ${yuan(t.cash_saved)}` : `比直接充值多花 ${yuan(-t.cash_saved)}`}（其中未卖出 / 没到货的成本 ${yuan(t.unsold_cost)}）。</p>` : ""}
    ${S.advice ? adviceCard(S.advice, true) : ""}
    ${eventsBoard(S.events, true)}
    <div class="card"><div class="row between"><h2>市场比例记录</h2><span class="small muted">${d.index_src === "basket" ? "市场基准：固定样本，后台每小时记一次" : "每次扫描自动记录"}；数值越低越划算</span></div>${spark(d.index)}</div>
  </div>`;
}

function marksLine(m) {
  if (!m) return "";
  const bad = m.change != null && m.change <= -0.08;
  return `<p class="small ${bad ? "ratio-bad" : "muted"}">按现价估计到手 <b class="mono">${yuan(m.est_net)}</b>（计划 ${yuan(m.plan_net)}，${m.change >= 0 ? "+" : ""}${(m.change * 100).toFixed(1)}%）· ${esc((m.updated_at || "").slice(5, 16))} 更新</p>`;
}

function liqCell(x) {
  if (!x) return `<td class="r num muted">—</td>`;
  if (x.missing) return `<td class="r num muted" title="SkinPan 的榜单按比例排前 200 件，掉出榜单多半只是比例排名变了，不一定是成交变少">${x.vol_buy} → 掉出榜单（${esc(x.last_seen.slice(5, 10))} 后）</td>`;
  return `<td class="r num ${x.drop ? "ratio-bad" : ""}">${x.vol_buy} → ${x.vol_now}</td>`;
}

function marksTable(m) {
  const hasLiq = m && m.rows.some((r) => r.liq);
  if (!m) return `<p class="small muted">按现价估值：填了 CSQAQ 令牌后每 3 小时更新一次（没填时用 SkinPan 快照里有的饰品）。</p>`;
  return `<div class="card flat"><div class="row between"><h3>价格变化</h3><span class="small muted">${esc((m.updated_at || "").slice(5, 16))} 更新 · 每 3 小时</span></div>
    <p class="small muted">保护期里卖不了，这里只是让你知道现在值多少：解锁时价格低就先挂高一点或等等，不用急着卖。</p>
    <div class="tablewrap"><table><thead><tr><th>饰品</th><th class="r">件数</th><th class="r">计划到手/件</th><th class="r">现在到手/件</th><th class="r">变化</th><th class="r">Steam 现价</th>${hasLiq ? `<th class="r" title="SkinPan 快照里的成交量：买入时 → 最近一次">成交量</th>` : ""}</tr></thead><tbody>
    ${m.rows.map((r) => `<tr><td class="name">${esc(r.name_zh)}${r.source === "snapshot" ? ` <small class="muted" title="CSQAQ 没有这件，用 SkinPan 快照">快照</small>` : ""}</td><td class="r num">${r.qty}</td>
      <td class="r num">${yuan(r.plan_net_each)}</td><td class="r num">${r.net_each ? yuan(r.net_each) : "—"}</td>
      <td class="r num ${r.change != null && r.change <= -0.08 ? "ratio-bad" : ""}">${r.change == null ? "—" : (r.change >= 0 ? "+" : "") + (r.change * 100).toFixed(1) + "%"}</td>
      <td class="r num">${r.steam_price ? yuan(r.steam_price) : "—"}</td>${hasLiq ? liqCell(r.liq) : ""}</tr>`).join("")}
    </tbody></table></div>${marksLine(m)}
    ${m.rows.some((r) => r.liq && r.liq.drop) ? `<p class="small ratio-bad">标红的饰品成交变少了，解锁后可能要挂几天才卖得掉；进入上架时程序会再查一次 Steam 的成交量。</p>` : ""}</div>`;
}

function activeCard(b) {
  let extra = "";
  if (b.status === "wait") extra = `<p>预计 <b class="mono">${esc(b.unlock_at)}</b> 之后可以出售，${countdown(b.seconds_left)}。</p>`;
  extra += marksLine(b.marks);
  return `<div class="card"><div class="row between"><h2>第 ${b.id} 批 · 目标 ${yuan(b.target_cny)}${b.kind && b.kind !== "skin" ? ` · ${esc(b.kind_label)}` : ""}</h2><span class="tag manual">${esc(b.status_zh)}</span></div>
    ${stepper(b.status)}${extra}
    <div class="row"><button class="btn" data-go="batch?id=${b.id}">打开第 ${b.id} 批</button></div></div>`;
}

function countdown(sec) {
  if (!sec) return "现在就可以上架";
  const d = Math.floor(sec / 86400), h = Math.floor(sec % 86400 / 3600), m = Math.floor(sec % 3600 / 60);
  return `还剩 ${d} 天 ${h} 小时 ${m} 分`;
}

function spark(idx) {
  if (!idx || idx.length < 2) return `<p class="empty">记录两次以上才会出现走势。App 在后台每小时自动记一次市场基准，也可以去“行情”页扫描。</p>`;
  const vals = idx.map((r) => r.median), best = idx.map((r) => r.best);
  const mlo = Math.min(...vals), okBest = best.filter((v) => v >= mlo - 0.08);  // 虚线的异常值不压扁图
  const lo = Math.min(mlo, ...okBest) - 0.01, hi = Math.max(...vals) + 0.01;
  const W = 600, H = 70, x = (i) => 8 + i * (W - 16) / (idx.length - 1), y = (v) => H - 8 - (v - lo) / (hi - lo) * (H - 16);
  const path = (arr) => arr.map((v, i) => (i ? "L" : "M") + x(i).toFixed(1) + " " + y(v).toFixed(1)).join(" ");
  const last = idx[idx.length - 1];
  return `<svg class="spark" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="市场比例走势">
      <path d="${path(vals)}" fill="none" stroke="var(--accent)" stroke-width="2"/>
      <path d="${path(best)}" fill="none" stroke="var(--muted)" stroke-width="1.2" stroke-dasharray="4 4"/>
      <circle cx="${x(idx.length - 1)}" cy="${y(last.median)}" r="3.5" fill="var(--accent)"/></svg>
    <p class="small muted">${esc(idx[0].ts.slice(5, 16))} → ${esc(last.ts.slice(5, 16))}　实线：中位比例（最新 <b class="mono">${r3(last.median)}</b>）　虚线：最低比例（最新 <b class="mono">${r3(last.best)}</b>）　共 ${idx.length} 个点</p>`;
}

// ---------------- 当前批次 ----------------
function stepCard(n, title, mode, body) {
  return `<div class="card step-card ${mode}"><div class="step-head"><h2>${n}. ${esc(title)}</h2>
    <span class="tag ${mode}">${mode === "auto" ? "自动" : "需要你操作"}</span></div>${body}</div>`;
}

function pBatch() {
  const b = S.batch;
  let html = `<div class="page"><div class="page-head"><div><h1>${b ? `第 ${b.id} 批 · 目标 ${yuan(b.target_cny)}${b.kind && b.kind !== "skin" ? ` · ${esc(b.kind_label)}` : ""}` : "新的一批"}</h1>
    <p class="sub">${b ? "每一步完成后点底部按钮进入下一步。随时可以关掉窗口，进度会保存。" : "定一个目标余额，程序自动选饰品、生成购物清单。"}</p></div>
    <div class="row">${b && ["buy", "receive", "wait", "list", "confirm", "sell"].includes(b.status) ? `<button class="btn ghost sm" data-act="step-back" title="回到上一步，已填的件数和价格会保留">← 回到上一步</button>` : ""}
    ${b && b.status === "buy" && !b.lines.some((l) => l.bought_qty > 0) ? `<button class="btn ghost sm" data-act="cancel-batch">取消本批</button>` : ""}
    ${b && ["receive", "wait", "list", "confirm", "sell"].includes(b.status) ? `<button class="btn ghost sm" data-act="end-batch">提前结束本批</button>` : ""}</div></div>
    ${batchTabs()}
    ${stepper(b ? b.status : "plan")}
    ${b && b.carryover && Object.keys(b.carryover).length && ["receive", "wait", "sell"].includes(b.status)
      ? `<div class="note">以前的批次里还有同名饰品没卖出：${Object.entries(b.carryover).map(([k, v]) => `${esc(k)} ${v} 件`).join("、")}。它们如果被下架回到库存，会被算成本批的饰品，库存推算可能多算，请以 Steam 实际情况为准。</div>` : ""}`;
  if (!b) html += viewPlan();
  else html += ({ buy: viewBuy, receive: viewReceive, wait: viewWait, list: viewList, confirm: viewConfirm, sell: viewSell }[b.status] || (() => ""))(b);
  return html + "</div>";
}

// ---- 选饰品 ----
function viewPlan() {
  let html = "";
  if (S.lastDone) {
    const s = S.lastDone.summary;
    html += `<div class="note ok">第 ${S.lastDone.id} 批已完成：现金支出 ${yuan(s.cash)}，到手 ${yuan(s.net)}。${s.unsold
      ? `已卖部分比例 ${r3(s.ratio)}（相当于省下 ${yuan(s.saved)}）；还有 ${s.unsold} 件没卖出或没到货，按全部现金算比例是 <b>${r3(s.cash_ratio)}</b>。`
      : `实际比例 ${r3(s.ratio)}，相当于省下 ${yuan(s.saved)}。`}账本已自动导出（CSV 和 Excel）。</div>`;
    if (S.poor && S.poor.length) {
      html += `<div class="card flat"><h3>这些饰品这次表现不好，要加入黑名单吗？</h3><p class="small muted">加入后，扫描和选饰品都会自动跳过它们。可以在“准备与设置”里移除。</p>
        ${S.poor.map((x) => `<div class="row between" style="border-top:1px solid var(--line);padding-top:8px"><span>${esc(x.name_zh)}　<span class="small muted">${esc(x.reason)}</span></span>
          <button class="btn sm" data-ban="${esc(x.name)}" data-ban-zh="${esc(x.name_zh)}" data-ban-reason="${esc(x.reason)}">拉黑</button></div>`).join("")}</div>`;
    }
  }
  const p = S.plan;
  html += stepCard(1, "定目标", "manual", `
    <p>算出接下来要买的游戏还差多少余额。程序会自动多留 ${S.cfg ? S.cfg.pad_percent : 8}% 余量，应对价格下跌。</p>
    <div class="row">
      <label class="field">目标余额（元）<input type="number" id="target" min="20" step="10" value="${p ? p.target : (S.planTarget || 300)}"></label>
      <label class="field">选饰品引擎<select id="engine">
        <option value="default">默认：SkinPan + Steam 实时复核</option>
        <option value="hangdao" ${p && p.engine === "hangdao" ? "selected" : ""}>开源 steam-hangdao-calc（更保守）</option></select></label>
      <button class="btn primary" data-act="make-plan" ${S.planBusy ? "disabled" : ""} style="align-self:flex-end">${p ? "重新生成" : "生成购物清单"}</button>
    </div>
    ${S.planBusy ? progressBar(S.planBusy) : ""}`);
  if (p) {
    const t = calcTotals(p.lines);
    html += stepCard(2, "确认购物清单", "auto", `
      ${p.notes.map((n) => n.startsWith("⚠") ? `<div class="note">${esc(n)}</div>` : `<p class="small muted">· ${esc(n)}</p>`).join("")}
      ${p.lines.length ? `<div class="tablewrap"><table class="plan"><thead><tr><th>饰品</th><th class="r">件数</th><th class="r">预计单价</th><th class="r opt">Steam 保守价</th><th class="r">到手/件</th><th class="r">比例${p.rank_mode === "risk" ? "" : " ↑"}</th><th class="r" title="${RISK_TIP}">风险调整${p.rank_mode === "risk" ? " ↑" : ""}</th><th class="r" title="Steam 24 小时成交量；括号里是最多买几件：成交量的 1/4，日成交不到 30 的最多 3 件；今天成交量比平时高时按平时的算">24h 成交</th><th class="r" title="${SELL_TIP}">预计卖完</th><th class="r opt">7 日走势</th><th class="r" title="7 天涨跌的标准差，越大越容易在保护期里跌">周波动</th><th class="r opt" title="Steam 成交中位价近 30 天的变化">30 天</th><th></th></tr></thead><tbody>
      ${p.lines.map((l, i) => `<tr><td class="name">${esc(l.name_zh)}${l.unverified ? " *" : ""}<small>${esc(l.name)}</small>${l.why ? `<small class="why">${esc(l.why)}</small>` : ""}</td>
        <td class="r"><input type="number" min="0" step="1" value="${l.qty}" ${l.cap ? `max="${l.cap}"` : ""} data-plan-qty="${i}" style="width:64px"></td>
        <td class="r num">${yuan(l.buy_each)}${l.live ? ` <span class="tag auto" title="SkinPan 换算价 ${yuan(l.buy_est)}">${esc(l.live_src)} 实时</span>` : ""}${depthNote(l)}</td><td class="r num opt">${yuan(l.steam_ref)}</td><td class="r num">${yuan(l.net_each)}</td>
        <td class="r num ${ratioCls(l.ratio)}">${r3(l.ratio)}</td>${riskCell(l)}<td class="r num">${l.vol24 ?? "—"}${l.cap ? `<small class="muted">（≤${l.cap}）</small>` : ""}</td>
        ${sellCell(l)}${trendCell(l.trend_change, l.buy_trend7, l.trend_src)}${sigmaCell(l)}${trend30Cell(l)}
        <td><div class="row"><button class="btn ghost sm" data-plan-del="${i}">删除</button><button class="btn ghost sm" data-ban="${esc(l.name)}" data-ban-zh="${esc(l.name_zh)}" data-ban-plan="${i}">拉黑</button></div></td></tr>`).join("")}
      </tbody></table></div>
      ${skippedBox(p)}
      <div class="row between"><p>预计花费 <b class="mono">${yuan(t.cash)}</b>，到手余额 <b class="mono">${yuan(t.net)}</b>（目标 ${yuan(p.target)}），综合比例 <b class="mono ${ratioCls(t.ratio)}">${r3(t.ratio)}</b></p>
      <button class="btn primary" data-act="create-batch">确认清单，开始下单 →</button></div>`
      : `<p class="note">没有符合条件的饰品。可以在“准备与设置”里放宽条件，或者稍后再试。</p>`}`);
  }
  return html;
}

function calcTotals(lines) {
  let cash = 0, net = 0;
  for (const l of lines) { cash += l.qty * (l.buy_each || 0); net += l.qty * (l.net_each || 0); }
  return { cash, net, ratio: net ? cash / net : null };
}

// 后端的 current 可以写成“阶段⟫项目”（flow.PHASE_SEP），例如“查询 BUFF 实时价⟫P90 | 二西莫夫”；
// 没有阶段前缀时用调用方给的默认阶段名
const PHASE_SEP = "⟫";
function jobPhase(j, fallback) {
  const cur = j.current || "";
  const k = cur.indexOf(PHASE_SEP);
  return k > 0 ? { label: cur.slice(0, k), current: cur.slice(k + 1) } : { label: fallback, current: cur };
}

function paintProgress(pg) {
  const bar = $(".progress i");
  if (bar && pg.total) bar.style.width = Math.round(pg.progress / pg.total * 100) + "%";
  const lab = bar && bar.closest("div").nextElementSibling;
  if (lab) lab.textContent = `${pg.label}${pg.total ? `　${pg.progress}/${pg.total}` : ""}　${pg.current || ""}`;
}

function progressBar(pg) {
  const pct = pg.total ? Math.round(pg.progress / pg.total * 100) : 5;
  return `<div><div class="progress"><i style="width:${pct}%"></i></div>
    <p class="small muted" style="margin-top:6px">${esc(pg.label || "处理中")}${pg.total ? `　${pg.progress}/${pg.total}` : ""}　${esc(pg.current || "")}</p></div>`;
}

// ---- 下单 ----
function viewBuy(b) {
  const lines = b.lines;
  const recorded = lines.filter((l) => l.bought_at).length;
  const hasProfile = S.cfg && S.cfg.steamid64;
  const snapNote = !hasProfile
    ? `<p class="small muted">没有填写 Steam 个人资料链接，收货和成交需要手动核对。<button class="btn link" data-go="setup">去填写</button></p>`
    : !b.has_inventory_snapshot
      ? `<div class="note">还没记录下单前的库存（${esc((b.snapshot && b.snapshot.reason) || "可能是 Steam 限流")}），收货时没法自动核对。请在收到任何饰品之前重试。
          <div class="row" style="margin-top:8px"><button class="btn sm" data-act="snapshot-retry" ${S.busy ? "disabled" : ""}>重新记录库存</button></div></div>`
      : "";
  const plat = buyPlatform();
  return stepCard(2, `在${plat.name}逐件下单`, "manual", `${snapNote}
    <ol class="steps-text"><li>点“打开${plat.name}”，确认名称和磨损一致，买最低价或接近最低价的在售商品。${plat.other ? `想比价可以点“${plat.other}比价”。` : ""}</li>
      <li>付款后，在这里填实际件数和单价，点“记录”。不想买的点“跳过”。</li></ol>
    <div class="note bad"><b>只在平台内付款。</b>任何要你走微信、支付宝私下转账的卖家都不要理。</div>
    <div class="tablewrap"><table><thead><tr><th>饰品</th><th class="r">计划</th><th class="r">${liveSrc() ? liveSrc() + " 现价" : "现价"}</th><th class="r">实际件数</th><th class="r">实际单价</th><th class="r">比例</th><th></th></tr></thead><tbody>
    ${lines.map((l) => {
      const done = !!l.bought_at, skip = done && l.notes === "跳过";
      const dr = !done && S.buyDraft[l.id];
      const q = done ? l.bought_qty : (dr ? dr.qty : l.qty), pr = done ? (l.buy_each ?? "") : (dr ? dr.price : l.plan_buy_each);
      return `<tr class="${skip ? "skip" : done ? "done" : ""}" data-line="${l.id}">
        <td class="name">${esc(l.name_zh)}<small>${esc(l.name)}</small>${buyLinks(l, plat)}</td>
        <td class="r num">${l.qty} × ${yuan(l.plan_buy_each)}</td>
        <td class="r num">${(() => { const bq = S.buffQuotes && S.buffQuotes[l.id]; return bq ? `<span title="在售 ${bq.sell_num} 件">${yuan(bq.price)}</span><small class="muted" style="display:block">比例 ${r3(bq.ratio)}</small>` : "—"; })()}</td>
        <td class="r"><input type="number" min="0" step="1" value="${q}" data-buy-qty style="width:70px"></td>
        <td class="r"><input type="number" min="0" step="0.01" value="${pr}" data-buy-price style="width:84px"></td>
        <td class="r num" data-buy-ratio>${l.plan_net_each ? r3((Number(pr) || 0) / l.plan_net_each) : "—"}</td>
        <td><div class="row"><button class="btn ${done && !skip ? "" : "primary"} sm" data-act="buy-save">${done && !skip ? "已记录 ✓" : "记录"}</button><button class="btn ghost sm" data-act="buy-skip">跳过</button></div></td></tr>`;
    }).join("")}</tbody></table></div>
    ${b.appid === 440 ? `<p class="small muted">BUFF、悠悠的 TF2 价格要登录才能查，程序不登录：单价请按平台上实际付的填。</p>` : liveSrc() ? `<div class="row"><button class="btn sm" data-act="buff-refresh" ${S.busy ? "disabled" : ""}>刷新${liveSrc()}实时价</button>
      <span class="small muted">从${liveSrc()}公开接口查当前在售最低价，不需要登录。</span></div>` : `<p class="small muted">你选的买入平台没有公开价格接口，现价请直接看平台页面。</p>`}
    <div class="row between"><p class="muted">已记录 ${recorded}/${lines.length}。比例按你填的单价和计划时的 Steam 到手额重新计算。</p>
      <button class="btn primary" data-act="buy-done" ${recorded < lines.length ? "disabled" : ""}>下单完成，去收货 →</button></div>`);
}

// ---- 收货 ----
function viewReceive(b) {
  const r = S.receipt;
  const lines = b.lines.filter((l) => l.bought_qty > 0);
  const recMap = {};
  if (r && r.rows) r.rows.forEach((x) => (recMap[x.line_id] = x.received));
  const tip = b.protected
    ? `<p class="note">${esc("Steam 不向外人显示交易保护中的 CS2 物品，程序在保护期这 7 天里数不出收到了几件（2026-11-23 实测）。请对照 Steam 交易记录填写收到的件数；保护期结束、进入上架时，程序会自动再核对一次库存。")}</p>`
    : "";
  return stepCard(3, "在 Steam 完成交易，记录收到几件", "manual", `
    <ol class="steps-text"><li>平台不同，交易方向不同：有的是<b>卖家发报价、你接受</b>；有的是<b>你发起交易请求、卖家接受</b>（平台会帮你打开 Steam 交易页）。</li>
      <li><b>两种都要核对：你这一侧是空的（不付出任何物品），对方那一侧是你买的${b.appid === 440 ? "钥匙" : "饰品"}</b>；按平台提示核对对方的 Steam 昵称、等级、账号年限。只收不出的交易不需要令牌确认。</li>
      <li>在下面填好收到几件${b.protected ? "（默认按买了几件填好，只改没到的那几行）" : "，或者点“检查库存”自动数"}。</li></ol>
    <div class="note bad"><b>你这一侧只要有任何物品，一律拒绝。</b>买东西永远不需要你付出物品。</div>
    ${tip}
    <div class="row"><button class="btn" data-open="https://steamcommunity.com/my/tradeoffers/">打开交易报价</button>
      <button class="btn" data-open="https://steamcommunity.com/my/tradeoffers/sent/">打开已发送的请求</button>
      <button class="btn" data-open="https://steamcommunity.com/my/tradehistory/">打开交易记录</button>
      ${b.protected ? "" : `<button class="btn" data-act="receive-check" ${S.busy ? "disabled" : ""}>检查库存</button>`}
      <button class="btn ghost" data-act="receive-all">全部收到</button></div>
    ${r && !r.auto && !r.hidden ? `<p class="note">${esc(r.reason)}</p>` : ""}
    ${r && r.auto && r.missing ? `<p class="note">还有 ${r.missing} 件没到。卖家可能还没发货，也可能是 Steam 库存接口有延迟，过几分钟再检查一次。</p>` : ""}
    ${r && r.auto && !r.missing ? `<p class="note ok">全部收到。</p>` : ""}
    ${r && r.hints && r.hints.length ? r.hints.map((h) => `<p class="small muted">Steam 显示：${esc(h)}</p>`).join("") : ""}
    <div class="tablewrap"><table><thead><tr><th>${b.appid === 440 ? "物品" : "饰品"}</th><th class="r">买了</th><th class="r">收到</th></tr></thead><tbody>
    ${lines.map((l) => `<tr><td class="name">${esc(l.name_zh)}</td><td class="r num">${l.bought_qty}</td>
      <td class="r"><input type="number" min="0" max="${l.bought_qty}" step="1" value="${recMap[l.id] ?? (b.received_at ? (l.received_qty ?? 0) : l.bought_qty)}" data-recv="${l.id}" data-bought="${l.bought_qty}" data-was="${b.received_at ? (l.received_qty ?? 0) : ""}" style="width:70px"></td></tr>`).join("")}
    </tbody></table></div>
    <div class="row between"><p class="muted">${b.protected ? "确认后开始计算交易保护期：按确认的时刻 + 7 天算，比 Steam 交易记录里每笔的“交易保护将持续至”稍晚，偏保守。" : "TF2 钥匙没有交易保护，确认后直接进入上架。"}</p>
      <button class="btn primary" data-act="receive-done">确认收货 →</button></div>`)
    + (b.protected ? `<div class="card flat"><p class="small"><b>永远不要点 Steam 的“撤销交易”。</b>它会撤回你 7 天内所有带保护的交易，并锁住交易和社区市场 30 天。</p></div>` : "");
}

// ---- 保护期 ----
function viewWait(b) {
  const w = S.waitInfo;
  return marksTable(b.marks) + stepCard(4, "等交易保护期结束", "auto", `
    <p>通过交易得到的 CS2 饰品有大约 7 天保护期，期间不能在 Steam 市场出售。这一周什么都不用做，到期后 App 会发系统通知。</p>
    <div><div class="big" id="cd">${countdown(b.seconds_left)}</div><p class="muted">预计 <span class="mono">${esc(b.unlock_at)}</span> 之后可以出售</p></div>
    <div class="row"><button class="btn" data-act="calendar">添加到系统日历</button>
      <button class="btn" data-act="wait-check" ${S.busy ? "disabled" : ""}>检查库存里是否已可出售</button>
      <button class="btn ghost" data-act="list-start">提前进入上架</button></div>
    ${w && w.inventory_error ? `<p class="note">${esc(w.inventory_error)}</p>` : ""}
    ${w && w.new_items === 0 ? `<p class="muted">公开库存里还看不到这批饰品：Steam 不向外人显示交易保护中的物品，保护结束后才看得到。</p>` : ""}
    ${w && w.new_items ? `<p class="${w.all_marketable ? "note ok" : "muted"}">这批新饰品 ${w.new_items} 件，Steam 标记为可出售的 ${w.marketable} 件。${w.all_marketable ? "已经都能卖了，可以提前上架。" : ""}</p>` : ""}
    <p class="small muted">保护期内价格可能下跌，这是挂刀最主要的成本。选高流动性饰品并分散购买，通常只损失一两个点。</p>`);
}

// ---- 上架 ----
function viewList(b) {
  const sg = S.suggest;
  const lines = b.lines.filter((l) => l.received_qty > 0);
  const byId = {};
  if (sg && sg.rows) sg.rows.forEach((r) => (byId[r.line_id] = r));
  const ic = b.inv_check;
  const icHtml = !b.protected ? "" : !ic ? `<div class="row"><button class="btn sm" data-act="inv-verify" ${S.busy ? "disabled" : ""}>核对库存里的件数</button><span class="small muted">保护期结束后物品回到公开库存，这时能数清楚收到几件。已经挂上市场的不在库存里，所以最好在上架前核对。</span></div>`
    : !ic.ok ? `<p class="note">保护期后核对库存没成功：${esc(ic.reason || "")} <button class="btn link" data-act="inv-verify">再试一次</button></p>`
    : ic.mismatch ? `<div class="note"><b>库存里的件数和收货时记的不一致</b>（${esc(ic.checked_at.slice(5, 16))} 核对）：${ic.rows.filter((r) => r.seen !== r.recorded).map((r) => `${esc(r.name_zh)} 库存里 ${r.seen} 件，你记的是 ${r.recorded} 件`).join("；")}。${ic.still_protected ? `还有 ${ic.still_protected} 件仍在保护中。` : ""}已经挂上市场的不在库存里，会被少算。
        <div class="row" style="margin-top:6px"><button class="btn sm" data-act="inv-apply">按库存更新收到件数</button><button class="btn sm ghost" data-act="inv-verify">重新核对</button></div></div>`
    : `<p class="small muted">✓ ${esc(ic.checked_at.slice(5, 16))} 核对过库存，和收货时记的一致。</p>`;
  return icHtml + stepCard(5, "获取 Steam 实时价，计算建议挂单价", "auto", `
      ${S.busy ? progressBar(S.busy) : ""}
      ${sg && sg.errors && sg.errors.length ? `<p class="note">${sg.errors.length} 件没取到实时价（可能被 Steam 限流），请参考 Steam 市场页自己填写。</p>` : ""}
      <div class="tablewrap"><table><thead><tr><th>饰品</th><th class="r">件数</th><th class="r">最低挂单</th><th class="r">成交中位</th><th class="r" title="Steam 24 小时成交量；括号里是买入时记下的">24h 成交</th><th class="r">挂单价（可改）</th><th class="r">到手/件</th><th class="r">实际比例</th></tr></thead><tbody>
      ${lines.map((l) => {
        const s = byId[l.id] || {};
        const price = l.list_price_each ?? s.price ?? "";
        const ne = price ? netEach(Number(price)) : null;
        return `<tr data-line="${l.id}" data-buy="${l.buy_each || 0}"><td class="name">${esc(l.name_zh)}</td><td class="r num">${l.received_qty}</td>
          <td class="r num">${yuan(s.low)}</td><td class="r num">${yuan(s.median)}</td>
          <td class="r num ${s.liq ? "ratio-bad" : ""}" title="${esc(s.liq || "")}">${s.volume ?? "—"}${s.vol_buy != null ? `<small class="muted">（${s.vol_buy}）</small>` : ""}</td>
          <td class="r"><input type="number" min="0" step="0.01" value="${price}" data-list-price></td>
          <td class="r num" data-net>${yuan(ne)}</td><td class="r num ${ratioCls(ne ? l.buy_each / ne : 0)}" data-ratio>${ne ? r3(l.buy_each / ne) : "—"}</td></tr>`;
      }).join("")}</tbody></table></div>
      <div class="row"><button class="btn sm" data-act="suggest" ${S.busy ? "disabled" : ""}>重新获取实时价</button>
      <span class="small muted">建议价 = 最低挂单价减 0.01 元；最低价明显偏高时改用成交中位价。</span></div>
      ${liqNote(sg)}
      <p class="small muted">用 SEE 批量上架时，<b>在手机确认之前</b>把 Steam 里“等待确认的上架物品”的价格和上表对一遍：差很多多半是 SEE 设置的问题（“price for other items”的上限要改大，见充值手册）。</p>`)
    + stepCard(5, "批量上架", "manual", `
      ${b.multisell_url ? `<div class="note ok"><b>${b.lines.every((l) => l.commodity || !l.received_qty) ? "这批全是" : "这批里有"}“常规物品”（${b.appid === 440 ? "TF2 钥匙" : "武器箱、印花等"}）</b>，可以用 Steam 官方的批量上架页：一次填数量和价格，不用任何插件。
        <div class="row" style="margin-top:6px"><button class="btn sm" data-open="${esc(b.multisell_url)}">打开 Steam 官方批量上架</button><span class="small muted">在你平时的浏览器里打开（需要已登录 Steam）。枪皮、挂件、探员不适用。</span></div></div>` : ""}
      <ol class="steps-text"><li>点“打开我的库存”（在你平时的浏览器里打开，那里装了 SEE），切到 ${b.appid === 440 ? "Team Fortress 2" : "Counter-Strike 2"}。</li>
        <li>勾选这批${b.appid === 440 ? "钥匙" : "饰品"}，用 SEE 的批量出售按钮，按上表价格或“最低价减一分”上架。想更快成交，可以直接卖给最高求购。</li>
        <li>挂好后回到这里，确认上表的挂单价和你实际填的一致。</li></ol>
      <p class="small muted">经验：晚上到凌晨在线人数多，通常成交更快（不是规则）。</p>
      ${b.lines.some((l) => (l.received_qty || 0) >= 3) ? `<p class="small muted">同一件饰品有 3 件以上时，建议<b>错开价格</b>挂（比如每件差 1 分），第二天再看一眼；一次全挂在最低价，被别人压价后会一起排到后面。</p>` : ""}
      <div class="row between"><button class="btn" data-act="open-inventory">打开我的库存</button>
        <button class="btn primary" data-act="list-save">已全部挂好 →</button></div>`);
}

function liqNote(sg) {
  const bad = sg && sg.rows ? sg.rows.filter((r) => r.liq) : [];
  if (!bad.length) return "";
  return `<div class="note"><b>这些饰品成交变少了</b>：${bad.map((r) => `${esc(r.name_zh)}（${esc(r.liq)}${r.days ? `，${r.qty} 件按现在的成交量至少要 ${r.days} 天` : r.volume === 0 ? "，过去 24 小时没有成交" : ""}）`).join("；")}。
    <br>可以挂最低价慢慢等（被压价时下架重挂）；想快点卖，就在 Steam 饰品页看最高求购价，差得不多就直接卖给求购。</div>`;
}

// ---- 手机确认 ----
function viewConfirm() {
  const items = ["打开 Steam 手机 App → 令牌 → 确认", "核对列表里全是我刚挂的饰品", "点了“全部确认”，没有点任何不认识的确认"];
  return stepCard(6, "在 Steam 手机 App 里确认挂单", "manual", `
    ${items.map((t, i) => `<label class="chk"><input type="checkbox" data-confirm-item="${i}"><span>${esc(t)}</span></label>`).join("")}
    <div class="note bad">出现不认识的交易确认，不要点，先检查账号安全。</div>
    <div class="row between"><p class="muted">高流动性饰品一般几分钟到几小时就会卖出。确认后可以先关掉窗口，晚点再来记录成交。</p>
      <button class="btn primary" data-act="confirm" disabled>确认完成 →</button></div>`);
}

// ---- 成交 ----
function viewSell(b) {
  const sg = S.sell;
  const gone = (sg && sg.gone) || {};
  const rows = b.lines.filter((l) => l.received_qty > 0).map((l) => ({
    line_id: l.id, name_zh: l.name_zh, received: l.received_qty, sold: l.sold_qty || 0,
    price: l.sold_price_each ?? l.list_price_each, buy_each: l.buy_each, gone: gone[l.id],
    list: l.list_price_each, net: l.sold_qty ? l.net_total : null }));
  return stepCard(7, "核对成交并记录到手金额", "manual", `
    <p>打开 Steam 市场的“我的市场历史”核对件数。<b>到手金额以钱包明细为准</b>：直接填“到手合计”，程序按 Steam 手续费规则反推买家支付单价（一一对应，没有误差）；填单价也会自动算到手。</p>
    <div class="row"><button class="btn" data-open="https://steamcommunity.com/market/#tab_myhistory">打开市场历史</button>
      <button class="btn" data-open="https://store.steampowered.com/account/history/">打开钱包明细</button>
      <button class="btn" data-act="sell-guess" ${S.busy ? "disabled" : ""}>查看库存里还剩几件</button>
      ${sg && sg.auto ? `<button class="btn ghost" data-act="sell-use-gone">把“已不在库存”的件数填进去</button>` : ""}</div>
    ${sg && sg.auto ? `<p class="note">“已不在库存”包含<b>还挂着没卖出</b>的饰品，只是卖出件数的上限。请以市场历史为准填写“已卖”。</p>` : ""}
    ${sg && sg.reason ? `<p class="note">${esc(sg.reason)}</p>` : ""}
    <div class="tablewrap"><table><thead><tr><th>饰品</th><th class="r">共</th><th class="r">已不在库存</th><th class="r">已卖</th><th class="r">挂单价</th><th class="r">成交单价（买家支付）</th><th class="r">到手合计</th><th class="r">实际比例</th></tr></thead><tbody>
    ${rows.map((r) => {
      const net = r.net ?? (r.price && r.sold ? Math.round(netEach(Number(r.price)) * r.sold * 100) / 100 : null);
      return `<tr data-line="${r.line_id}" data-buy="${r.buy_each || 0}" data-gone="${r.gone ?? ""}" data-list="${r.list ?? ""}" data-src="${r.net != null ? "net" : "price"}"><td class="name">${esc(r.name_zh)}</td><td class="r num">${r.received}</td>
        <td class="r num muted">${r.gone ?? "—"}</td>
        <td class="r"><input type="number" min="0" max="${r.received}" step="1" value="${r.sold}" data-sold data-max="${r.received}" style="width:70px"></td>
        <td class="r"><div class="row" style="justify-content:flex-end"><input type="number" min="0" step="0.01" value="${r.list ?? ""}" data-relist-price style="width:86px"><button class="btn ghost sm" data-act="relist">改价</button></div></td>
        <td class="r"><input type="number" min="0" step="0.01" value="${r.price ?? ""}" data-sold-price><div class="small" data-price-hint></div></td>
        <td class="r"><input type="number" min="0" step="0.01" value="${net ?? ""}" data-net-input style="width:96px"></td>
        <td class="r num" data-ratio>—</td></tr>`;
    }).join("")}</tbody></table></div>
    <p class="small muted">中途在 Steam 改过价：在“挂单价”里改成新价、点“改价”（不查 Steam，之后的挂单监控按新价比较）。同一行几件卖的价不一样时，填到手合计就行，单价会显示平均值。</p>
    <div class="row between"><p class="muted" id="sellTotal"></p>
      <div class="row"><button class="btn" data-act="sell-save">先保存，稍后再记</button><button class="btn primary" data-act="sell-finish">标记本批完成</button></div></div>`)
    + watchCard();
}

function watchCard() {
  const w = S.watch;
  return `<div class="card"><div class="row between"><h2>挂单监控</h2><span class="tag auto">自动 · 每 30 分钟</span></div>
    <p class="small muted">App 开着时，每 30 分钟检查一次：你的挂单有没有被别人压价、有没有饰品回到库存（没上架或被下架），以及这件饰品最近 24 小时的成交量。有变化会发系统通知。
      Steam 的公开数据看不到“你的挂单是否卖出”，所以最终成交仍以“我的市场历史”为准。</p>
    <div class="row"><button class="btn sm" data-act="watch" ${S.busy ? "disabled" : ""}>现在检查</button>
      ${w ? `<span class="small muted">上次检查：${esc(w.checked_at)}</span>` : ""}</div>
    ${w && w.inventory_error ? `<p class="note">${esc(w.inventory_error)}</p>` : ""}
    ${w ? (w.rows.length ? `<div class="tablewrap"><table><thead><tr><th>饰品</th><th class="r">未卖</th><th class="r">你的挂单价</th><th class="r">当前最低</th><th>状态</th><th class="r">24h 成交</th><th class="r">在库存</th></tr></thead><tbody>
      ${w.rows.map((r) => `<tr data-watch="${r.line_id}"><td class="name">${esc(r.name_zh)}</td><td class="r num">${r.unsold}</td>
        <td class="r num">${yuan(r.list_price)}</td>
        <td class="r num">${yuan(r.low)}</td>
        <td>${r.error ? `<span class="tag grey">没取到价格</span>` : r.undercut ? `<span class="tag bad">被压价</span>` : `<span class="tag auto">仍是最低</span>`}</td>
        <td class="r num">${r.volume ?? "—"}</td><td class="r num">${r.in_inventory ?? "—"}</td></tr>`).join("")}</tbody></table></div>
      ${w.rows.some((r) => r.undercut) ? `<p class="note">被压价的挂单可能卖不动。可以在 Steam 撤下后按新的最低价重挂，再在上面成交表的“挂单价”里改成新价、点“改价”（之后的检查按新价比较）。</p>` : ""}`
      : `<p class="muted">没有待卖出的挂单。</p>`) : ""}
  </div>`;
}

after.batch = () => {
  if (S.batch && S.batch.status === "sell") { $$("tr[data-line]").forEach(sellRowHints); updateSellTotal(); }
};

// 成交表一行：实际比例、“平均”标记、成交价和挂单价不一致的提示
function sellRowHints(tr) {
  const sold = Number($("[data-sold]", tr)?.value || 0), price = Number($("[data-sold-price]", tr)?.value || 0);
  const net = Number($("[data-net-input]", tr)?.value || 0), buy = Number(tr.dataset.buy), list = Number(tr.dataset.list || 0);
  const per = sold && net ? net / sold : 0;
  const rc = $("[data-ratio]", tr);
  if (rc) { rc.textContent = per ? r3(buy / per) : "—"; rc.className = "r num " + ratioCls(per ? buy / per : 0); }
  const hint = $("[data-price-hint]", tr);
  if (!hint) return;
  const avg = sold > 1 && net > 0 && !priceForNet(net, sold).exact;
  const diff = !avg && sold && price && list && Math.abs(price - list) >= 0.005;
  hint.innerHTML = (avg ? `<span class="tag grey">平均</span>` : "")
    + (diff ? `<span class="tag manual">和挂单价 ${yuan(list)} 不一样</span> <button class="btn ghost sm" data-act="relist-from-sale">改过价：把挂单价改成 ${yuan(price)}</button>` : "");
}

function updateSellTotal() {
  let net = 0, cost = 0;
  $$("tr[data-line]").forEach((tr) => {
    const sold = Number($("[data-sold]", tr)?.value || 0), n = Number($("[data-net-input]", tr)?.value || 0);
    if (sold && n) { net += n; cost += Number(tr.dataset.buy) * sold; }
  });
  const el = $("#sellTotal");
  if (el) el.innerHTML = net ? `到手合计 <b class="mono">${yuan(net)}</b>，实际比例 <b class="mono ${ratioCls(cost / net)}">${r3(cost / net)}</b>` : "";
}

// ---------------- 行情 ----------------
function indexCard() {
  const D = S.index;
  const ranges = [[7, "7 天"], [30, "30 天"], [90, "90 天"], [0, "全部"]];
  const btns = ranges.map(([v, t]) => `<button class="btn sm ${S.indexDays === v ? "primary" : "ghost"}" data-index-days="${v}">${t}</button>`).join("");
  // 默认看“市场基准”（固定样本，不随设置变化）；基准还没攒够点时先看自己的扫描记录
  const basket = D ? (S.indexSeries ? S.indexSeries === "basket" : D.basket.points.length >= 2) : true;
  const d = D ? (basket ? D.basket : D) : null;
  const sw = [["basket", "市场基准"], ["scan", "我的筛选"]].map(([v, t]) =>
    `<button class="btn sm ${(basket ? "basket" : "scan") === v ? "primary" : "ghost"}" data-index-series="${v}">${t}</button>`).join("");
  const rule = basket ? `<p class="small muted">市场基准的口径固定为：${esc(D ? D.basket_rule : "")}。App 在后台运行时每小时记一个点，你改设置不会让曲线跳变。</p>`
    : `<p class="small muted">“我的筛选”是每次扫描按你当前设置复核过的比例；改了价格区间或平台，曲线会跟着跳，适合看自己能买到的价位。</p>`;
  const head = `<div class="row between"><h2>挂刀指数</h2><div class="row">${sw}<span style="width:8px"></span>${btns}</div></div>`;
  if (!d || d.points.length < 2) {
    return `<div class="card">${head}
      <p class="empty">${basket ? "市场基准由后台每小时自动记录，开着 App（关掉窗口也行）攒两个点就能看到走势。" : "每次扫描（包括后台自动扫描）记一个点；但 Steam 复核成功不足 3 件的扫描（比如被限流）不记，免得未复核的数据带偏走势。可以先看“市场基准”。"}</p>${rule}</div>`;
  }
  const st = d.stats;
  const trend = st.vs_avg < -0.005 ? `<span class="ratio-good">比平均低 ${Math.abs(st.vs_avg).toFixed(3)}，是倒余额的好时机</span>`
    : st.vs_avg > 0.005 ? `<span class="ratio-meh">比平均高 ${st.vs_avg.toFixed(3)}，不急的话可以再等等</span>` : `和平均水平差不多`;
  return `<div class="card">${head}
    <div class="grid g4">
      <div class="stat"><span>最新中位比例</span><b>${r3(st.latest)}</b></div>
      <div class="stat"><span>区间平均</span><b>${r3(st.avg)}</b></div>
      <div class="stat"><span>区间中位最低</span><b>${r3(st.low)}</b></div>
      <div class="stat"><span>区间最高</span><b>${r3(st.high)}</b></div>
    </div>
    <p>${trend}</p>
    ${indexChart(d.points)}
    ${st.weekday && st.weekday.length > 1 ? `<p class="small muted">按星期的平均中位比例：${st.weekday.map((w) => `${w.day} <b class="mono">${r3(w.avg)}</b>`).join("　")}</p>` : ""}
    ${rule}
  </div>`;
}

// 整齐的刻度步长：让纵轴大约 4–6 格
function niceStep(span) {
  for (const s of [0.005, 0.01, 0.02, 0.025, 0.05, 0.1, 0.2]) if (span / s <= 6) return s;
  return 0.5;
}

function indexChart(pts) {
  const W = 760, H = 220, L = 46, R = 12, T = 12, B = 28;
  const ts = pts.map((p) => new Date(p.ts.replace(" ", "T")).getTime());
  // 纵轴只按中位线定范围：最低比例那条虚线偶尔有异常值，会把整张图压扁；超出范围的部分裁掉
  const meds = pts.map((p) => p.median);
  const mlo = Math.min(...meds);
  const bests = pts.map((p) => p.best).filter((v) => v >= mlo - 0.08);  // 比中位线低 0.08 以上的当作异常值，不撑大纵轴
  let lo = Math.min(mlo, ...bests), hi = Math.max(...meds);
  const padv = Math.max(0.01, (hi - lo) * 0.25); lo -= padv; hi += padv;
  const step = niceStep(hi - lo); lo = Math.floor(lo / step) * step; hi = Math.ceil(hi / step) * step;
  const t0 = ts[0], t1 = ts[ts.length - 1] === t0 ? t0 + 1 : ts[ts.length - 1];
  const x = (t) => L + (t - t0) / (t1 - t0) * (W - L - R), y = (v) => T + (hi - v) / (hi - lo) * (H - T - B);
  const line = (key) => pts.map((p, i) => (i ? "L" : "M") + x(ts[i]).toFixed(1) + " " + y(p[key]).toFixed(1)).join(" ");
  const area = line("median") + ` L${x(ts[ts.length - 1]).toFixed(1)} ${H - B} L${x(t0).toFixed(1)} ${H - B} Z`;
  const ticks = [];
  for (let v = lo; v <= hi + step / 2; v += step) { ticks.push(`<line x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}" stroke="var(--line)"/><text x="${L - 6}" y="${y(v) + 4}" text-anchor="end" font-size="11" fill="var(--muted)">${v.toFixed(step < 0.01 ? 3 : 2)}</text>`); }
  const fmt = (t) => { const d = new Date(t); return `${d.getMonth() + 1}/${d.getDate()}`; };
  const xt = [t0, (t0 + t1) / 2, t1].map((t, i) => `<text x="${x(t)}" y="${H - 8}" text-anchor="${["start", "middle", "end"][i]}" font-size="11" fill="var(--muted)">${fmt(t)}</text>`).join("");
  const last = pts[pts.length - 1];
  return `<svg viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;display:block" role="img" aria-label="挂刀指数走势">
    ${ticks.join("")}
    <path d="${area}" fill="var(--accent-soft)"/>
    <path d="${line("median")}" fill="none" stroke="var(--accent)" stroke-width="2"/>
    <defs><clipPath id="idxClip"><rect x="${L}" y="${T}" width="${W - L - R}" height="${H - T - B}"/></clipPath></defs>
    <path d="${line("best")}" clip-path="url(#idxClip)" fill="none" stroke="var(--muted)" stroke-width="1.3" stroke-dasharray="4 4"/>
    <circle cx="${x(ts[ts.length - 1])}" cy="${y(last.median)}" r="4" fill="var(--accent)"/>
    ${xt}</svg>
    <p class="small muted">实线：中位比例　虚线：最低比例　共 ${pts.length} 个点。数值越低，同样的现金换到的余额越多。</p>`;
}

const KIND_LABEL = { skin: "CS2 饰品", case: "CS2 武器箱", tf2key: "TF2 钥匙" };
const KIND_SUB = {
  skin: "从 SkinPan 取 BUFF 高流动性候选，再逐个用 Steam 人民币实时价复核（每件约 3.5 秒，避免被限流）。",
  case: "从 BUFF / 悠悠公开接口取 40 个在售武器箱的买入价，再逐个用 Steam 实时价复核（约 3–4 分钟）。和饰品一样有 7 天交易保护。",
  tf2key: "TF2 钥匙：Steam 实时价 + 你填的平台买入价。交易来的钥匙没有交易保护，收到就能上架。",
};
const scanKind = () => (S.scan && S.scan.kind) || (S.cfg && S.cfg.scan_kind) || "skin";

function tf2Card(c, rows) {
  const r = rows && rows[0];
  return `<div class="card"><h2>TF2 钥匙</h2>
    <p class="small muted">BUFF、悠悠的 TF2 价格要登录才能查，程序不登录，所以买入价请你在平台上看一眼填进来（填一次会记住）。只在第三方平台买：Steam 商店（Mann Co.）买的钥匙 7 天不能交易。</p>
    <div class="row"><label class="field">平台上的买入价（元/把）<input type="number" id="tf2Buy" min="0.1" step="0.01" value="${c.tf2_key_buy_cny ?? ""}" placeholder="例如 11.50"></label>
      <button class="btn" data-act="tf2-save" style="align-self:flex-end">保存并计算</button>
      <button class="btn ghost" data-open="https://buff.163.com/market/tf2#game=tf2&page_num=1&search=Mann%20Co.%20Supply%20Crate%20Key" style="align-self:flex-end">打开 BUFF 看价格</button></div>
    ${r ? `<div class="grid g4" style="margin-top:12px">
      <div class="stat"><span>Steam 价（保守）</span><b>${yuan(r.steam_ref)}</b><span>日成交 ${(r.steam_vol_24h || 0).toLocaleString()}</span></div>
      <div class="stat"><span>卖出到手/把</span><b>${yuan(r.net_each_cny)}</b></div>
      <div class="stat"><span>比例（按你填的价）</span><b class="${ratioCls(r.verified_ratio)}">${r.verified_ratio ? r3(r.verified_ratio) : "—"}</b>${r.needs_price ? `<span class="ratio-meh">先填买入价</span>` : ""}</div>
      <div class="stat"><span>海外参考价</span><b>${r.ref_buy_cny ? yuan(r.ref_buy_cny) : "—"}</b><span>${r.ref_ratio ? "比例约 " + r3(r.ref_ratio) + " · 仅供参考" : "仅供参考"}</span></div></div>
      <div class="row between" style="margin-top:12px"><p class="small muted">没开 Steam 手机令牌满 7 天的账号，交易可能被 Steam 暂挂最多 15 天。</p>
        <button class="btn primary" data-act="plan-from-scan" ${r.needs_price ? "disabled" : ""}>用 TF2 钥匙开新批次 →</button></div>` : `<p class="small muted" style="margin-top:8px">点右上角“扫描”取 Steam 实时价。</p>`}</div>`;
}

function pMarket() {
  const s = S.scan, c = S.cfg || {};
  const kind = scanKind();
  if (kind === "tf2key") {
    return `<div class="page">
    <div class="page-head"><div><h1>行情</h1><p class="sub">${KIND_SUB[kind]}</p></div>
      <div class="row"><select id="scanKind" title="倒什么">${Object.entries(KIND_LABEL).map(([k, v]) => `<option value="${k}" ${k === kind ? "selected" : ""}>${v}</option>`).join("")}</select>
      <button class="btn primary" data-act="scan" ${s.running ? "disabled" : ""}>${s.running ? "查询中…" : "扫描"}</button></div></div>
    ${s.prog ? progressBar(s.prog) : ""}
    ${tf2Card(c, s.rows && s.rows[0] && s.rows[0].kind === "tf2key" ? s.rows : null)}
    ${eventsBoard(S.events, false)}
  </div>`;
  }
  return `<div class="page">
    <div class="page-head"><div><h1>行情</h1><p class="sub">${KIND_SUB[kind]}</p></div>
      <div class="row"><select id="scanKind" title="倒什么">${Object.entries(KIND_LABEL).map(([k, v]) => `<option value="${k}" ${k === kind ? "selected" : ""}>${v}</option>`).join("")}</select>
      ${kind === "skin" ? `<select id="scanLimit">${[[15, "约 1 分钟"], [25, "约 1.5 分钟"], [40, "约 2.5 分钟"]].map(([v, t]) => `<option value="${v}" ${Number((S.cfg && S.cfg.scan_limit) || 25) === v ? "selected" : ""}>复核 ${v} 件（${t}）</option>`).join("")}</select>` : ""}
      <button class="btn primary" data-act="scan" ${s.running ? "disabled" : ""}>${s.running ? "扫描中…" : "扫描"}</button></div></div>
    ${indexCard()}
    ${histStatusLine(S.histStatus)}
    <p class="small muted">当前条件：${kind === "case" ? `武器箱 Steam 价 ≥ ¥${c.case_min_steam ?? 2}（Steam 手续费两部分各最低 1 分，便宜的箱子到手缩水很多）` : `单价 ¥${c.min_price_cny}–¥${c.max_price_cny}`}，比例 ${c.min_ratio}–${c.max_ratio}，Steam 24h 成交 ≥ ${c.min_steam_volume_24h}。<button class="btn link" data-go="setup">修改</button></p>
    ${s.prog ? progressBar(s.prog) : ""}
    ${s.rows === null ? (s.running ? "" : `<div class="card flat empty">还没有扫描。点右上角“扫描”。</div>`) : s.rows.length === 0 ? `<div class="card flat empty">没有符合条件的饰品。可以放宽条件，或者稍后再试。</div>` : `
    ${s.rows.some((r) => r.unverified) ? `<p class="note">带 * 的饰品因为 Steam 限流没能实时复核，用的是 SkinPan 的数据（成交量为估计值），下单前请在 Steam 市场页看一眼。</p>` : ""}
    <div class="tablewrap"><table class="scan"><thead><tr><th></th><th>饰品</th><th class="r">第三方价</th><th class="r opt">Steam 保守价</th><th class="r">到手</th><th class="r">比例</th><th class="r">24h 成交</th><th class="r">7 日走势</th><th class="r" title="7 天涨跌的标准差，越大越容易在保护期里跌。来源是 Steam 价格历史（近 90 天）；带 ~ 的来自 SkinPan 近 7 天走势，噪声更大">周波动</th><th class="r" title="Steam 成交中位价近 30 天的变化">30 天</th></tr></thead><tbody>
    ${s.rows.map((r, i) => `<tr><td><input type="checkbox" data-pick="${i}" ${s.selected.has(i) ? "checked" : ""} aria-label="选择"></td>
      <td class="name">${esc(r.name_zh)}${r.unverified ? " *" : ""}<small>${esc(r.name)}</small>
        <div class="row tight"><button class="btn link sm" data-open="${esc(r.buff_url)}">BUFF</button><button class="btn link sm" data-open="${esc(r.steam_url)}">Steam</button><button class="btn link sm" data-ban="${esc(r.name)}" data-ban-zh="${esc(r.name_zh)}" data-ban-scan="${i}">拉黑</button></div></td>
      <td class="r num">${yuan(r.buy_cny)}</td><td class="r num opt">${yuan(r.steam_ref)}</td><td class="r num">${yuan(r.net_each_cny)}</td>
      <td class="r num ${ratioCls(r.verified_ratio)}">${r3(r.verified_ratio)}</td><td class="r num">${r.unverified ? "~" : ""}${r.steam_vol_24h ?? "—"}</td>
      <td class="r num ${r.trend_change == null ? "muted" : ""}" ${r.trend_change == null ? `title="没有走势数据（武器箱、TF2 钥匙没有）"` : ""}>${r.trend_change == null ? "—" : (r.trend_change * 100).toFixed(1) + "%"}</td>
      ${sigmaCell(r)}
      <td class="r num">${r.hist && r.hist.trend30 != null ? (r.hist.trend30 >= 0 ? "+" : "") + (r.hist.trend30 * 100).toFixed(1) + "%" : "—"}</td></tr>`).join("")}
    </tbody></table></div>
    <div class="row between"><p class="small muted">比例 = 第三方价 ÷ Steam 到手额；Steam 价取最低挂单价和 24h 成交中位价中较低的一个。</p>
      <button class="btn primary" data-act="plan-from-scan">${s.selected.size ? `用选中的 ${s.selected.size} 种开新批次` : "用这些结果开新批次"} →</button></div>`}
    ${eventsBoard(S.events, false)}
  </div>`;
}

// ---------------- 愿望单 ----------------
function adviceCard(a, compact) {
  const cls = a.level === "bad" ? "note bad" : a.level === "warn" ? "note" : "note ok";
  const sale = a.sale;
  return `<div class="card"><div class="row between"><h2>什么时候开始倒余额</h2>
      ${sale ? `<span class="tag ${sale.status === "ongoing" ? "auto" : "manual"}">${esc(sale.name)} · ${sale.status === "ongoing" ? "进行中" : `还有 ${sale.days_to_start} 天`}</span>` : ""}</div>
    ${sale && a.deadline && sale.status !== "ongoing" ? `<div class="grid g4">
      <div class="stat"><span>${esc(sale.name)}开始</span><b>${esc(sale.start_local_time || sale.start.slice(5))}</b></div>
      <div class="stat"><span>最晚开始倒余额</span><b class="${a.days_to_deadline < 0 ? "ratio-bad" : a.days_to_deadline <= 14 ? "ratio-meh" : ""}">${esc(a.deadline.slice(5))}</b></div>
      <div class="stat"><span>距离最晚日期</span><b>${a.days_to_deadline} 天</b></div>
      <div class="stat"><span>大促前还需倒（按史低）</span><b>${yuan(a.need_sale)}</b></div></div>` : ""}
    <div class="${cls}">${a.lines.map((l) => `<div>${esc(l)}</div>`).join("")}</div>
    ${!compact && a.order && a.order.rows.length ? orderTable(a.order) : ""}
    <p class="small muted">最晚日期 = 大促开始 − 交易保护期 ${a.protection_days} 天 − 准备 ${a.buffer_days} 天。${compact ? `<button class="btn link" data-go="wishlist">去愿望单</button>` : ""}</p></div>`;
}

const ORDER_ROWS = 6;  // 收起时显示前这么多行，其余在框里滚动

// 收起时的高度按实际行高算（说明换行时行会变高），刚好露出表头 + 前 ORDER_ROWS 行
function fitOrderBox() {
  const box = document.querySelector(".order-scroll");
  if (!box) return;
  const row = box.querySelectorAll("tbody tr")[ORDER_ROWS - 1];
  if (row) box.style.maxHeight = Math.ceil(row.getBoundingClientRect().bottom - box.getBoundingClientRect().top + box.scrollTop + 1) + "px";
}
window.addEventListener("resize", fitOrderBox);

function orderTable(o) {
  const open = !!S.orderOpen;  // 默认收起：固定高度、可滚动；展开后显示全部
  const many = o.rows.length > ORDER_ROWS;
  return `<div class="row between" style="margin-top:14px"><h3 style="margin:0">购买顺序建议 <span class="small muted">${o.rows.length} 个游戏</span></h3>
    ${many ? `<div class="row tight">${open ? `<button class="btn ghost sm" data-act="order-collapse">收起</button>` : `<button class="btn ghost sm" data-act="order-expand">展开</button>`}</div>` : ""}</div>
    <p class="small muted">已在或接近史低（不高于史低 5%）的现在就买；其余等${o.sale ? esc(o.sale) : "大促"}，按能省多少排；没有史低数据的无法判断，排在最后。</p>
    <div class="grid g3">
      <div class="stat"><span>现在可用（钱包）</span><b>${yuan(o.wallet)}</b></div>
      <div class="stat"><span>大促前到账${o.arrival_eta ? `（约 ${esc(o.arrival_eta.slice(5))}）` : ""}</span><b>${o.counts_arrival ? yuan(o.incoming) : "—"}</b></div>
      <div class="stat"><span>大促时可用</span><b>${yuan(o.budget)}</b></div></div>
    <div class="tablewrap ${many && !open ? "order-scroll" : ""}" id="orderBox"><table><thead><tr><th>#</th><th>游戏</th><th>什么时候买</th><th class="r">预计花费</th><th>说明</th><th class="r">用哪笔钱</th></tr></thead><tbody>
    ${o.rows.map((r, i) => `<tr class="${r.fits ? "" : "skip"}"><td class="num">${i + 1}</td><td class="name">${esc(r.name)}</td>
      <td><span class="tag ${r.when === "now" ? "auto" : r.when === "sale" ? "manual" : "grey"}">${{ now: "现在买", sale: "等大促", unknown: "无法判断" }[r.when]}</span></td>
      <td class="r num">${yuan(r.cost)}</td><td class="small">${esc(r.why)}</td><td class="r small">${r.fits ? (r.pool === "now" ? "钱包 ✓" : "大促时 ✓") : `<span class="ratio-bad">不够</span>`}</td></tr>`).join("")}
    </tbody></table></div>
    ${o.short > 0 ? `<p class="small">按这个顺序，预算还差 <b>${yuan(o.short)}</b>（标灰的几项）。</p>` : `<p class="small">预算够买完全部，还剩 ${yuan(o.left)}。</p>`}`;
}

// ---- 价格历史图（愿望单详情）：参考 SteamDB——区间按钮、拖选放大、悬停浮窗、阶梯下降的史低线 ----
const PC_RANGES = [["6m", 182], ["1y", 365], ["3y", 1096], ["6y", 2192], ["9y", 3288], ["全部", 0]];
const PC = { W: 760, H: 260, L: 54, R: 14, T: 14, B: 30 };
// 窄窗口用更窄的画布：SVG 按宽度等比缩放，画布窄一些，文字缩得就没那么小
const chartW = () => (window.innerWidth < 900 ? 560 : 760);
const tsMs = (s) => new Date(String(s).replace(" ", "T")).getTime();
const fmtDay = (t) => { const d = new Date(t); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`; };

function priceData(itad, snaps) {
  const src = (itad && itad.length)
    ? itad.map((p) => ({ t: tsMs(p.ts), v: p.price, cut: p.cut || 0 }))
    : (snaps || []).map((p) => ({ t: tsMs(p.ts), v: p.price, cut: p.discount || 0 }));
  src.sort((a, b) => a.t - b.t);
  let run = Infinity;
  for (const p of src) { run = Math.min(run, p.v); p.low = run; }  // 截至这一刻的史低：每出现新低降一级
  return src;
}
function stepAt(pts, t) {  // 最后一个 t_i <= t 的下标（二分）
  let lo = 0, hi = pts.length - 1, ans = -1;
  while (lo <= hi) { const m = (lo + hi) >> 1; if (pts[m].t <= t) { ans = m; lo = m + 1; } else hi = m - 1; }
  return ans;
}
function niceMoney(span) {
  for (const s of [1, 2, 5, 10, 20, 25, 50, 100, 200, 500, 1000]) if (span / s <= 6) return s;
  return 2000;
}

function priceChart(itad, snaps, current) {
  const pts = priceData(itad, snaps);
  S.pcArgs = [itad, snaps, current];
  if (!pts.length || (!(itad && itad.length) && pts.length < 2)) {
    return `<p class="empty">价格记录还不够画曲线。${itad && itad.length ? "" : "设置 ITAD Key 后可以看到完整历史；"}程序每天会自动记一次价格。</p>`;
  }
  const now = Date.now(), first = pts[0].t;
  const st = S.pc || (S.pc = { range: "全部", zoom: null });
  let a, b = now;
  if (st.zoom) [a, b] = st.zoom;
  else { const days = (PC_RANGES.find((r) => r[0] === st.range) || PC_RANGES[5])[1]; a = days ? Math.max(first, now - days * 864e5) : first; }
  if (b - a < 864e5) b = a + 864e5;
  PC.W = chartW();
  const { W, H, L, R, T, B } = PC;
  const i0 = Math.max(0, stepAt(pts, a));
  const vis = pts.slice(i0).filter((p) => p.t <= b);
  const vmax = Math.max(...vis.map((p) => p.v), current || 0, 1);
  const step = niceMoney(vmax * 1.1 / 1);
  const hi = Math.ceil(vmax * 1.08 / step) * step, lo = 0;
  const x = (t) => L + (Math.min(Math.max(t, a), b) - a) / (b - a) * (W - L - R);
  const y = (v) => T + (hi - v) / (hi - lo) * (H - T - B);
  const path = (key) => {
    let d = `M${x(a).toFixed(1)} ${y(vis[0][key]).toFixed(1)}`;
    for (const p of vis.slice(1)) d += `H${x(p.t).toFixed(1)}V${y(p[key]).toFixed(1)}`;
    return d + `H${x(b).toFixed(1)}`;
  };
  const grid = [];
  for (let v = lo; v <= hi + 0.001; v += step) {
    grid.push(`<line x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}" stroke="var(--line)"/><text x="${L - 6}" y="${y(v) + 4}" text-anchor="end" font-size="11" fill="var(--muted)">¥${v}</text>`);
  }
  const span = (b - a) / 864e5;
  const fmtX = (t) => { const d = new Date(t); return span > 1500 ? `${d.getFullYear()}` : span > 120 ? `${d.getFullYear()}/${d.getMonth() + 1}` : `${d.getMonth() + 1}/${d.getDate()}`; };
  const xt = [0, 0.25, 0.5, 0.75, 1].map((f, i) => { const t = a + (b - a) * f; return `<text x="${x(t)}" y="${H - 9}" text-anchor="${i === 0 ? "start" : i === 4 ? "end" : "middle"}" font-size="11" fill="var(--muted)">${fmtX(t)}</text>`; }).join("");
  const area = path("v") + `V${y(0)}H${x(a)}Z`;
  S.pcView = { pts, a, b, hi, lo, current };
  const btns = PC_RANGES.map(([k]) => `<button class="btn sm ${!st.zoom && st.range === k ? "primary" : "ghost"}" data-pc-range="${k}">${k}</button>`).join("");
  const overall = pts[pts.length - 1].low;
  return `<div class="row between"><div class="row">${btns}${st.zoom ? `<button class="btn sm" data-act="pc-reset">重置缩放</button>` : ""}</div>
      <span class="small muted">在图上按住拖动可以放大某一段，双击还原</span></div>
    <div class="pc-wrap"><svg id="priceSvg" viewBox="0 0 ${W} ${H}" role="img" aria-label="价格历史" tabindex="-1">
      ${grid.join("")}
      <path d="${area}" fill="var(--pc-price-soft)"/>
      <path d="${path("v")}" fill="none" stroke="var(--pc-price)" stroke-width="2"/>
      <path d="${path("low")}" fill="none" stroke="var(--pc-low)" stroke-width="1.8" stroke-dasharray="6 4"/>
      ${xt}
      <line id="pcCross" x1="0" x2="0" y1="${T}" y2="${H - B}" stroke="var(--muted)" stroke-width="1" visibility="hidden"/>
      <circle id="pcDot" r="4" fill="var(--pc-price)" visibility="hidden"/>
      <circle id="pcLowDot" r="3.5" fill="var(--pc-low)" visibility="hidden"/>
      <rect id="pcSel" y="${T}" height="${H - T - B}" fill="var(--accent-soft)" opacity=".55" visibility="hidden"/>
      <rect id="pcHit" x="${L}" y="${T}" width="${W - L - R}" height="${H - T - B}" fill="transparent" style="cursor:crosshair"/>
    </svg><div id="pcTip" class="pc-tip" hidden></div></div>
    ${vis.length <= 1 ? `<p class="small muted">这段时间价格没有变化。可以换一个更长的区间看看。</p>` : ""}
    <p class="small muted"><span class="lg" style="background:var(--pc-price)"></span>现价（${itad && itad.length ? `IsThereAnyDeal，Steam 国区，共 ${pts.length} 次变价` : `程序自己记录，共 ${pts.length} 次`}）
      <span class="lg dash" style="border-color:var(--pc-low)"></span>史低（每创一次新低降一级，当前 ${yuan(overall)}）</p>`;
}

function bindPriceChart() {
  const svg = $("#priceSvg"), V = S.pcView;
  if (!svg || !V) return;
  const { W, H, L, R, T, B } = PC;
  const hit = $("#pcHit", svg), tip = $("#pcTip"), cross = $("#pcCross", svg), dot = $("#pcDot", svg), ldot = $("#pcLowDot", svg), sel = $("#pcSel", svg);
  const tAt = (ev) => { const r = svg.getBoundingClientRect(); const px = (ev.clientX - r.left) / r.width * W; return V.a + Math.min(1, Math.max(0, (px - L) / (W - L - R))) * (V.b - V.a); };
  const xOf = (t) => L + (t - V.a) / (V.b - V.a) * (W - L - R), yOf = (v) => T + (V.hi - v) / (V.hi - V.lo) * (H - T - B);
  // 拖选状态只挂在这张图自己的元素上（Pointer Events + 指针捕获），不再挂 window 级监听：
  // 以前在页面别处点一下就会把 window 上的 mouseup 监听“用掉”，之后拖选就停不下来
  let drag = null;
  const overall = V.pts[V.pts.length - 1].low;
  const hideHover = () => { tip.hidden = true; [cross, dot, ldot].forEach((e) => e.setAttribute("visibility", "hidden")); };
  const cancelDrag = () => { drag = null; sel.setAttribute("visibility", "hidden"); };
  hit.addEventListener("pointermove", (ev) => {
    const t = tAt(ev), i = stepAt(V.pts, t);
    if (i < 0) return;
    const p = V.pts[i], xx = xOf(t);
    cross.setAttribute("x1", xx); cross.setAttribute("x2", xx); cross.setAttribute("visibility", "visible");
    dot.setAttribute("cx", xx); dot.setAttribute("cy", yOf(p.v)); dot.setAttribute("visibility", "visible");
    ldot.setAttribute("cx", xx); ldot.setAttribute("cy", yOf(p.low)); ldot.setAttribute("visibility", "visible");
    tip.innerHTML = `<b>${fmtDay(t)}</b><div>价格 <b>${yuan(p.v)}</b>${p.cut ? ` <span class="ratio-good">-${p.cut}%</span>` : `　<span class="muted">没打折</span>`}</div>
      <div style="color:var(--pc-low)">当时的史低 ${yuan(p.low)}</div>${p.low > overall + 0.001 ? `<div class="muted">现在的史低 ${yuan(overall)}</div>` : ""}`;
    tip.hidden = false;
    const r = svg.getBoundingClientRect(), left = (ev.clientX - r.left);
    tip.style.left = Math.max(0, Math.min(r.width - 190, left + 14)) + "px";
    tip.style.top = Math.max(0, (ev.clientY - r.top) - 70) + "px";
    if (drag != null) { const x0 = xOf(drag); sel.setAttribute("x", Math.min(x0, xx)); sel.setAttribute("width", Math.abs(xx - x0)); sel.setAttribute("visibility", "visible"); }
  });
  hit.addEventListener("pointerleave", () => { if (drag == null) hideHover(); });
  hit.addEventListener("pointerdown", (ev) => {
    if (ev.button !== 0) return;
    drag = tAt(ev);
    hit.setPointerCapture(ev.pointerId);  // 拖出图外松开也能收到 pointerup
    ev.preventDefault();
  });
  hit.addEventListener("pointerup", (ev) => {
    if (drag == null) return;
    const t0 = drag, t1 = tAt(ev);
    cancelDrag();
    if (Math.abs(t1 - t0) > 2 * 864e5) { S.pc.zoom = [Math.min(t0, t1), Math.max(t0, t1)]; rerenderPriceChart(); }
  });
  hit.addEventListener("pointercancel", cancelDrag);
  hit.addEventListener("lostpointercapture", () => { if (drag != null) cancelDrag(); });
  hit.addEventListener("dblclick", () => { if (S.pc.zoom) { S.pc.zoom = null; rerenderPriceChart(); } });
  svg.addEventListener("keydown", (ev) => { if (ev.key === "Escape") cancelDrag(); });
}

function rerenderPriceChart() {
  const box = $("#pcBox");
  if (!box || !S.pcArgs) return;
  box.innerHTML = priceChart(...S.pcArgs);
  bindPriceChart();
}
after.wishlist = bindPriceChart;

function sparkLine(rows) {
  if (!rows || rows.length < 2) return `<span class="small muted">在线人数记录不足（App 开着时每小时记一次）</span>`;
  const W = 300, H = 46, v = rows.map((r) => r.players), lo = Math.min(...v), hi = Math.max(...v) || 1;
  const d = rows.map((r, i) => `${i ? "L" : "M"}${(i / (rows.length - 1) * W).toFixed(1)} ${(H - 4 - (r.players - lo) / Math.max(1, hi - lo) * (H - 8)).toFixed(1)}`).join(" ");
  return `<svg viewBox="0 0 ${W} ${H}" style="width:300px;max-width:100%;height:46px"><path d="${d}" fill="none" stroke="var(--accent)" stroke-width="1.6"/></svg>
    <span class="small muted">近 30 天：最低 ${lo.toLocaleString()}，最高 ${hi.toLocaleString()}</span>`;
}

function reviewTag(label, tier) {
  return label ? `<span class="rv rv-${esc(tier || "none")}">${esc(label)}</span>` : "";
}

function forecastNote(f) {
  if (!f || (!f.ok && !f.reason)) return "";
  if (!f.ok) return `<p class="small muted">预计下次史低：${esc(f.reason)}</p>`;
  const when = f.days <= 0 ? "就是现在" : `还有 ${f.days} 天`;
  return `<div class="note ${f.confidence === "高" ? "ok" : ""}"><b>预计下次史低：</b>${esc(f.date)}${f.sale ? `（${esc(f.sale)}）` : ""}，${when}。
    把握：<b>${esc(f.confidence)}</b>——${esc(f.basis)}。<span class="small muted">按 ITAD 价格历史推算，只是参考。</span></div>`;
}

function wishDetailCard() {
  const D = S.wishDetail;
  if (!D) return "";
  if (!D.data) return `<div class="card" id="wishDetail"><p class="muted">正在读取 ${esc(D.name || "")} 的价格历史、在线人数和评测…</p></div>`;
  const { game: g, itad, snapshots, players_history: ph } = D.data;
  const rv = g.reviews_total ? (g.reviews_pct != null
      ? `${reviewTag(g.reviews_label, g.reviews_tier)}<span style="display:block;font-size:13px">${g.reviews_pct}% 好评 · ${g.reviews_total.toLocaleString()} 篇</span>`
      : `${reviewTag(g.reviews_label, g.reviews_tier)}<span style="display:block;font-size:13px">${g.reviews_total.toLocaleString()} 篇评测${D.data.has_key ? "" : " · 好评率需要 ITAD Key"}</span>`) : "—";
  const fc = D.data.forecast || {};
  const ratio = S.wish.default_ratio;
  return `<div class="card" id="wishDetail"><div class="row between"><h2>${esc(g.name)}</h2>
      <div class="row"><button class="btn ghost sm" data-open="steam://store/${g.appid}" title="用 Steam 客户端打开；没装客户端时打开网页">商店页</button>
      ${D.data.itad_url ? `<button class="btn ghost sm" data-open="${esc(D.data.itad_url)}">IsThereAnyDeal</button>` : ""}
      <button class="btn ghost sm" data-act="wish-detail-close">收起</button></div></div>
    <div class="grid g4">
      <div class="stat"><span>现价</span><b>${g.price == null ? "未知" : g.price ? yuan(g.price) : "免费"}</b>${g.discount ? `<span>-${g.discount}%${saleEnds(g) ? " · " + saleEnds(g).html : ""}</span>` : ""}</div>
      <div class="stat"><span>史低</span><b style="color:var(--pc-low)">${g.low_price != null ? yuan(g.low_price) : "—"}</b>${fc.last_low ? `<span>最近一次：${esc(fc.last_low.date)}${fc.last_low.cut ? ` · -${fc.last_low.cut}%` : ""}</span>` : g.low_ts ? `<span>${esc(g.low_ts.slice(0, 10))}${g.low_cut ? ` · -${g.low_cut}%` : ""}</span>` : ""}</div>
      <div class="stat"><span>当前在线</span><b>${g.players != null ? g.players.toLocaleString() : "—"}</b></div>
      <div class="stat"><span>评测</span><b style="font-size:15px">${rv}</b></div>
    </div>
    ${D.data.itad_error ? `<p class="note">${esc(D.data.itad_error)}</p>` : ""}
    ${!D.data.has_key ? `<p class="small muted">没有设置 IsThereAnyDeal API Key，只能显示程序自己记录的价格。<button class="btn link" data-go="setup">去设置</button></p>` : ""}
    ${forecastNote(fc)}
    <div id="pcBox">${priceChart(itad, snapshots, g.price)}</div>
    <div>${sparkLine(ph)}</div>
    <div class="grid g2">
      <div class="card flat"><h3>到价提醒</h3>
        <div class="row"><label class="field">低于这个价格提醒我（元）<input type="number" min="0" step="1" id="wishTarget" value="${g.target_price ?? ""}" placeholder="不设置"></label></div>
        <label class="chk"><input type="checkbox" id="wishAlertLow" ${g.alert_on_low ? "checked" : ""}><span>回到史低时提醒我${g.low_price == null ? "（需要 ITAD Key 和史低数据）" : ""}</span></label>
        <div class="row"><button class="btn sm primary" data-act="wish-alerts" data-appid="${g.appid}">保存提醒</button><span class="small muted">打折开始时也会自动提醒一次</span></div></div>
      <div class="card flat"><h3>已经买了？</h3>
        <div class="row"><label class="field">实际支付（元）<input type="number" min="0" step="0.01" id="buyPrice" value="${g.price || ""}"></label>
          <label class="field">当时的挂刀比例<input type="number" min="0.1" max="1.2" step="0.001" id="buyRatio" value="${ratio ? ratio.toFixed(3) : ""}" placeholder="可留空"></label></div>
        <div class="row"><button class="btn sm" data-act="wish-purchase" data-appid="${g.appid}">记为已购买</button>
          <span class="small muted">折算现金 = 支付 × 比例${ratio ? `，默认用最近一批的实际比例 ${ratio.toFixed(3)}` : ""}</span></div></div>
    </div></div>`;
}

const KIND_ZH = { sale: "Steam 大促", major: "CS2 Major", update: "CS2 大更新", holiday: "长假", other: "其他" };
const KIND_COLOR = { sale: "#E08A55", major: "#A66BD6", update: "#D9A43B", holiday: "#6F8FA6", other: "#8A96A3" };

const KIND_DEF = { sale: [5, 0], major: [7, 7], update: [0, 7], holiday: [2, 0], other: [0, 0] };

function salesCard() {
  const rows = S.sales || [];
  const e = S.saleEdit || {};
  const kind = e.kind || "sale";
  const def = KIND_DEF[kind] || [0, 0];
  // 和类型默认值一样的就留空（显示“默认 N”），改类型时自动跟着新类型的默认值
  const rb = e.risk_before != null && e.risk_before !== def[0] ? e.risk_before : "";
  const ra = e.risk_after != null && e.risk_after !== def[1] ? e.risk_after : "";
  // Steam 大促在界面上一律用你这里的日期；保存时程序换回太平洋时间
  const st = e.id ? (e.kind === "sale" ? e.start_local : e.start) : "", en = e.id ? (e.kind === "sale" ? e.end_local : e.end) : "";
  return `<div class="card"><h2>活动日历</h2><p class="small muted">Steam 大促按太平洋时间 10:00 开始，表格和输入框都已换成你电脑的时区（${esc((rows[0] && rows[0].tz_name) || "")}）；Valve 和赛事方没有公开接口，日期可以自己改。</p>
    ${rows.length ? `<div class="tablewrap"><table><thead><tr><th>活动</th><th>类型</th><th>开始（本地时间）</th><th>结束</th><th>避开挂刀</th><th>状态</th><th>备注</th><th></th></tr></thead><tbody>
      ${rows.map((r) => `<tr class="${r.status === "past" ? "skip" : ""}"><td>${esc(r.name)}</td>
        <td><span class="kdot" style="background:${KIND_COLOR[r.kind] || "#888"}"></span>${esc(r.kind_zh || KIND_ZH[r.kind] || "")}</td>
        <td class="num" title="${esc(r.start_at || "")}">${esc(r.start_local_time || r.start)}${r.kind === "sale" ? ` <small class="muted">${esc(r.tz_name || "")}</small>` : ""}</td>
        <td class="num">${esc((r.end_local || r.end).slice(5))}</td>
        <td class="num small">${esc((r.risk_from || "").slice(5))} → ${esc((r.risk_to || "").slice(5))}</td>
        <td>${r.status === "ongoing" ? `<span class="tag auto">进行中</span>` : r.status === "past" ? `<span class="tag grey">已结束</span>` : `<span class="tag manual">还有 ${r.days_to_start} 天</span>`}</td>
        <td class="small muted">${esc(r.note || "")}</td>
        <td><div class="row"><button class="btn ghost sm" data-sale-edit="${r.id}">编辑</button><button class="btn ghost sm" data-sale-del="${r.id}">删除</button></div></td></tr>`).join("")}</tbody></table></div>` : `<p class="muted">还没有活动。</p>`}
    <p class="small muted">“避开挂刀”是风险期：Steam 大促前 5 天到结束（大家卖饰品换余额，Steam 价被压低）；Major 前后各 7 天（贴纸胶囊上市，价格波动大）；大更新后 7 天；长假前 2 天到结束。卖出日落在这段时间里，到手可能明显变少。</p>
    <div class="row">
      <label class="field">活动名称<input type="text" id="saleName" value="${esc(e.name || "")}" placeholder="例如：秋季特卖"></label>
      <label class="field">类型<select id="saleKind" data-kind-prev="${kind}">${Object.entries(KIND_ZH).map(([k, v]) => `<option value="${k}" ${k === kind ? "selected" : ""}>${v}</option>`).join("")}</select></label>
      <label class="field">开始日期（你这里）<input type="text" id="saleStart" value="${esc(st || "")}" placeholder="2027-09-30" style="width:120px"></label>
      <label class="field">结束日期<input type="text" id="saleEnd" value="${esc(en || "")}" placeholder="2027-10-07" style="width:120px"></label>
      <label class="field">提前几天避开<input type="number" min="0" max="30" id="saleRiskB" value="${rb}" placeholder="默认 ${def[0]}" style="width:96px"></label>
      <label class="field">结束后几天<input type="number" min="0" max="30" id="saleRiskA" value="${ra}" placeholder="默认 ${def[1]}" style="width:96px"></label>
      <button class="btn" data-act="sale-save" style="align-self:flex-end">${e.id ? "保存修改" : "添加"}</button>
      ${e.id ? `<button class="btn ghost" data-act="sale-cancel" style="align-self:flex-end">取消</button>` : ""}
    </div></div>`;
}

// 活动与挂刀周期看板：未来 120 天，各活动的风险期、当前批次、推荐的开始日期
function eventsBoard(E, compact) {
  if (!E) return "";
  const days = Math.max(1, E.days.length - 1), W = chartW(), L = W < 700 ? 112 : 136, R = 10, rowH = 22;
  const t0 = new Date(E.today + "T00:00:00").getTime();
  const x = (d) => L + Math.min(days, Math.max(0, (new Date(d + "T00:00:00").getTime() - t0) / 864e5)) / days * (W - L - R);
  const evs = E.events.filter((e) => e.risk_to >= E.today);
  const rows = [];
  let yy = 24;
  const label = (txt, y, hot) => `<text x="0" y="${y + 15}" font-size="11.5" fill="${hot ? "var(--bad)" : "var(--ink)"}"${txt.length > 12 ? ` data-tip="${esc(txt)}"` : ""}>${esc(txt.length > 12 ? txt.slice(0, 11) + "…" : txt)}</text>`;
  // 推荐开始
  rows.push(label("推荐开始日期", yy) + E.ranges.map((r) => `<rect x="${x(r.from)}" y="${yy + 4}" width="${Math.max(3, x(r.to) - x(r.from) + (W - L - R) / days)}" height="14" rx="3" fill="var(--ok)" opacity="${r.before_sale ? .85 : .45}" data-tip="${esc(`推荐开始：${r.from} → ${r.to}${r.catches ? `（能赶上${r.catches}）` : ""}`)}"/>`).join(""));
  yy += rowH;
  for (const a of (E.actives || (E.active ? [E.active] : []))) {
    rows.push(label(`第 ${a.id} 批`, yy) + `<rect x="${x(a.from)}" y="${yy + 4}" width="${Math.max(3, x(a.unlock) - x(a.from))}" height="14" rx="3" fill="var(--muted)" opacity=".55" data-tip="${esc(`买入 + 交易保护期：${a.from} → ${a.unlock}`)}"/>
      <rect x="${x(a.unlock)}" y="${yy + 4}" width="${Math.max(4, x(a.sell_to) - x(a.unlock))}" height="14" rx="3" fill="${a.risks.length ? "var(--bad)" : "var(--accent)"}" data-tip="${esc(`预计卖出：${a.unlock} → ${a.sell_to}${a.risks.length ? "，碰上 " + a.risks.join("、") : ""}`)}"/>`);
    yy += rowH;
  }
  for (const e of evs) {
    const c = KIND_COLOR[e.kind] || "#888";
    rows.push(label(e.name + (e.risk_from <= E.today ? "（风险期中）" : ""), yy, e.risk_from <= E.today) + `<rect x="${x(e.risk_from)}" y="${yy + 4}" width="${Math.max(3, x(e.risk_to) - x(e.risk_from) + (W - L - R) / days)}" height="14" rx="3" fill="${c}" opacity=".28" data-tip="${esc(`${e.name} 风险期：${e.risk_from} → ${e.risk_to}${e.why ? "\n" + e.why : ""}`)}"/>
      <rect x="${x(e.start_local)}" y="${yy + 4}" width="${Math.max(3, x(e.end_local) - x(e.start_local) + (W - L - R) / days)}" height="14" rx="3" fill="${c}" data-tip="${esc(`${e.name}：${e.start_local_time} → ${e.end_local}`)}"/>`);
    yy += rowH;
  }
  const H = yy + 8;
  const months = [];
  for (let i = 0; i <= days; i++) {
    const d = new Date(t0 + i * 864e5);
    if (d.getDate() === 1) months.push(`<line x1="${x(fmtDay(d))}" x2="${x(fmtDay(d))}" y1="14" y2="${H}" stroke="var(--line)"/><text x="${x(fmtDay(d)) + 3}" y="12" font-size="11" fill="var(--muted)">${d.getMonth() + 1} 月</text>`);
  }
  // 日期提示用自己画的浮层：原生 App 的 WKWebView 不显示 SVG <title> 的系统提示
  const svg = `<div class="ev-wrap"><svg viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;display:block" role="img" aria-label="活动与挂刀周期">
    ${months.join("")}<line x1="${L}" x2="${L}" y1="14" y2="${H}" stroke="var(--accent)" stroke-width="2"/><text x="${L + 3}" y="${H - 2}" font-size="10.5" fill="var(--accent)">今天</text>
    ${rows.join("")}</svg><div class="pc-tip ev-tip" hidden></div></div>`;
  const tc = E.today_check;
  return `<div class="card"><div class="row between"><h2>活动与挂刀周期</h2><span class="small muted">未来 ${days} 天 · 一批约 ${E.lead_days} 天（保护期 ${E.protection_days} 天 + 准备 2 天）· 时区 ${esc(E.tz || "")}</span></div>
    <div class="note ${tc.risks.length ? "" : "ok"}">${E.lines.map((l) => `<div>${esc(l)}</div>`).join("")}</div>
    ${svg}
    <p class="small muted"><span class="lg" style="background:var(--ok)"></span>推荐开始（深色：赶得上最近的${E.next_sale ? esc(E.next_sale.name) : "大促"}；浅色：赶得上之后的大促）　<span class="lg" style="background:#A66BD6;opacity:.4"></span>浅色是风险期，深色是活动本身　鼠标停在色块上（或点一下）看日期。${compact ? `<button class="btn link" data-go="wishlist">编辑活动日历</button>` : ""}</p></div>`;
}

// 折扣结束时间（ITAD，已换算成本机时间 "YYYY-MM-DD HH:MM:SS"）。已经过了的不显示
function saleEndMs(g) {
  if (!g.discount || !g.sale_ends) return null;
  const t = new Date(g.sale_ends.replace(" ", "T")).getTime();
  return isNaN(t) || t <= Date.now() ? null : t;
}
function saleEnds(g) {
  const t = saleEndMs(g);
  if (t == null) return null;
  const d = new Date(t), left = t - Date.now(), hm = `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
  const dayDiff = Math.round((new Date(d.getFullYear(), d.getMonth(), d.getDate()) - new Date(new Date().setHours(0, 0, 0, 0))) / 864e5);
  const when = dayDiff === 0 ? `今天 ${hm}` : dayDiff === 1 ? `明天 ${hm}` : `${d.getMonth() + 1}-${String(d.getDate()).padStart(2, "0")} ${hm}`;
  const soon = left < 864e5;
  const rest = soon ? `还剩 ${Math.max(1, Math.round(left / 36e5))} 小时` : `还剩 ${Math.floor(left / 864e5)} 天`;
  return { soon, html: `<span class="${soon ? "ratio-bad" : "muted"}" title="IsThereAnyDeal 给出的 Steam 国区折扣结束时间（本机时区）">${when} 结束 · ${rest}</span>` };
}

function sortedWish(items) {
  const a = items.slice();
  const k = S.wishSort;
  if (k === "to_low") a.sort((x, y) => (x.to_low ?? 1e9) - (y.to_low ?? 1e9));
  if (k === "discount") a.sort((x, y) => (y.discount || 0) - (x.discount || 0));
  if (k === "price") a.sort((x, y) => (x.price || 0) - (y.price || 0));
  if (k === "ends") a.sort((x, y) => (saleEndMs(x) ?? 9e15) - (saleEndMs(y) ?? 9e15));  // 没有结束时间的排后面
  return a;
}

// v0.17：和 Steam 愿望单同步的结果（新导入 / 移出 / 恢复）
function wishSyncText(w, skipImported) {
  const parts = [];
  if (!skipImported && w.imported) parts.push(`从 Steam 新导入 ${w.imported} 个`);
  if (w.sync_removed) parts.push(`${w.sync_removed} 个在 Steam 愿望单上已经没有了，已移出（买了的可以在页面底部补记）`);
  if (w.sync_restored) parts.push(`${w.sync_restored} 个又出现在 Steam 愿望单上，已恢复`);
  return parts.length ? "；" + parts.join("；") : "";
}

function pWishlist() {
  const w = S.wish;
  if (!w) return `<div class="page"><p class="muted">加载中…</p></div>`;
  const res = S.wishResults;
  const key = w.has_key;
  const ps = w.purchased_summary;
  return `<div class="page">
    <div class="page-head"><div><h1>愿望单</h1><p class="sub">国区现价、史低、价格曲线和到价提醒；结合大促日历算出什么时候开始倒余额、要倒多少。</p></div>
      <div class="row"><button class="btn" data-act="wish-import" ${S.busy ? "disabled" : ""}>从 Steam 愿望单导入</button>
        <button class="btn" data-act="wish-refresh" ${S.busy ? "disabled" : ""}>刷新价格${key ? "和史低" : ""}</button></div></div>
    ${S.busy ? progressBar(S.busy) : ""}
    ${w.advice ? adviceCard(w.advice, false) : ""}
    <div class="grid g4">
      <div class="stat"><span>愿望单现价合计</span><b>${yuan(w.total)}</b></div>
      <div class="stat"><span>大促预估（按史低）</span><b class="ratio-good">${yuan(w.sale_total)}</b></div>
      <div class="stat"><span>钱包现有余额</span><b>${yuan(w.wallet)}</b></div>
      <div class="stat"><span>现在还需 / 大促前还需</span><b style="font-size:17px">${yuan(w.need)} / ${yuan(w.need_sale)}</b></div>
    </div>
    <div class="card"><div class="row between">
      <div class="row"><label class="field">钱包现有余额（元）<input type="number" min="0" step="1" id="wallet" value="${w.wallet}"></label>
        <button class="btn" data-act="wish-wallet" style="align-self:flex-end">保存</button></div>
      <div class="row"><button class="btn" data-act="wish-plan" data-amount="${w.need}" ${w.need > 0 ? "" : "disabled"}>按现价 ${yuan(w.need)} 开新批次</button>
        <button class="btn primary" data-act="wish-plan" data-amount="${w.need_sale}" ${w.need_sale > 0 ? "" : "disabled"}>按大促预估 ${yuan(w.need_sale)} 开新批次 →</button></div></div>
      <p class="small muted">大促预估：有史低的游戏按史低算，其余按现价算。开新批次时程序会再加 ${S.cfg ? S.cfg.pad_percent : 8}% 余量。</p></div>
    ${w.sync_note ? `<div class="note">${esc(w.sync_note)}</div>` : ""}
    ${w.unknown_count ? `<div class="note">${w.unknown_count} 个游戏这次没查到国区价格（可能下架、锁区或接口临时故障），合计里暂时按 0 计算。点“刷新价格”或等每日自动更新。</div>` : ""}
    ${!key ? `<div class="note">设置 IsThereAnyDeal API Key 后可以看到史低和完整价格曲线（免费注册）。<button class="btn link" data-go="setup">去设置</button></div>` : ""}
    <div class="card"><h2>添加游戏</h2>
      <div class="row"><input type="text" id="wishTerm" placeholder="输入游戏名，例如：黑神话" style="flex:1;min-width:220px"><button class="btn" data-act="wish-search">搜索</button></div>
      ${res ? (res.length ? `<div class="tablewrap"><table><tbody>${res.map((g) => `<tr><td class="name">${esc(g.name)}</td>
        <td class="r num">${g.price === null ? "免费或未定价" : yuan(g.price)}${g.initial && g.price < g.initial ? ` <small class="muted"><s>${yuan(g.initial)}</s></small>` : ""}</td>
        <td>${g.added ? `<span class="tag grey">已在愿望单</span>` : `<button class="btn sm" data-wish-add='${esc(JSON.stringify({ appid: g.appid, name: g.name, price: g.price, initial: g.initial }))}'>添加</button>`}</td></tr>`).join("")}</tbody></table></div>`
        : `<p class="muted">没有搜到。换个关键词试试，中英文都可以。</p>`) : ""}
    </div>
    ${wishDetailCard()}
    ${w.items.length ? `<div class="row between"><h2>${w.items.length} 个游戏</h2>
        <label class="row small muted">排序 <select id="wishSort">${[["added", "添加顺序"], ["to_low", "离史低最近"], ["discount", "折扣最大"], ["ends", "折扣快结束的优先"], ["price", "现价最低"]].map(([v, t]) => `<option value="${v}" ${S.wishSort === v ? "selected" : ""}>${t}</option>`).join("")}</select></label></div>
      <div class="tablewrap"><table><thead><tr><th>游戏</th><th class="r">现价</th>${key ? `<th class="r">史低</th><th class="r">距史低</th>` : ""}<th class="r">目标价</th><th class="r">在线</th><th></th></tr></thead><tbody>
      ${sortedWish(w.items).map((g) => `<tr><td class="name">${esc(g.name)}${g.reviews_label ? `<small>${reviewTag(g.reviews_label, g.reviews_tier)}${g.reviews_pct != null ? ` ${g.reviews_pct}%` : ""}</small>` : ""}
          ${g.at_low ? ` <span class="tag auto">史低</span>` : ""}${g.below_target ? ` <span class="tag auto">到目标价</span>` : ""}${g.discount ? ` <span class="tag manual">-${g.discount}%</span>` : ""}${saleEnds(g) ? `<small class="sale-ends">${saleEnds(g).html}</small>` : ""}</td>
        <td class="r num">${g.price_unknown ? `<span class="muted">价格未知</span>` : g.price ? yuan(g.price) : "免费"}${g.discount ? `<small class="muted" style="display:block"><s>${yuan(g.initial)}</s></small>` : ""}</td>
        ${key ? `<td class="r num">${g.low_price != null ? yuan(g.low_price) : "—"}${g.low_cut ? `<small class="muted" style="display:block">-${g.low_cut}%</small>` : ""}</td>
          <td class="r num ${g.to_low === 0 ? "ratio-good" : ""}">${g.to_low != null ? (g.to_low > 0 ? "+" + yuan(g.to_low) : "已是史低") : "—"}</td>` : ""}
        <td class="r num">${g.target_price ? yuan(g.target_price) : "—"}${g.alert_on_low ? `<small class="muted" style="display:block">史低提醒</small>` : ""}</td>
        <td class="r num">${g.players != null ? g.players.toLocaleString() : "—"}</td>
        <td><div class="row"><button class="btn sm" data-wish-detail="${g.appid}" data-wish-name="${esc(g.name)}">详情</button><button class="btn ghost sm" data-wish-remove="${g.appid}">移除</button></div></td></tr>`).join("")}
      </tbody></table></div>` : `<div class="card flat empty">愿望单是空的。搜索添加，或者从 Steam 愿望单导入（需要 Steam 隐私设置里“游戏详情”为公开）。</div>`}
    ${w.purchased.length ? `<div class="card"><div class="row between"><h2>已购买</h2>
        <span class="small muted">共 ${ps.count} 个，支付 ${yuan(ps.paid)}${ps.saved != null ? `；其中用挂刀余额 ${yuan(ps.paid_via)}，折算现金 ${yuan(ps.cash)}，挂刀省下 ${yuan(ps.saved)}` : ""}${ps.paid_other ? `；其他方式支付 ${yuan(ps.paid_other)}（不算挂刀省下）` : ""}</span></div>
      <div class="tablewrap"><table><thead><tr><th>游戏</th><th>购买时间</th><th class="r">支付</th><th class="r">挂刀比例</th><th class="r">折算现金</th><th class="r">省下</th><th></th></tr></thead><tbody>
      ${w.purchased.map((b) => `<tr><td class="name">${esc(b.name)}</td><td class="num small">${esc((b.purchased_at || "").slice(0, 10))}</td><td class="r num">${yuan(b.purchase_price)}</td>
        <td class="r num">${r3(b.purchase_ratio)}</td><td class="r num">${yuan(b.purchase_cash)}</td>
        <td class="r num ratio-good">${b.purchase_cash != null ? yuan(b.purchase_price - b.purchase_cash) : "—"}</td>
        <td><button class="btn ghost sm" data-wish-unbuy="${b.appid}">撤销</button></td></tr>`).join("")}</tbody></table></div></div>` : ""}
    ${w.removed && w.removed.length ? `<details class="card"><summary><b>最近从 Steam 愿望单移除（${w.removed.length}）</b>
        <span class="small muted">在 Steam 上买了或删掉的游戏会自动移出愿望单。买了的点“这是买了的”记进“已购买”（算挂刀省了多少）；不点的 30 天后自动清理。</span></summary>
      <div class="tablewrap"><table><thead><tr><th>游戏</th><th>移出时间</th><th class="r">最后看到的价格</th><th class="r">还保留</th><th></th></tr></thead><tbody>
      ${w.removed.map((g) => `<tr><td class="name">${esc(g.name)}</td><td class="num small">${esc((g.removed_at || "").slice(0, 10))}</td>
        <td class="r num">${g.price != null ? yuan(g.price) : "—"}</td><td class="r num">${g.days_left} 天</td>
        <td><div class="row"><button class="btn sm" data-wish-detail="${g.appid}" data-wish-name="${esc(g.name)}">这是买了的</button><button class="btn ghost sm" data-wish-remove="${g.appid}">删除</button></div></td></tr>`).join("")}
      </tbody></table></div></details>` : ""}
    ${salesCard()}
  </div>`;
}

// ---------------- 账本 ----------------
function pLedger() {
  const L = S.ledger;
  if (!L) return `<div class="page"><p class="muted">加载中…</p></div>`;
  return `<div class="page">
    <div class="page-head"><div><h1>账本</h1><p class="sub">每一步都会自动记录。导出的 CSV 可以直接用 Excel 或 Numbers 打开。</p></div>
      <button class="btn" data-act="export">导出 Excel 和 CSV 并在访达中显示</button></div>
    ${driftCard(L.drift)}
    ${trackCard(L.track)}
    ${histCard()}
    ${backtestCard()}
    ${L.batches.length ? L.batches.map((b) => `<details class="batch" ${S.batch && S.batch.id === b.id ? "open" : ""}><summary>
        <b>第 ${b.id} 批</b><span class="muted">${esc(b.created_at.slice(0, 16))} · 目标 ${yuan(b.target_cny)}</span>
        <span class="tag ${b.status === "done" ? "auto" : b.status === "cancelled" ? "grey" : "manual"}">${esc(b.status_zh)}</span>
        <span class="num">${yuan(b.summary.cash)} → ${yuan(b.summary.net)}</span><span class="num ${ratioCls(b.summary.ratio)}" title="${b.summary.unsold ? `已卖部分比例；含 ${b.summary.unsold} 件未卖出/未到货的全部现金比例 ${r3(b.summary.cash_ratio)}` : "实际比例"}">${r3(b.summary.ratio)}${b.summary.unsold && b.summary.cash_ratio != null ? ` <small class="${b.summary.cash_ratio > 1 ? "ratio-bad" : "muted"}">全部 ${r3(b.summary.cash_ratio)}</small>` : ""}</span></summary>
      <div class="tablewrap"><table><thead><tr><th>饰品</th><th class="r">买入</th><th class="r">单价</th><th class="r">收到</th><th class="r">挂单价</th><th class="r">卖出</th><th class="r">到手</th><th class="r">比例</th></tr></thead><tbody>
      ${b.lines.map((l) => `<tr><td class="name">${esc(l.name_zh)}<small>${esc(l.notes || "")}</small></td><td class="r num">${l.bought_qty || 0}/${l.qty}</td><td class="r num">${yuan(l.buy_each)}</td>
        <td class="r num">${l.received_qty || 0}</td><td class="r num">${yuan(l.list_price_each)}</td><td class="r num">${l.sold_qty || 0}</td><td class="r num">${yuan(l.net_total)}</td>
        <td class="r num">${l.net_total ? r3((l.buy_each || 0) * l.sold_qty / l.net_total) : "—"}</td></tr>`).join("")}
      </tbody></table></div>${timeline(b.events)}</details>`).join("") : `<div class="card flat empty">还没有记录。完成第一批后，这里会显示每一笔的买入、卖出和实际比例。</div>`}
  </div>`;
}

// 账本里每批的时间线（批次日志）：回退、补买、解锁时间顺延都看得到
const EV_LABEL = { plan: "生成清单", status: "进入", back: "回到上一步", rebuy: "补买", unlock: "解锁时间", end_early: "提前结束", relist: "重新上架" };
function timeline(evs) {
  if (!evs || !evs.length) return "";
  return `<details class="timeline"><summary class="small muted">时间线（${evs.length} 条）</summary><ul class="small">
    ${evs.map((e) => `<li><span class="mono muted">${esc(e.ts.slice(5, 16))}</span> ${esc(EV_LABEL[e.kind] || e.kind)}${e.detail ? `：${esc(e.detail)}` : ""}</li>`).join("")}</ul></details>`;
}

function driftCard(d) {
  if (!d || !d.batches.length) return "";
  const pct = (v) => v == null ? "—" : (v >= 0 ? "+" : "") + (v * 100).toFixed(1) + "%";
  return `<div class="card"><div class="row between"><h2>交易保护期损耗</h2><span class="small muted">只算已卖出的部分</span></div>
    <div class="grid g4">
      <div class="stat"><span>计划到手</span><b>${yuan(d.plan_net)}</b></div>
      <div class="stat"><span>实际到手</span><b>${yuan(d.net)}</b></div>
      <div class="stat"><span>少到手</span><b class="${d.loss > 0 ? "ratio-bad" : "ratio-good"}">${yuan(d.loss)}</b></div>
      <div class="stat"><span>平均偏差</span><b class="${d.drift < 0 ? "ratio-meh" : "ratio-good"}">${pct(d.drift)}</b></div></div>
    <p class="small muted">计划到手 = 生成清单时按 Steam 价算的到手额；买到饰品后要等 7 天保护期才能卖，这期间价格的涨跌都体现在这里。
      各批：${d.batches.map((b) => `第 ${b.batch} 批 <b class="mono">${pct(b.drift)}</b>${b.market != null ? `<span class="muted">（同期 Steam 市场 ${pct(b.market)}）</span>` : ""}`).join("　")}</p>
    <p class="small muted">“同期 Steam 市场”是这些饰品在 Steam 上从建批次到卖出那天的成交中位价变化（有价格历史时才有）。到手偏差比市场跌得多，说明挂单价或卖出时机还有改进空间。</p></div>`;
}

// 周波动：两种来源噪声水平不同，分开标记和设阈值（SkinPan 7 天走势：200 件实测中位数 1.6%，p90 3.3%）
const SIGMA_BAD = { hist: 0.08, skinpan: 0.05 };
// 买入平台的深度提示（和后端 flow.depth_warnings 同一规则；件数改了会跟着变）
function depthNote(l) {
  if (!l.live) return "";
  const w = [], n = l.live_sell_num, q = l.qty || 0;
  if (n && q > n * 0.2) w.push(`要买 ${q} 件，在售一共 ${n} 件`);
  if (l.live_ref && l.buy_each && l.buy_each < l.live_ref * 0.95) w.push(`最低价比参考价 ¥${l.live_ref.toFixed(2)} 低 ${Math.round((1 - l.buy_each / l.live_ref) * 100)}%，这个价可能只有几件`);
  const sub = n ? `在售 ${n} 件${l.live_ref ? ` · 参考价 ${yuan(l.live_ref)}` : ""}` : "";
  return `<span class="depth">${sub ? `<small class="muted" style="display:block">${sub}</small>` : ""}${w.length ? `<small class="ratio-bad" style="display:block;white-space:normal" title="${esc(l.live_src)} 的免登录接口看不到最低价那一档有几件，只能这样估：后面几件可能更贵，下单前在 ${esc(l.live_src)} 页面看一眼">⚠ ${esc(w.join("；"))}</small>${depthLink(l)}` : ""}</span>`;
}
// 深度提示旁的链接：在你平时的浏览器里打开买入平台的商品页（那里你已登录，能看到每个价位有几件）
function depthLink(l) {
  const url = l.live_src === "悠悠" ? l.youpin_url : l.buff_url;
  return url ? `<button class="btn link sm" style="display:block;padding:0" data-open="${esc(url)}" title="在你平时的浏览器里打开（已登录时能看到每个价位有几件）">看 ${esc(l.live_src)} 在售 →</button>` : "";
}
const SELL_TIP = "粗估：件数 ÷（日成交量 × 1/4）。假设同时还有别人在卖，你大约能抢到每天成交的四分之一。超过 1 天标红：可能要降价或分几天卖。";
function sellCell(l) {
  const vol = l.vol_basis || l.vol24;
  if (!vol || !l.qty) return `<td class="r num muted" data-sell>—</td>`;
  const h = l.qty / (vol * 0.25) * 24;
  const txt = h < 1 ? "1 小时内" : h < 24 ? `约 ${Math.round(h)} 小时` : `约 ${(h / 24).toFixed(1)} 天`;
  return `<td class="r num ${h > 24 ? "ratio-bad" : ""}" data-sell title="${l.vol_basis && l.vol_basis !== l.vol24 ? `按平时成交 ${l.vol_basis}/天算（今天 ${l.vol24}）` : `按成交 ${vol}/天算`}">${txt}</td>`;
}
const RISK_TIP = "风险调整比例 = 比例 ÷ (1 − 周波动)：卖出时按“跌一个标准差”算的比例，越低越好。默认只用来对比、排序按比例（↑ 标出排序依据）；历史回测通过后可以改用它排序。没有波动数据时按 2% 算。";
function riskCell(r) {
  if (r.risk_ratio == null) return `<td class="r num muted">—</td>`;
  const gap = r.ratio ? r.risk_ratio - r.ratio : 0;
  return `<td class="r num ${ratioCls(r.risk_ratio)}" title="比例 ${r3(r.ratio)} → ${r3(r.risk_ratio)}（${r.sigma == null ? "无波动数据，按 2%" : `周波动 ±${(r.sigma * 100).toFixed(1)}%${r.sigma_src === "skinpan" ? "，SkinPan 估计" : ""}`}）">${r3(r.risk_ratio)}${gap > 0.03 ? ` <small class="ratio-bad">+${gap.toFixed(3)}</small>` : ""}</td>`;
}

function trendCell(v, buy, src) {
  const b = buy == null ? "" : `<small class="${buy <= -0.15 ? "ratio-bad" : "muted"}" style="display:block" title="买入平台（BUFF）7 日涨跌，来自 CSQAQ">BUFF ${(buy * 100).toFixed(1)}%</small>`;
  if (v == null) return `<td class="r num muted opt" title="没有走势数据（填了 CSQAQ 令牌后会补上）">—${b}</td>`;
  return `<td class="r num opt" title="${src === "csqaq" ? "Steam 7 日涨跌，来自 CSQAQ 历史价" : "SkinPan 7 日走势"}">${(v * 100).toFixed(1)}%${b}</td>`;
}

function trend30Cell(r) {
  return `<td class="r num opt">${r.hist && r.hist.trend30 != null ? (r.hist.trend30 >= 0 ? "+" : "") + (r.hist.trend30 * 100).toFixed(1) + "%" : "—"}</td>`;
}

// 购物清单下面的“没选的”：比例靠前但没进清单的饰品和原因，可以一键加入
function skippedBox(p) {
  const sk = p.skipped || [];
  if (!sk.length) return "";
  const rule = p.item_budget ? `规则：按比例从好到差装满目标（目标 × ${S.cfg ? 1 + S.cfg.pad_percent / 100 : 1.08} 余量）；每种件数 ≤ Steam 日成交量的 1/4，每种最多投入 ${yuan(p.item_budget)}；种类数（${S.cfg ? S.cfg.kinds_per_batch : 4}）是上限，前几种买够了就不再加。` : "";
  return `<details class="skipped" ${S.skippedOpen ? "open" : ""}><summary>看看没选的（${sk.length} 件）和原因</summary>
    ${rule ? `<p class="small muted">${esc(rule)}</p>` : ""}
    <div class="tablewrap"><table class="plan"><thead><tr><th>饰品</th><th class="r">单价</th><th class="r">到手/件</th><th class="r">比例</th><th class="r" title="${RISK_TIP}">风险调整</th><th class="r">24h 成交</th><th class="r">周波动</th><th>没选的原因</th><th></th></tr></thead><tbody>
    ${sk.map((x, i) => `<tr><td class="name">${esc(x.name_zh)}<small>${esc(x.name)}</small></td><td class="r num">${yuan(x.buy_each)}</td><td class="r num">${yuan(x.net_each)}</td>
      <td class="r num ${ratioCls(x.ratio)}">${r3(x.ratio)}</td>${riskCell(x)}<td class="r num">${x.vol24 ?? "—"}</td>${sigmaCell(x)}
      <td class="small">${esc(x.reason || "")}</td><td><button class="btn ghost sm" data-plan-add="${i}">加入清单</button></td></tr>`).join("")}
    </tbody></table></div>
    <p class="small muted">单价是扫描时的 SkinPan 换算价，加入后下单时以平台实际价格为准。</p></details>`;
}

function sigmaCell(r) {
  const fromHist = !!(r.hist && r.hist.sigma7 != null);
  const sg = fromHist ? r.hist.sigma7 : r.trend_sigma7;
  if (sg == null) return `<td class="r num muted" title="暂无数据">—</td>`;
  const bad = sg > (fromHist ? SIGMA_BAD.hist : SIGMA_BAD.skinpan);
  const title = fromHist ? "来源：Steam 价格历史（近 90 天）" : "来源：SkinPan 近 7 天走势（估计值，噪声较大）";
  return `<td class="r num ${bad ? "ratio-bad" : ""}" title="${title}">${fromHist ? "" : "~"}±${(sg * 100).toFixed(1)}%</td>`;
}

function histStatusLine(h) {
  if (!h) return "";
  const ts = h.trend_source ? `<br>SkinPan 走势核对：${esc(h.trend_source.verdict)}` : "";
  const head = h.source === "csqaq"
    ? `价格历史来自 CSQAQ（Steam 出售价近 90 天，用于“周波动 / 30 天”）：最近 3 天购物清单里和没完成批次里的饰品共 ${h.pool} 件，已有 ${h.have} 件，待取 ${h.due} 件。没有的用 SkinPan 7 天走势估计（带 ~）。`
    : `价格历史：没填 CSQAQ 令牌（在“准备与设置”里填），“周波动”用 SkinPan 7 天走势估计（带 ~）。不再请求 Steam 饰品页。`;
  // 限流时只说限流那一句（不再同时显示“每 10 分钟取一件”，两句会互相矛盾）
  if (h.last_error && h.last_error.includes("限流")) return `<p class="small muted">${head}<span class="ratio-meh">${esc(h.last_error)}</span>${ts}</p>`;
  const pace = h.due ? `后台每 ${Math.round(h.gap / 60)} 分钟取一件${h.next_in > 90 ? `，下一件约 ${Math.round(h.next_in / 60)} 分钟后` : ""}。` : "";
  return `<p class="small muted">${head}${pace}${h.last_error ? ` <span class="ratio-meh">${esc(h.last_error)}</span>` : ""}${ts}</p>`;
}

function backtestCard() {
  const st = S.btStatus, R = S.btResult || (st && st.result);
  if (!st) return "";
  const need = st.needed;
  const pct = Math.min(100, Math.round(st.days / need * 100));
  const p = (v, d = 1) => v == null ? "—" : (v >= 0 ? "+" : "") + (v * 100).toFixed(d) + "%";
  const anyMiss = R && R.strategies && R.strategies.some((r) => r.missing > 0);
  const cls = R ? (R.better ? "ok" : R.reference ? "" : "plain") : "";  // 只有判定为“更好”时才高亮
  return `<div class="card"><div class="row between"><h2>实时回测（SkinPan 快照）</h2>
      <button class="btn" data-act="backtest-run" ${S.busy ? "disabled" : ""}>运行回测</button></div>
    <p class="small muted">程序每小时记一次 SkinPan 的第三方价、Steam 到手和 7 天走势（不碰 Steam），用来回放“那天按某种排序挑饰品，8 天后实际到手多少”。历史回测用的是过去的价格；这里是从现在开始往后攒的，用来检验历史回测的结论以后还成不成立。</p>
    <div class="progress"><i style="width:${pct}%"></i></div>
    <p class="small">已有 <b>${st.days}</b> 天的快照（${st.items || 0} 种饰品，${(st.rows || 0).toLocaleString()} 条，${st.db_mb ?? 0} MB）；需要至少 ${need} 天出第一份结果，${st.good} 天以上更可靠。已跟踪掉榜饰品 ${st.followups || 0} 次${st.fu_today ? `，现在还有 ${st.fu_today} 件待跟踪（每 15 分钟一件）` : ""}。${st.last_error ? ` <span class="ratio-meh">上次记录失败：${esc(st.last_error)}</span>` : ""}${st.fu_error ? ` <span class="ratio-meh">跟踪：${esc(st.fu_error)}</span>` : ""}</p>
    ${R ? `<div class="note ${cls}">${esc(R.verdict)}</div>
      ${R.diff ? `<p class="small muted">判定只看事先指定的主策略（★）：90% 置信区间 ${R.diff.ci.map((v) => v.toFixed(3)).join(" 到 ")}；前 2/3 ${R.diff.first.toFixed(3)}，后 1/3 ${R.diff.second.toFixed(3)}；没跟踪到的按 0/10/20% 估计：${R.diff.sens.map((v) => v.toFixed(3)).join(" / ")}；选中饰品有真实卖出价 ${Math.round((R.coverage || 0) * 100)}%（需要 95%）。负数表示主策略比例更低（更好）。</p>` : ""}
      ${R.strategies.length ? `<div class="tablewrap"><table class="bt"><thead><tr><th>排序方式</th><th class="r opt">决策日</th><th class="r opt">计划比例</th><th class="r" title="掉榜又没跟踪到的饰品：知道比第 200 名差的按第 200 名再差 10%，原因不明的按到手 −10%">8 天后实际比例</th>${anyMiss ? `<th class="r opt" title="同样的饰品按第 200 名（原因不明的按到手不变）估计">按门槛估计</th><th class="r opt">没跟踪到</th>` : ""}<th class="r opt">平均到手变化</th><th class="r" title="到手变化的下 10% 分位数：最差的十分之一批次大概亏多少">差的 10%</th><th class="r">亏 5% 以上</th></tr></thead><tbody>
      ${R.strategies.map((r) => `<tr${r.primary && R.better ? ' class="done"' : ""}><td>${r.primary ? "★ " : ""}${esc(r.name)}</td><td class="r num opt">${r.n}</td><td class="r num opt">${r3(r.plan_ratio)}</td>
        <td class="r num ${ratioCls(r.real_ratio)}">${r3(r.real_ratio)}</td>${anyMiss ? `<td class="r num opt">${r3(r.real_ratio_opt)}</td><td class="r num opt" title="${r.unknown ? `其中原因不明 ${Math.round(r.unknown * 100)}%` : ""}">${(r.missing * 100).toFixed(0)}%</td>` : ""}<td class="r num opt">${p(r.drift)}</td>
        <td class="r num ${r.drift_p10 != null && r.drift_p10 < -0.05 ? "ratio-bad" : ""}">${p(r.drift_p10)}</td><td class="r num">${(r.loss_rate * 100).toFixed(0)}%</td></tr>`).join("")}</tbody></table></div>
      <p class="small muted">比例越低越好。k 是“波动扣分”的力度：有效比例 = 比例 ÷ (1 + 预期涨跌 − k × 7 天波动)。每种饰品按名义投入 $50、最多日成交量 1/4 件加权。快照只记比例最好的前 200 件；第 8 天跌出榜单的候选会单独跟踪查价，没跟踪到的按估计值算，避免只看“留下来的”而把结果算得太好。相邻决策日的持有期重叠，所以用 8 天一块的块自助法估计置信区间。</p>` : ""}` : ""}</div>`;
}

const CHECK_ZH = { all: "全部决策日：比例至少低 0.005，且 90% 区间不含 0", normal: "只看平常日子：同上", halves: "前 2/3、后 1/3 两段都更好",
  groups: "榜单池（B）和随机对照（C）方向一致", loss: "亏 5% 以上的批次没有多 2 个百分点以上", coverage: "选中饰品 95% 以上有 8 天后的价格" };

function histCard() {
  const H = S.btHist;
  if (!H) return "";
  const R = S.btHistResult || H.result;
  const p = (v, d = 1) => v == null ? "—" : (v >= 0 ? "+" : "") + (v * 100).toFixed(d) + "%";
  const f4 = (v) => v == null ? "—" : (v >= 0 ? "+" : "") + v.toFixed(4);
  const grp = H.universe || {};
  const nItems = Object.values(grp).reduce((a, b) => a + b, 0);
  const pct = H.total ? Math.round(H.done / H.total * 100) : 0;
  const tokenOk = S.cfg && S.cfg.csqaq_token_set;
  const rankRisk = S.cfg && S.cfg.rank_mode === "risk";
  let btns;
  if (H.active) btns = `<button class="btn ghost" data-act="bt-hist-stop">停止拉取</button>`;
  else if (!H.curves) btns = `<button class="btn" data-act="bt-hist-fetch" data-mode="full" ${tokenOk ? "" : "disabled title=\"先在“准备与设置”里填 CSQAQ 令牌\""}>拉取历史价（约 1 小时）</button>`;
  else btns = `${H.curves < H.expected ? `<button class="btn ghost" data-act="bt-hist-fetch" data-mode="full" ${tokenOk ? "" : "disabled"}>继续拉取</button>` : `<button class="btn ghost" data-act="bt-hist-fetch" data-mode="update" ${tokenOk ? "" : "disabled"} title="按离上次拉取过了多久拉 30–365 天（盖住空档），约 45 分钟">更新数据</button>`}${H.curves && !H.extended_at ? `<button class="btn ghost" data-act="bt-hist-fetch" data-mode="extend" ${tokenOk ? "" : "disabled"} title="同一批饰品再拉 3 年（1095 天）日价，约 1300 个请求、1 小时左右；活动期分析和护栏阈值要用">${H.extending ? "继续延长到 3 年" : "延长到 3 年（约 1 小时）"}</button>` : ""}<button class="btn" data-act="bt-hist-run" ${S.busy ? "disabled" : ""}>运行历史回测</button>`;
  return `<div class="card" id="bt-hist"><div class="row between"><h2>历史回测（CSQAQ，过去一年）</h2><div class="row">${btns}</div></div>
    <p class="small muted">用 CSQAQ 的 BUFF 和 Steam 日价回放过去一年：每天按你的价格区间、比例区间和风险护栏筛候选，按不同排序挑 ${(S.cfg && S.cfg.kinds_per_batch) || 4} 种，看 8 天后的 Steam 到手。拉取时每 1.1 秒一个请求，只在你点按钮后进行，可以随时停、下次接着拉。</p>
    ${H.active ? `<div class="progress"><i style="width:${pct}%"></i></div><p class="small">${esc(H.phase || "准备中")}：${H.done}/${H.total}${H.current ? ` · ${esc(H.current)}` : ""}${H.running ? "" : "（等后台接着拉）"}</p>` : ""}
    <p class="small">饰品集合 ${nItems} 件（武器箱 ${grp.A || 0}、榜单池 ${grp.B || 0}、随机对照 ${grp.C || 0}）；已拉 ${H.curves}/${H.expected || "—"} 条曲线${H.missing ? `（${H.missing} 条 CSQAQ 没收录）` : ""}${H.first ? `，${esc(H.first)} 到 ${esc(H.last)}` : ""}。${H.error ? ` <span class="ratio-meh">${esc(H.error)}</span>` : ""}</p>
    ${R && H.result_stale && !S.btHistResult ? `<p class="small ratio-meh">这份结果是按以前的设置跑的（价格 / 比例区间、每批几种或护栏改过），点“运行历史回测”重跑。</p>` : ""}
    ${R ? `<div class="note ${R.better ? "ok" : "plain"}">${esc(R.verdict)}</div>
      ${R.better && !rankRisk && !(H.result_stale && !S.btHistResult) ? `<p><button class="btn primary" data-act="rank-set" data-mode="risk">改用风险调整排序</button> <span class="small muted">生成清单时按“比例 ÷ (1 − 周波动)”挑饰品；随时可在“准备与设置”改回。</span></p>` : ""}
      ${rankRisk ? `<p class="small">现在按风险调整比例排序。<button class="btn ghost sm" data-act="rank-set" data-mode="ratio">改回只看比例</button></p>` : ""}
      ${R.checks ? `<ul class="small">${Object.entries(R.checks).map(([k, ok]) => `<li class="${ok ? "" : "ratio-meh"}">${ok ? "✓" : "✗"} ${esc(CHECK_ZH[k] || k)}</li>`).join("")}</ul>
        <p class="small muted">主策略（★）减只看比例：全部 ${f4(R.diff.mean)}（区间 ${R.diff.ci.map(f4).join(" 到 ")}）；平常日子 ${f4(R.diff.normal)}（区间 ${R.diff.normal_ci.map(f4).join(" 到 ")}）；前 2/3 ${f4(R.diff.first)}，后 1/3 ${f4(R.diff.second)}；榜单池 ${f4(R.groups.B && R.groups.B.mean)}，随机对照 ${f4(R.groups.C && R.groups.C.mean)}${R.groups.liquid ? `，去掉最冷门 1/4 ${f4(R.groups.liquid.mean)}` : ""}。负数表示主策略比例更低（更好）。</p>` : ""}
      ${R.strategies && R.strategies.length ? `<div class="tablewrap"><table class="bt"><thead><tr><th>排序方式</th><th class="r opt">决策日</th><th class="r opt">计划比例</th><th class="r">8 天后实际比例</th><th class="r" title="决策日到卖出日没碰到 Major / 大促的日子">平常日子</th><th class="r opt">活动期</th><th class="r opt">平均到手变化</th><th class="r" title="到手变化的下 10% 分位数">差的 10%</th><th class="r">亏 5% 以上</th></tr></thead><tbody>
      ${R.strategies.map((r) => `<tr${r.primary && R.better ? ' class="done"' : ""}${r.report_only ? ' class="muted"' : ""}><td>${r.primary ? "★ " : ""}${esc(r.name)}</td><td class="r num opt">${r.n}</td><td class="r num opt">${r3(r.plan_ratio)}</td>
        <td class="r num ${ratioCls(r.real_ratio)}">${r3(r.real_ratio)}</td><td class="r num">${r3(r.normal_ratio)}</td><td class="r num opt">${r3(r.event_ratio)}</td><td class="r num opt">${p(r.drift)}</td>
        <td class="r num ${r.drift_p10 != null && r.drift_p10 < -0.05 ? "ratio-bad" : ""}">${p(r.drift_p10)}</td><td class="r num">${(r.loss_rate * 100).toFixed(0)}%</td></tr>`).join("")}</tbody></table></div>` : ""}
      ${R.corr && R.corr.length ? `<h3>7 日走势是跟随还是反向</h3><div class="tablewrap"><table><thead><tr><th>特征</th><th class="r">天数</th><th class="r" title="每天在候选里算一次和“8 天后 Steam 到手变化”的秩相关，取平均">平均秩相关</th><th class="r">90% 区间</th><th>结论</th></tr></thead><tbody>
        ${R.corr.map((c) => `<tr><td>${esc(c.label)}</td><td class="r num">${c.n}</td><td class="r num">${c.mean == null ? "—" : c.mean.toFixed(3)}</td><td class="r num">${c.ci ? c.ci.map((v) => v.toFixed(3)).join(" 到 ") : "—"}</td><td>${esc(c.verdict)}</td></tr>`).join("")}</tbody></table></div>
        <p class="small muted">走势类特征正相关 = 跟随（涨了的接着涨），负相关 = 反向（涨了的会回落）。只报告，不会自动改护栏阈值。</p>` : ""}
      ${rulesBlock(R.rules)}
      <p class="small muted">注意：只用了今天还能在 CSQAQ 查到的饰品，榜单池是今天 SkinPan 榜单上的饰品，结果可能偏好；没有 Steam 成交量历史，所以没按成交量筛选、每种等额投入；价格是挂单最低价，实际比例会差一点；Major 和大促前后单独统计。判定标准在看到结果之前就定好了，只看主策略，其余排序只展示。</p>` : ""}
  </div>`;
}

// v0.17：历史回测给护栏阈值的建议（通过事先定好的六条才出现），点“采用”才改设置
function guardAdvice() {
  const R = S.btHist && S.btHist.result, G = R && R.rules && R.rules.guards;
  if (!G) return "";
  const rows = G.rows.filter((r) => r.chosen);
  const fmt = (k, v) => k === "max_lag_pct" && !v ? "不拦" : k === "max_drop_pct" && v >= 100 ? "不拦" : `${v}%`;
  if (!rows.length) return `<p class="small muted">历史回测（3 年、去掉冷门饰品）：${G.compared} 个候选阈值都没有按事先定好的标准通过，护栏保持现在的设置。</p>`;
  return rows.map((r) => {
    const on = S.cfg && Number(S.cfg[r.key]) === r.value;
    return `<p class="small">历史回测建议：<b>${esc(r.label)}</b> ${fmt(r.key, r.current)} → <b>${fmt(r.key, r.value)}</b>（早两年 8 天后比例平均 ${r.mean > 0 ? "+" : ""}${r.mean.toFixed(4)}，约多到手 ${(-r.mean / 0.75 * 100).toFixed(1)}%）
      ${on ? `已采用 <button class="btn ghost sm" data-act="guard-set" data-key="${r.key}" data-value="${r.current}">改回 ${fmt(r.key, r.current)}</button>` : `<button class="btn sm primary" data-act="guard-set" data-key="${r.key}" data-value="${r.value}" data-adopt="1">采用</button>`}</p>`;
  }).join("");
}

function rulesBlock(X) {
  if (!X) return "";
  if (!X.ready) return X.note ? `<h3>活动期开批 / 护栏阈值（v0.17）</h3><p class="small muted">${esc(X.note)}</p>` : "";
  const f4 = (v) => v == null ? "—" : (v >= 0 ? "+" : "") + v.toFixed(4);
  const ok = (b) => b ? "✓" : "✗";
  const ED = X.event_delay || {}, G = X.guards || { rows: [] };
  const evTable = (e) => `<p class="small"><b>${esc(e.label)}</b>：${e.passed ? "推迟开批有用（四条都满足）" : "推迟开批的差别不明显"}——${e.episodes} 次活动，推迟到最近的安全日（平均等 ${e.wait ?? "—"} 天）8 天后比例平均 ${f4(e.mean)}（${e.negative}/${e.episodes} 次更好）；固定推迟 7 天 ${f4(e.delay7)}；早两年 ${f4(e.early)}，近一年 ${f4(e.recent)}；其中买入时的比例差 ${f4(e.plan)}。
      <span class="muted">${ok(e.checks.effect)} 平均至少低 0.010 · ${ok(e.checks.episodes)} 至少 3 次、2/3 方向一致 · ${ok(e.checks.delay7)} 推迟 7 天也更好 · ${ok(e.checks.periods)} 早两年和近一年方向一致</span></p>
    ${e.events.length ? `<details><summary class="small muted">每次活动</summary><div class="tablewrap"><table><thead><tr><th>活动</th><th class="r">风险日</th><th class="r">推迟 − 当天</th><th class="r">买入比例差</th><th class="r">平均等</th><th class="r">推迟 3 天</th><th class="r">推迟 7 天</th></tr></thead><tbody>
      ${e.events.map((r) => `<tr><td>${esc(r.name)}${r.early ? "" : ' <span class="tag grey">近一年</span>'}</td><td class="r num">${r.days}</td><td class="r num">${f4(r.mean)}</td><td class="r num">${f4(r.plan)}</td><td class="r num">${r.wait ?? "—"} 天</td><td class="r num">${f4(r.d3)}</td><td class="r num">${f4(r.d7)}</td></tr>`).join("")}</tbody></table></div></details>` : ""}`;
  const fmt = (k, v) => (k === "max_lag_pct" && !v) || (k === "max_drop_pct" && v >= 100) ? "不拦" : `${v}%`;
  return `<h3>活动期开批（v0.17，事先定好的标准）</h3>
    <p class="small muted">${X.span ? `${esc(X.span[0])} 到 ${esc(X.span[1])}，` : ""}去掉冷门饰品（30 天里 Steam 有价不到 25 天或变动不到 8 次）后只看比例 + 现在的护栏回放 ${X.decisions} 天。app 标成“开批会在风险期卖出”的日子，和推迟到之后第一个安全日比；负数 = 推迟更好。</p>
    ${["sale", "major"].filter((k) => ED[k]).map((k) => evTable(ED[k])).join("")}
    <h3>“接飞刀”护栏阈值</h3>
    <p class="small muted">每条规则单独换一个候选值，其余保持现在的设置；判定用早两年（没看过的数据），近一年只看方向。共比了 ${G.compared} 个候选值；同一条规则有几个通过时选离现在近的（★）。</p>
    <div class="tablewrap"><table><thead><tr><th>规则</th><th class="r">现在 → 候选</th><th class="r">早两年差</th><th class="r">90% 区间</th><th class="r opt">平常日子</th><th class="r opt">B / C</th><th class="r opt">亏 5%+</th><th class="r opt">凑够一批的天数</th><th class="r">近一年</th><th class="r opt" title="今天在售数最少的 1/4 去掉后（只报告）">去冷门</th><th class="r opt" title="换阈值后多拦下 / 多放进来的候选，8 天后到手平均变化（只报告）">变化的候选</th><th>结论</th></tr></thead><tbody>
    ${G.rows.map((r) => `<tr${r.chosen ? ' class="done"' : ""}><td>${r.chosen ? "★ " : ""}${esc(r.label)}</td><td class="r num">${fmt(r.key, r.current)} → ${fmt(r.key, r.value)}</td><td class="r num">${f4(r.mean)}</td><td class="r num">${r.ci.map(f4).join(" 到 ")}</td>
      <td class="r num opt">${f4(r.normal)}</td><td class="r num opt">${f4(r.B)} / ${f4(r.C)}</td><td class="r num opt">${(r.loss_cur * 100).toFixed(0)}% → ${(r.loss_new * 100).toFixed(0)}%</td><td class="r num opt">${r.days_cur} → ${r.days_new}</td>
      <td class="r num">${f4(r.recent)}</td><td class="r num opt">${f4(r.liquid)}</td><td class="r num opt">${r.flipped ? `${r.flipped} 个 ${r.flipped_drift == null ? "" : (r.flipped_drift * 100).toFixed(1) + "%"}` : "—"}</td>
      <td class="small">${r.passed ? "通过" : "没通过：" + Object.entries(r.checks).filter(([, v]) => !v).map(([k]) => ({ effect: "差不够大", normal: "平常日子", groups: "B/C 方向", loss: "亏损变多", days: "拦得太狠", recent: "近一年方向" })[k]).join("、")}</td></tr>`).join("")}</tbody></table></div>
    <p class="small muted">通过的阈值会在“准备与设置 → 风险护栏”里出现“采用”按钮，点了才改。注意：早两年的饰品集合是今天选的（幸存者偏差更重），回测没有 Steam 成交量历史，价格是挂单最低价。</p>`;
}

function refreshHistCard() {
  const el = $("#bt-hist");
  if (el) el.outerHTML = histCard();
}

function trackCard(tr) {
  if (!tr || !tr.length) return "";
  const pct = (v) => v == null ? "—" : (v >= 0 ? "+" : "") + (v * 100).toFixed(1) + "%";
  return `<details class="card"><summary><b>饰品战绩</b> <span class="small muted">${tr.length} 种 · ${tr.filter((t) => t.poor).length} 种表现差，生成清单时会排到后面</span></summary>
    <div class="tablewrap"><table><thead><tr><th>饰品</th><th class="r">批数</th><th class="r">卖出/收到</th><th class="r">实际比例</th><th class="r">到手偏差</th><th class="r">平均几天卖出</th><th></th></tr></thead><tbody>
    ${tr.map((t) => `<tr><td class="name">${esc(t.name_zh || t.name)}<small>${esc(t.name)}</small></td><td class="r num">${t.batches}</td>
      <td class="r num">${t.sold}/${t.received}</td><td class="r num ${ratioCls(t.ratio)}">${r3(t.ratio)}</td>
      <td class="r num ${t.drift != null && t.drift < -0.05 ? "ratio-bad" : ""}">${pct(t.drift)}</td><td class="r num">${t.avg_days ?? "—"}</td>
      <td>${t.poor ? `<span class="tag manual">降权</span>` : ""}</td></tr>`).join("")}
    </tbody></table></div>
    <p class="small muted">到手偏差 = 实际到手 ÷ 计划到手 − 1。收到 2 件以上、平均少到手超过 5% 或一成以上没卖出的饰品会被降权（不会被删掉，只是排到后面）；想彻底不用可以拉黑。</p></details>`;
}

function backupCard() {
  const B = S.backups;
  const kinds = { auto: "每日自动", manual: "手动", "before-restore": "恢复前自动" };
  const size = (n) => n > 1048576 ? (n / 1048576).toFixed(1) + " MB" : Math.max(1, Math.round(n / 1024)) + " KB";
  return `<div class="card"><div class="row between"><h2>账本备份</h2>
      <div class="row"><button class="btn" data-act="backup-create">立即备份</button><button class="btn ghost" data-act="backup-reveal">在访达中显示</button></div></div>
    <p class="small muted">App 在后台每天自动备份一次账本和设置（最多保留 ${B ? B.keep_auto : 14} 个自动备份）。备份里不含 ITAD Key。恢复前会先把当前状态再备份一次。</p>
    ${B && B.backups.length ? `<div class="tablewrap"><table><thead><tr><th>时间</th><th>类型</th><th class="r">大小</th><th></th></tr></thead><tbody>
      ${B.backups.slice(0, 12).map((b) => `<tr><td class="num">${esc(b.created.slice(0, 16))}</td><td>${esc(kinds[b.kind] || b.kind)}</td><td class="r num small">${size(b.size)}</td>
        <td><button class="btn ghost sm" data-backup-restore="${esc(b.name)}">从这里恢复</button></td></tr>`).join("")}</tbody></table></div>
      ${B.backups.length > 12 ? `<p class="small muted">还有 ${B.backups.length - 12} 个更早的备份，在访达里可以看到。</p>` : ""}`
      : `<p class="muted">还没有备份。</p>`}</div>`;
}

// ---------------- 准备与设置 ----------------
const SETUP = [
  ["2fa", "开通 Steam 手机令牌并用满 7 天以上", "没有令牌或不满 7 天，交易和挂单会被暂扣，最长 15 天。", null],
  ["market", "确认社区市场可以使用", "一般要求：令牌满 15 天、过去一年有过 Steam 消费、最近没改密码或在新设备登录。", "https://steamcommunity.com/market/"],
  ["public", "把库存隐私设为“公开”", "个人资料 → 编辑 → 隐私设置 → 库存：公开。第三方平台和本程序都需要能读取你的库存。", "https://steamcommunity.com/my/edit/settings"],
  ["tradeurl", "复制你的交易链接", "页面最下方“第三方网站”一栏，以 https://steamcommunity.com/tradeoffer/new/?partner= 开头。", "https://steamcommunity.com/my/tradeoffers/privacy"],
  ["buff", "注册 BUFF，绑定 Steam 账号和交易链接", "官网 buff.163.com，认准域名。只通过 Steam 官方登录页授权，买家不需要提供 API Key。", "https://buff.163.com/"],
  ["apikey", "检查并作废陌生的 Steam API Key", "如果页面显示了一个不是你自己申请的 Key，立即撤销并修改密码。", "https://steamcommunity.com/dev/apikey"],
  ["see", "安装 Steam Economy Enhancer 脚本", "装好 Tampermonkey 后打开这个链接，点“安装”。Chrome 138 以后要在 Tampermonkey 的扩展详情里打开“允许用户脚本”；还不生效就打开扩展页右上角的“开发者模式”。建议：用一个只装 Tampermonkey + SEE 的独立 Chrome 用户专门登录 Steam；可以在 Tampermonkey 里关掉这个脚本的自动更新，看过 GitHub 的改动再手动更新；不要在任何插件里填 Steam API Key；不建议用 Steam Inventory Helper（它能读所有网站的数据和 Cookie，2017 年出过监控浏览记录的事）。", "https://raw.githubusercontent.com/Nuklon/Steam-Economy-Enhancer/master/code.user.js"],
];

function pSetup() {
  const c = S.cfg;
  if (!c) return `<div class="page"><p class="muted">加载中…</p></div>`;
  const done = c.setup || {};
  const n = SETUP.filter((s) => done[s[0]]).length;
  const num = (k, label, step, min, max) => `<label class="field">${label}<input type="number" data-cfg="${k}" value="${c[k]}" step="${step}" min="${min}" max="${max}"></label>`;
  return `<div class="page">
    <div class="page-head"><div><h1>准备与设置</h1><p class="sub">程序不会向你索要密码、令牌文件、API Key 或 Cookie。</p></div></div>
    ${c.config_warning ? `<div class="note bad">${esc(c.config_warning)}</div>` : ""}
    <div class="card"><div class="row between"><h2>首次准备</h2><span id="setupCount" class="tag ${n === SETUP.length ? "auto" : "manual"}">${n}/${SETUP.length}</span></div>
      ${SETUP.map(([k, t, d, url]) => `<div class="row between" style="align-items:flex-start;border-top:1px solid var(--line);padding-top:12px">
        <label class="chk" style="flex:1;min-width:260px"><input type="checkbox" data-setup="${k}" ${done[k] ? "checked" : ""}><span><b>${esc(t)}</b><br><span class="small muted">${esc(d)}</span></span></label>
        ${url ? `<button class="btn sm" data-open="${esc(url)}">打开</button>` : ""}</div>`).join("")}
    </div>
    <div class="card"><h2>Steam 个人资料链接（可选）</h2>
      <p class="muted small">填了之后，程序能读取你的公开库存，自动确认收货、推算卖出件数。只读公开数据。在 Steam 里点头像 → 个人资料，复制浏览器地址栏的链接。</p>
      <div class="row"><input type="url" id="profile" class="wide" style="flex:1;min-width:260px" placeholder="https://steamcommunity.com/profiles/7656… 或 https://steamcommunity.com/id/…" value="${esc(c.steam_profile || "")}">
        <button class="btn primary" data-act="verify-profile">验证并保存</button></div>
      ${c.steamid64 ? `<p class="small">已识别 Steam ID：<span class="mono">${esc(c.steamid64)}</span></p>` : ""}
      <p id="profileMsg" class="small"></p></div>
    <div class="card"><h2>选饰品条件</h2>
      <div class="grid g4">${num("min_price_cny", "单件最低价（元）", 1, 1, 5000)}${num("max_price_cny", "单件最高价（元）", 1, 1, 20000)}
        ${num("min_ratio", "最低比例", 0.01, 0.3, 1)}${num("max_ratio", "最高比例", 0.01, 0.5, 1)}
        ${num("min_steam_volume_24h", "Steam 24h 成交至少", 1, 1, 10000)}${num("kinds_per_batch", "每批分散几种", 1, 1, 8)}
        ${num("pad_percent", "余量（%）", 1, 0, 30)}${num("protection_days", "交易保护期（天）", 1, 1, 15)}
        ${num("case_min_steam", "武器箱最低 Steam 价（元）", 0.1, 0.1, 100)}</div>
      <p class="small muted">最低比例用来排除“比例低得可疑”的饰品，通常是 Steam 挂单价卖不掉的冷门货。</p>
      <h3 style="margin-top:14px">风险护栏</h3>
      <div class="grid g4">${num("max_sigma_pct", "周波动上限（%）", 0.5, 1, 100)}${num("max_rise_pct", "7 日涨幅上限（%）", 1, 1, 200)}</div>
      <p class="small muted">周波动超过上限、或 7 天内涨幅超过上限的饰品不选（在购物清单的“看看没选的”里写明原因）。参考：2026-11-23 起的 2000 条 SkinPan 记录里，周波动中位数 1.6%、90% 的饰品低于 3.3%，超过 10% 的只有 1.4%。7 天跌 8% 以上的本来就不选。</p></div>
    <div class="card"><div class="row between"><h2>IsThereAnyDeal API Key（可选）</h2>
        <span class="tag ${c.itad_key_set ? "auto" : "grey"}">${c.itad_key_set ? `已设置 · …${esc(c.itad_key_hint)}` : "未设置"}</span></div>
      <p class="small muted">用来查愿望单游戏的 Steam 国区史低和完整价格历史。免费注册：登录 isthereanydeal.com，在“My Apps”里新建应用，复制 API Key。Key 只保存在本机，只发给 api.isthereanydeal.com，页面上不会再显示完整的 Key。</p>
      <div class="row"><input type="password" id="itadKey" placeholder="${c.itad_key_set ? "已设置；要更换就粘贴新的 Key" : "粘贴 API Key"}" style="flex:1;min-width:260px" autocomplete="off">
        <button class="btn primary" data-act="itad-save">保存</button>${c.itad_key_set ? `<button class="btn ghost" data-act="itad-clear">清除</button>` : ""}
        <button class="btn ghost" data-open="https://isthereanydeal.com/apps/my/">打开 My Apps</button></div></div>
    <div class="card"><div class="row between"><h2>CSQAQ 数据令牌（建议填）</h2>
        <span class="tag ${c.csqaq_token_set ? "auto" : "grey"}">${c.csqaq_token_set ? `已设置 · …${esc(c.csqaq_token_hint)}` : "未设置"}</span></div>
      <p class="small muted">CSQAQ（csqaq.com）是国内的 CS2 饰品数据站，免费开放数据接口（非商用）。填了以后：周波动和 30 天走势用 Steam 真实历史价；生成清单时给比例最好的几件补上 Steam 和 BUFF 的 7 日涨跌（武器箱也有）；保护期里每 3 小时按现价估一次值。获取：在 csqaq.com 注册登录 → 点头像 → 查看 ApiToken，复制令牌；同一个窗口里把本机 IP 加进白名单（“自动获取”）。令牌只保存在本机，只发给 api.csqaq.com，页面上不再显示完整令牌。</p>
      <div class="row"><input type="password" id="csqaqToken" placeholder="${c.csqaq_token_set ? "已设置；要更换就粘贴新的令牌" : "粘贴 ApiToken"}" style="flex:1;min-width:260px" autocomplete="off">
        <button class="btn primary" data-act="csqaq-save">保存</button>${c.csqaq_token_set ? `<button class="btn ghost" data-act="csqaq-bind" title="IP 变了（换网络）时点一下：把现在的 IP 绑到令牌白名单">绑定本机 IP</button><button class="btn ghost" data-act="csqaq-clear">清除</button>` : ""}
        <button class="btn ghost" data-open="https://csqaq.com/home">打开 CSQAQ</button></div></div>
    <div class="card"><h2>风险护栏（v0.15 补充）</h2>
      <div class="grid g4">${num("max_drop_pct", "7 日跌幅上限（%）", 1, 1, 100)}${num("max_buy_drop_pct", "买入平台 7 日跌幅上限（%）", 1, 1, 100)}${num("max_lag_pct", "Steam 滞后上限（%，0 = 不拦）", 1, 0, 100)}${num("mark_alert_pct", "持仓下跌提醒（%）", 1, 1, 50)}</div>
      <label class="chk"><input type="checkbox" data-cfg-bool="skip_old_major_stickers" ${c.skip_old_major_stickers ? "checked" : ""}><span>新 Major 前后不选往届 Major 的印花（不勾选时只在清单里提示）</span></label>
      <p class="small muted">Steam 价 7 天跌超过上限、或买入平台（BUFF）7 天跌超过上限的饰品不选：平台先暴跌、Steam 价还没跟上时比例显得很好，卖出时往往已经跟着跌了。Steam 滞后 = BUFF 7 天比 Steam 7 天多跌的部分（v0.17，默认不拦）。持仓按现价估计比计划少这么多时提醒一次。</p>
      ${guardAdvice()}</div>
    <div class="card"><h2>选饰品的排序</h2>
      <p>${c.rank_mode === "risk" ? `现在：<b>风险调整比例</b>（比例 ÷ (1 − 周波动)）。 <button class="btn ghost sm" data-act="rank-set" data-mode="ratio">改回只看比例</button>` : "现在：<b>只看比例</b>。"}</p>
      <p class="small muted">只有“账本 → 历史回测”按事先定好的六条标准通过后，才能改用风险调整排序（按钮出现在回测结论下面）。</p></div>
    <div class="card"><h2>比例到价提醒</h2>
      <label class="chk"><input type="checkbox" data-cfg-bool="auto_scan" ${c.auto_scan ? "checked" : ""}><span>App 开着时自动扫描，最好的比例低于阈值就发系统通知</span></label>
      <div class="row">${num("auto_scan_hours", "每隔几小时", 0.5, 0.5, 48)}${num("alert_below", "比例阈值", 0.01, 0.5, 1)}</div></div>
    <div class="row end"><button class="btn primary" data-act="save-config">保存设置</button></div>
    <div class="card"><div class="row between"><h2>饰品黑名单</h2><span class="tag grey">${S.blacklist ? S.blacklist.length : 0} 件</span></div>
      <p class="small muted">扫描和选饰品会自动跳过这些饰品。在行情页、购物清单或一批结束时点“拉黑”加入。</p>
      ${S.blacklist && S.blacklist.length ? `<div class="tablewrap"><table><thead><tr><th>饰品</th><th>原因</th><th>加入时间</th><th></th></tr></thead><tbody>
        ${S.blacklist.map((b) => `<tr><td class="name">${esc(b.name_zh)}<small>${esc(b.name)}</small></td><td>${esc(b.reason)}</td><td class="num small">${esc(b.added_at.slice(0, 16))}</td>
          <td><button class="btn ghost sm" data-unban="${esc(b.name)}">移除</button></td></tr>`).join("")}</tbody></table></div>`
        : `<p class="muted">黑名单是空的。</p>`}
    </div>
    ${backupCard()}
    <div class="card"><div class="row between"><h2>日志与诊断</h2>
        <div class="row"><button class="btn" data-act="logs-export">导出诊断包</button><button class="btn ghost" data-act="logs-reveal">打开日志文件夹</button><button class="btn ghost" data-act="logs-tail">查看最近日志</button></div></div>
      <p class="small muted">程序会把扫描、复核、限流、后台任务和出错情况记在 <span class="mono">data/logs/guadao.log</span>（自动滚动，最多约 10 MB）。遇到问题时点“导出诊断包”，把生成的 zip 发给开发者即可。日志和诊断包里不含 ITAD Key、页面令牌和完整的 Steam ID。</p>
      ${S.logTail ? `<p class="small muted">最新的在最上面。<button class="btn link" data-act="logs-tail">刷新</button></p><pre class="logtail">${esc(S.logTail.slice().reverse().join("\n")) || "（还没有日志）"}</pre>` : ""}</div>
    <div class="card flat"><h2>常用链接</h2>
      <div class="row">${[["SkinPan 挂刀行情", "https://skinpan.com/zh/steam-balance"], ["网易 BUFF", "https://buff.163.com/market/csgo"], ["悠悠有品", "https://www.youpin898.com/"], ["Steam 社区市场", "https://steamcommunity.com/market/"], ["挂刀充值手册", "https://claude.ai/artifact/Tj6vMYVCqtGfqgNrJTN3dY"]]
        .map(([t, u]) => `<button class="btn sm" data-open="${u}">${t}</button>`).join("")}</div>
      <p class="small muted">五条红线：不买黑卡余额；不点“撤销交易”；不站外交易；不在小号之间倒；不交出令牌、密码、API Key 和 Cookie。</p></div>
  </div>`;
}

// ---------------- 事件 ----------------
document.addEventListener("click", async (ev) => {
  const t = ev.target.closest("[data-go],[data-open],[data-act],[data-plan-del],[data-plan-add],[data-ban],[data-unban],[data-wish-add],[data-wish-remove],[data-wish-detail],[data-wish-unbuy],[data-sale-edit],[data-sale-del],[data-index-days],[data-index-series],[data-backup-restore],[data-pc-range]");
  if (!t) return;
  try {
    if (t.dataset.ban) return await banItem(t);
    if (t.dataset.unban) { S.blacklist = await api("blacklist/remove", { name: t.dataset.unban }); toast("已从黑名单移除"); return render(); }
    if (t.dataset.wishAdd) { S.wish = await api("wishlist/add", JSON.parse(t.dataset.wishAdd)); S.wishResults = (S.wishResults || []).map((g) => g.appid === JSON.parse(t.dataset.wishAdd).appid ? { ...g, added: true } : g); return render(); }
    if (t.dataset.wishRemove) {
      const id = Number(t.dataset.wishRemove);
      S.wish = await api("wishlist/remove", { appid: id });
      if (S.wishDetail && S.wishDetail.appid === id) S.wishDetail = null;
      return render();
    }
    if (t.dataset.wishDetail) return await openWishDetail(Number(t.dataset.wishDetail), t.dataset.wishName);
    if (t.dataset.wishUnbuy) { S.wish = await api("wishlist/unpurchase", { appid: Number(t.dataset.wishUnbuy) }); toast("已撤销，游戏回到愿望单"); return render(); }
    if (t.dataset.saleEdit) {
      S.saleEdit = (S.sales || []).find((r) => r.id === Number(t.dataset.saleEdit)) || null;
      render();
      const f = $("#saleName");
      if (f) { f.scrollIntoView({ behavior: "smooth", block: "center" }); f.focus({ preventScroll: true }); }
      return;
    }
    if (t.dataset.saleDel) {
      const r = (S.sales || []).find((x) => x.id === Number(t.dataset.saleDel));
      if (!(await ask(`删除“${r ? r.name : ""}”？`, "删除后，倒余额建议不再参考这个活动。", "删除"))) return;
      S.sales = await api("sales/delete", { id: Number(t.dataset.saleDel) }); S.wish = await api("wishlist"); return render();
    }
    if (t.dataset.pcRange) { S.pc = { range: t.dataset.pcRange, zoom: null }; return rerenderPriceChart(); }
    if (t.dataset.indexSeries) { S.indexSeries = t.dataset.indexSeries; return render(); }
    if (t.dataset.backupRestore) {
      const name = t.dataset.backupRestore;
      const info = ((S.backups && S.backups.backups) || []).find((b) => b.name === name);
      const label = info ? `${info.created.slice(5, 19)} 的${{ auto: "每日自动", manual: "手动", "before-restore": "恢复前自动" }[info.kind] || ""}备份` : name;
      if (!(await ask("从备份恢复？", `账本和设置会换成“${label}”里的内容（ITAD Key 保留现在的）。恢复前会先自动备份当前状态，恢复错了可以再恢复回来。`, "恢复"))) return;
      const r = await api("backup/restore", { name });
      S.backups = { backups: r.backups, keep_auto: S.backups ? S.backups.keep_auto : 14 };
      S.cfg = await api("config"); S.batch = null; S.ledger = null;
      toast(`已恢复。恢复前的状态保存在 ${r.before}`);
      return render();
    }
    if (t.dataset.indexDays !== undefined) { S.indexDays = Number(t.dataset.indexDays); S.index = await api("index", { days: S.indexDays }); return render(); }
  } catch (e) { return fail(e); }
  if (t.dataset.go) return go(t.dataset.go);
  if (t.dataset.open) return openUrl(t.dataset.open);
  if (t.dataset.planDel !== undefined) {
    const [l] = S.plan.lines.splice(Number(t.dataset.planDel), 1);
    if (l) (S.plan.skipped = S.plan.skipped || []).unshift({ ...l, why: undefined, reason: "你从清单里删掉的" });
    return render();
  }
  if (t.dataset.planAdd !== undefined) {
    const [x] = S.plan.skipped.splice(Number(t.dataset.planAdd), 1);
    if (x) S.plan.lines.push({ ...x, qty: 1, why: `你手动加入（原来没选的原因：${x.reason}）`, reason: undefined });
    return render();
  }
  const act = t.dataset.act;
  const fn = ACTIONS[act];
  if (!fn) return;
  try { await fn(t); } catch (e) { fail(e); }
});

document.addEventListener("input", (ev) => {
  const el = ev.target;
  if (el.dataset.planQty !== undefined) {
    const line = S.plan.lines[Number(el.dataset.planQty)];
    line.qty = Math.max(0, parseInt(el.value || "0", 10));
    const tr = el.closest("tr"), dn = tr && tr.querySelector(".depth"), sc = tr && tr.querySelector("[data-sell]");
    if (dn) dn.outerHTML = depthNote(line);
    if (sc) sc.outerHTML = sellCell(line);
    const t = calcTotals(S.plan.lines);
    const p = el.closest(".card").querySelector(".row.between p");
    if (p) p.innerHTML = `预计花费 <b class="mono">${yuan(t.cash)}</b>，到手余额 <b class="mono">${yuan(t.net)}</b>（目标 ${yuan(S.plan.target)}），综合比例 <b class="mono ${ratioCls(t.ratio)}">${r3(t.ratio)}</b>`;
  }
  if (el.matches("[data-buy-qty],[data-buy-price]")) {
    const tr = el.closest("tr");
    S.buyDraft[tr.dataset.line] = { qty: $("[data-buy-qty]", tr).value, price: $("[data-buy-price]", tr).value };
  }
  if (el.matches("[data-buy-price]")) {
    const tr = el.closest("tr"), l = S.batch.lines.find((x) => x.id == tr.dataset.line);
    $("[data-buy-ratio]", tr).textContent = l && l.plan_net_each ? r3(Number(el.value) / l.plan_net_each) : "—";
  }
  if (el.matches("[data-list-price]")) {
    const tr = el.closest("tr"), price = Number(el.value), ne = price ? netEach(price) : 0, buy = Number(tr.dataset.buy);
    $("[data-net]", tr).textContent = yuan(ne || null);
    const rc = $("[data-ratio]", tr);
    rc.textContent = ne ? r3(buy / ne) : "—";
    rc.className = "r num " + ratioCls(ne ? buy / ne : 0);
  }
  if (el.matches("[data-sold],[data-sold-price],[data-net-input]") && el.closest("tr[data-line]")) {
    const tr = el.closest("tr"), sold = Number($("[data-sold]", tr).value || 0);
    const priceEl = $("[data-sold-price]", tr), netEl = $("[data-net-input]", tr);
    // 记住这一行是按哪个数填的：改“已卖”件数时，以用户填的那个为准重算另一个（审查 M2）
    if (el.matches("[data-net-input]")) tr.dataset.src = "net";
    else if (el.matches("[data-sold-price]")) tr.dataset.src = "price";
    if (tr.dataset.src === "net") {
      // 到手合计是用户填的（钱包明细里的数）：反推买家支付单价，不动到手合计
      const p = priceForNet(Number(netEl.value || 0), sold).price;
      if (p) priceEl.value = p.toFixed(2);
    } else {
      const price = Number(priceEl.value || 0);
      netEl.value = price && sold ? (Math.round(netEach(price) * sold * 100) / 100).toFixed(2) : "";
    }
    sellRowHints(tr);
    updateSellTotal();
  }
  if (el.matches("[data-confirm-item]")) {
    const all = $$("[data-confirm-item]").every((x) => x.checked);
    $('[data-act="confirm"]').disabled = !all;
  }
});

document.addEventListener("change", async (ev) => {
  const el = ev.target;
  if (el.matches("[data-pick]")) {
    const i = Number(el.dataset.pick);
    el.checked ? S.scan.selected.add(i) : S.scan.selected.delete(i);
    const b = $('[data-act="plan-from-scan"]');
    if (b) b.textContent = (S.scan.selected.size ? `用选中的 ${S.scan.selected.size} 种开新批次` : "用这些结果开新批次") + " →";
  }
  if (el.id === "wishSort") { S.wishSort = el.value; return render(); }
  if (el.id === "scanKind") {
    S.scan.kind = el.value; S.scan.rows = null; S.scan.selected = new Set(); render();
    api("config", { scan_kind: el.value }).then((c) => { S.cfg = c; }).catch(() => {});
    return;
  }
  if (el.id === "saleKind") {
    // 改类型：没改过的风险天数（留空）跟着新类型的默认值走，填过的保留
    const def = KIND_DEF[el.value] || [0, 0], old = KIND_DEF[el.dataset.kindPrev] || [0, 0];
    for (const [id, i] of [["saleRiskB", 0], ["saleRiskA", 1]]) {
      const inp = $("#" + id);
      if (!inp) continue;
      if (inp.value !== "" && Number(inp.value) === old[i]) inp.value = "";
      inp.placeholder = "默认 " + def[i];
    }
    el.dataset.kindPrev = el.value;
    return;
  }
  if (el.matches("[data-setup]")) {
    try {
      S.cfg = await api("config", { setup: { [el.dataset.setup]: el.checked } });
      const n = SETUP.filter((x) => (S.cfg.setup || {})[x[0]]).length, tag = $("#setupCount");
      if (tag) { tag.textContent = `${n}/${SETUP.length}`; tag.className = "tag " + (n === SETUP.length ? "auto" : "manual"); }
    } catch (e) { el.checked = !el.checked; fail(e); }
  }
});

async function openWishDetail(appid, name) {
  S.wishDetail = { appid, name, data: null };
  if (S.pc) S.pc.zoom = null;  // 换了游戏，缩放区间不沿用
  render();
  const el = $("#wishDetail");
  if (el) el.scrollIntoView({ behavior: "smooth", block: "start" });
  try {
    const data = await runJob(api("wishlist/detail", { appid }));
    if (S.wishDetail && S.wishDetail.appid === appid) { S.wishDetail.data = data; render(); const d = $("#wishDetail"); if (d) d.scrollIntoView({ block: "start" }); }
  } catch (e) { S.wishDetail = null; render(); throw e; }
}

async function banItem(t) {
  const name = t.dataset.ban, zh = t.dataset.banZh || name;
  if (!(await ask(`把“${zh}”加入黑名单？`, "以后扫描和选饰品都会自动跳过它。可以在“准备与设置”里移除。", "加入黑名单", false))) return;
  S.blacklist = await api("blacklist/add", { name, name_zh: zh, reason: t.dataset.banReason || "手动加入" });
  if (t.dataset.banPlan !== undefined && S.plan) S.plan.lines.splice(Number(t.dataset.banPlan), 1);
  if (t.dataset.banScan !== undefined && S.scan.rows) { S.scan.rows = S.scan.rows.filter((r) => r.name !== name); S.scan.selected = new Set(); }
  if (S.poor) S.poor = S.poor.filter((x) => x.name !== name);
  toast(`已拉黑：${zh}`);
  render();
}

function clearDraft(id) {
  const next = {};
  for (const k of Object.keys(S.buyDraft)) if (k !== String(id)) next[k] = S.buyDraft[k];
  S.buyDraft = next;
}

// 批次完成：问一句要不要把到手加到“钱包现有余额”（愿望单的预算用它），点确定才改
async function offerWallet(b) {
  const net = b && b.summary && b.summary.net;
  if (!(net > 0)) return;
  const cur = Number((S.cfg && S.cfg.wallet_cny) || 0);
  if (!(await ask("加到钱包余额？", `第 ${b.id} 批到手 ${yuan(net)}。要把它加到“钱包现有余额”吗？（${yuan(cur)} → ${yuan(cur + net)}，愿望单按这个算预算。以后也可以在愿望单页自己改。）`, "加上", false))) return;
  try { S.cfg = await api("config", { wallet_cny: Math.round((cur + net) * 100) / 100 }); toast(`钱包余额已改为 ${yuan(S.cfg.wallet_cny)}`); }
  catch (e) { fail(e); }
}

async function refreshBatch(data) {
  S.batch = data;
  if (data && !["done", "cancelled"].includes(data.status)) setBatchView(data.id);
  else if (data) setBatchView("new");
  try { S.batches = await api("batches"); } catch (e) { /* 切换条下次再刷新 */ }
  S.receipt = S.waitInfo = S.suggest = S.sell = null;
  if (!data || data.status !== "buy") { S.buyDraft = {}; S.buffQuotes = null; }
  if (!data || data.status !== "sell") S.watch = null;
  $("#navDot").hidden = !(S.batches || []).length;
  if (data && data.status === "done") {
    S.lastDone = data; S.batch = null; S.plan = null; S.planTarget = null; S.poor = null;
    setTimeout(() => offerWallet(data), 400);
    api(`batch/${data.id}/poor`).then((x) => { S.poor = x; if (S.page === "batch") render(); }).catch(() => {});
  }
  if (data && data.status === "cancelled") { S.batch = null; }
  render();
  if (S.batch && S.batch.status === "list") ACTIONS.suggest().catch(fail);
}

const ACTIONS = {
  async "make-plan"() {
    const target = Number($("#target").value), engine = $("#engine").value;
    if (!(target > 0)) throw Object.assign(new Error("请输入目标余额"), { userInput: true });
    S.planTarget = target;  // 生成过程中页面会重绘，输入框要保持用户填的数
    S.planBusy = { label: engine === "hangdao" ? "steam-hangdao-calc 拉取行情中" : "复核 Steam 实时价", progress: 0, total: 0 };
    S.plan = null; render();
    try {
      const cands = engine === "default" && S.scan.rows && S.scan.useForPlan ? S.scan.useForPlan : undefined;
      const kind = cands && cands[0] && cands[0].kind ? cands[0].kind : scanKind();
      S.plan = await runJob(api("plan", { target, engine, candidates: cands, kind }), (j) => {
        S.planBusy = { ...jobPhase(j, "复核 Steam 实时价"), progress: j.progress, total: j.total };
        paintProgress(S.planBusy);
      });
      S.lastDone = null;
    } finally { S.planBusy = null; S.scan.useForPlan = null; render(); }
  },
  async "create-batch"() {
    const lines = S.plan.lines.filter((l) => l.qty > 0);
    const data = await api("batch", { target: S.plan.target, lines, kind: S.plan.kind || "skin" });
    S.plan = null; toast(`已创建第 ${data.id} 批`); refreshBatch(data);
    if (data.snapshot && !data.snapshot.ok && S.cfg && S.cfg.steamid64) toast("没能记录下单前的库存：" + data.snapshot.reason, true);
  },
  async "step-back"() {
    const b = S.batch;
    const future = b.unlock_at && new Date(b.unlock_at.replace(" ", "T")) > new Date();
    const T = {
      buy: ["回到选饰品？", "这一批会作废（还没记录任何买入，不计入统计），购物清单带回选饰品页，可以改了再确认。已经记录了买入的批次不能回去：改件数或单价直接在下单页改。"],
      receive: ["回到下单？", "已记录的买入件数和单价都保留，可以修改后再点“下单完成”。"],
      wait: ["回到收货？", "收到的件数保留、可以改。保护期仍按第一次确认收货的时间算，重新确认后不会从头再等 7 天。"],
      list: b.protected && future
        ? ["回到交易保护期？", "保护期还没结束，回到倒计时。库存核对结果和建议挂单价会清掉，回来时重新获取。"]
        : ["回到收货？", `${b.protected ? "保护期已经结束，所以直接回到收货（重新确认后仍按原来的解锁时间，马上回到上架）。" : "TF2 钥匙没有保护期，直接回到收货。"}收到的件数保留、可以改。`],
      confirm: ["回到上架？", "挂单价保留，可以修改。已经在 Steam 上挂出去的不受影响。"],
      sell: ["回到手机确认？", "只有还没保存过成交时可以回去。"],
    }[b.status];
    if (!T || !(await ask(T[0], T[1], "回到上一步", false))) return;
    const data = await api(`batch/${b.id}/back`, {});
    if (data.plan) { S.plan = data.plan; S.planTarget = data.plan.target; S.lastDone = null; }
    toast(data.plan ? `第 ${b.id} 批已作废，清单已带回选饰品` : `已回到“${data.status_zh}”`);
    refreshBatch(data);
  },
  async "cancel-batch"() {
    if (!(await ask("取消这一批？", "这一批还没有记录任何买入，取消后不计入统计。这个操作不能撤销。", "取消本批"))) return;
    refreshBatch(await api(`batch/${S.batch.id}/cancel`, {}));
    toast("已取消");
  },
  async "end-batch"() {
    if (!(await ask("提前结束这一批？", "买入的支出照常计入统计，到手金额只算已经记录的成交。没卖出的饰品留在你的库存里，以后自己处理。\n\n适合：饰品不想卖了、卖不动、或者不打算再跟踪。这个操作不能撤销。", "提前结束", false))) return;
    refreshBatch(await api(`batch/${S.batch.id}/end`, {}));
    toast("本批已结束，账本已导出");
  },
  async "buy-save"(btn) {
    const tr = btn.closest("tr");
    const qty = Number($("[data-buy-qty]", tr).value), price = Number($("[data-buy-price]", tr).value);
    if (qty > 0 && !(price > 0)) throw new Error("请填写实际单价");
    const data = await api(`batch/${S.batch.id}/buy`, { line_id: Number(tr.dataset.line), qty, price });
    clearDraft(tr.dataset.line);
    refreshBatch(data);
  },
  async "buy-skip"(btn) {
    const id = btn.closest("tr").dataset.line;
    const data = await api(`batch/${S.batch.id}/buy`, { line_id: Number(id), skipped: true });
    clearDraft(id);
    refreshBatch(data);
  },
  async "buff-refresh"() {
    const src = liveSrc();
    S.busy = { label: `查询${src}实时价` }; render();
    try {
      const bid = S.batch.id, r = await runJob(api(`batch/${bid}/buff`, {}));
      if (!sameBatch(bid)) return;
      S.buffQuotes = r.quotes;
      toast(Object.keys(r.quotes).length ? `已更新${src}实时价` : `没取到${src}实时价，请直接看平台页面`, !Object.keys(r.quotes).length);
    } finally { S.busy = false; render(); }
  },
  async relist(btn) {
    const tr = btn.closest("tr"), price = Number($("[data-relist-price]", tr).value);
    if (!(price > 0)) throw new Error("请填写新的挂单价");
    await relistLine(tr, price);
  },
  async "relist-from-sale"(btn) {
    const tr = btn.closest("tr"), price = Number($("[data-sold-price]", tr).value);
    if (!(price > 0)) throw new Error("请先填成交单价");
    $("[data-relist-price]", tr).value = price.toFixed(2);
    await relistLine(tr, price);
  },
  async watch() {
    S.busy = { label: "检查挂单" }; render();
    try { const bid = S.batch.id, r = await runJob(api(`batch/${bid}/watch`, {})); if (sameBatch(bid)) S.watch = r; }
    finally { S.busy = false; render(); }
  },
  async "wish-search"() {
    const term = $("#wishTerm").value.trim();
    if (!term) throw new Error("请输入游戏名");
    S.wishResults = await api("wishlist/search", { term }); render();
    const i = $("#wishTerm"); if (i) { i.value = term; }
  },
  async "wish-refresh"() {
    S.busy = { label: "查询 Steam 商店价格", progress: 0, total: 0 }; render();
    try {
      S.wish = await runJob(api("wishlist/refresh", {}), (j) => { S.busy = { ...jobPhase(j, "查询 Steam 商店价格"), progress: j.progress, total: j.total }; paintProgress(S.busy); });
      const n = (S.wish.alerts || []).length;
      toast((S.wish.has_key ? `价格和史低已更新${n ? `，有 ${n} 条新提醒` : ""}` : "价格已更新") + wishSyncText(S.wish));
      if (S.wishDetail) openWishDetail(S.wishDetail.appid, S.wishDetail.name).catch(fail);
    } finally { S.busy = false; render(); }
  },
  async "wish-import"() {
    S.busy = { label: "读取 Steam 愿望单", progress: 0, total: 0 }; render();
    try {
      S.wish = await runJob(api("wishlist/import", {}), (j) => { S.busy = { ...jobPhase(j, "导入中"), progress: j.progress, total: j.total }; paintProgress(S.busy); });
      toast(`导入了 ${S.wish.imported} 个游戏` + (S.wish.skipped ? `，还有 ${S.wish.skipped} 个超出单次上限，可以再点一次` : "") + wishSyncText(S.wish, true));
    } finally { S.busy = false; render(); }
  },
  async "wish-wallet"() {
    S.cfg = await api("config", { wallet_cny: $("#wallet").value });
    S.wish = await api("wishlist"); render(); toast("已保存钱包余额");
  },
  async "wish-plan"(btn) {
    S.planTarget = Math.ceil(Number(btn.dataset.amount) || S.wish.need);
    S.plan = null; go("batch?new");
    setTimeout(() => toast(`目标余额已填为 ¥${S.planTarget}，点“生成购物清单”`), 300);
  },
  "wish-detail-close"() { S.wishDetail = null; render(); },
  async "wish-alerts"(btn) {
    const v = $("#wishTarget").value;
    S.wish = await api("wishlist/alerts", { appid: Number(btn.dataset.appid), target_price: v === "" ? null : Number(v), alert_on_low: $("#wishAlertLow").checked });
    toast("提醒已保存，App 开着时每天检查一次价格");
    if (S.wishDetail) openWishDetail(S.wishDetail.appid, S.wishDetail.name).catch(fail);
  },
  async "wish-purchase"(btn) {
    const price = Number($("#buyPrice").value), rv = $("#buyRatio").value;
    if (!(price >= 0)) throw new Error("请填写实际支付的价格");
    const name = S.wishDetail && S.wishDetail.data ? S.wishDetail.data.game.name : "这个游戏";
    if (!(await ask(`把“${name}”记为已购买？`, `支付 ¥${price.toFixed(2)}${rv ? `，按挂刀比例 ${rv} 折算现金 ¥${(price * Number(rv)).toFixed(2)}` : ""}。之后它会移到“已购买”，不再计入愿望单合计。可以撤销。`, "记为已购买", false))) return;
    S.wish = await api("wishlist/purchase", { appid: Number(btn.dataset.appid), price, ratio: rv === "" ? null : Number(rv) });
    S.wishDetail = null; toast("已记为已购买"); render();
  },
  async "sale-save"() {
    const e = S.saleEdit || {};
    S.sales = await api("sales/save", { id: e.id || null, name: $("#saleName").value, kind: $("#saleKind").value, start: $("#saleStart").value, end: $("#saleEnd").value,
      risk_before: $("#saleRiskB").value === "" ? null : Number($("#saleRiskB").value), risk_after: $("#saleRiskA").value === "" ? null : Number($("#saleRiskA").value), note: e.note || "" });
    S.saleEdit = null; S.wish = await api("wishlist"); S.events = await api("events").catch(() => S.events); toast("活动日历已更新"); render();
  },
  "sale-cancel"() { S.saleEdit = null; render(); },
  async "itad-save"() {
    const v = $("#itadKey").value.trim();
    if (!v) throw new Error("请先粘贴 API Key");
    S.cfg = await api("config", { itad_key: v }); render();
    toast(S.cfg.itad_warning || "ITAD Key 已验证并保存。到愿望单点“刷新价格和史低”试试", !!S.cfg.itad_warning);
  },
  async "itad-clear"() {
    if (!(await ask("清除 ITAD Key？", "清除后，愿望单不再显示史低和完整价格曲线；程序自己记录的价格不受影响。", "清除"))) return;
    S.cfg = await api("config", { itad_key: "" }); render(); toast("已清除");
  },
  async "csqaq-save"() {
    const v = $("#csqaqToken").value.trim();
    if (!v) throw new Error("请先粘贴 ApiToken");
    S.cfg = await api("config", { csqaq_token: v }); render();
    toast(S.cfg.csqaq_warning || "CSQAQ 令牌已验证并保存", !!S.cfg.csqaq_warning);
  },
  async "csqaq-bind"() {
    const r = await api("csqaq/bind", {});
    toast(r.message || "已绑定本机 IP");
  },
  async "csqaq-clear"() {
    if (!(await ask("清除 CSQAQ 令牌？", "清除后，周波动回到 SkinPan 估计，持仓估值只用快照。", "清除"))) return;
    S.cfg = await api("config", { csqaq_token: "" }); render(); toast("已清除");
  },
  async "snapshot-retry"() {
    S.busy = { label: "读取库存" }; render();
    try {
      const data = await runJob(api(`batch/${S.batch.id}/snapshot`, {}));
      S.batch = data;
      if (data.snapshot && data.snapshot.ok) toast(`已记录下单前的库存（${data.snapshot.count} 件）`);
      else toast(data.snapshot ? data.snapshot.reason : "记录失败", true);
    } finally { S.busy = false; render(); }
  },
  async "buy-done"() { refreshBatch(await api(`batch/${S.batch.id}/buy/done`, {})); },
  async "receive-check"() {
    S.busy = { label: "读取库存" }; render();
    try { const bid = S.batch.id, r = await runJob(api(`batch/${bid}/receive/check`, {})); if (sameBatch(bid)) S.receipt = r; }
    finally { S.busy = false; render(); }
  },
  async "receive-done"() {
    const received = {}, more = [];
    $$("[data-recv]").forEach((i) => {
      received[i.dataset.recv] = Number(i.value);
      if (i.dataset.was !== "" && Number(i.value) > Number(i.dataset.was)) more.push(i.closest("tr").querySelector(".name").textContent.trim());
    });
    // 收过货的批次重新确认：有件数变多（晚到的到了），这些物品的保护期从现在算，解锁时间会往后推
    if (more.length && !(await ask("解锁时间会往后推", `这些饰品的收到件数比上次记的多：${more.join("、")}。新收到的物品要从现在起再保护 7 天，这一批的解锁时间会推到 7 天后。只是改错了的话，先把件数改回去。`, "确认收货", false))) return;
    const before = S.batch.unlock_at;
    const data = await api(`batch/${S.batch.id}/receive/done`, { received });
    refreshBatch(data);
    if (before && data.unlock_at && data.unlock_at !== before) toast(`解锁时间改为 ${data.unlock_at.slice(5, 16)}。之前加进日历的提醒，重新点“加到日历”会更新同一条`);
    else toast(data.status === "list" ? "已确认收货，保护期已经过了，可以上架" : "已确认收货，开始计算交易保护期");
  },
  async calendar() { await api(`batch/${S.batch.id}/calendar`, {}); toast("已用系统日历打开提醒文件，在日历里点“添加”即可"); },
  async "wait-check"() {
    S.busy = { label: "读取库存" }; render();
    try { const bid = S.batch.id, r = await runJob(api(`batch/${bid}/wait`, { check_inventory: true })); if (sameBatch(bid)) S.waitInfo = r; }
    finally { S.busy = false; render(); }
  },
  async "list-start"() {
    const w = S.waitInfo;
    if (!(w && w.all_marketable) && S.batch.seconds_left > 0) {
      if (!(await ask("提前进入上架？", "保护期还没结束，Steam 可能还不允许出售这些饰品。确定你已经在库存里看到它们可以出售了吗？", "提前上架", false))) return;
    }
    refreshBatch(await api(`batch/${S.batch.id}/list/start`, {}));
  },
  async suggest() {
    S.busy = { label: "获取 Steam 实时价", progress: 0, total: 0 }; render();
    try {
      const bid = S.batch.id;
      const r = await runJob(api(`batch/${bid}/list/suggest`, {}), (j) => {
        const bar = $(".progress i"); if (bar && j.total) bar.style.width = Math.round(j.progress / j.total * 100) + "%";
      });
      if (sameBatch(bid)) S.suggest = r;
    } finally { S.busy = false; render(); }
  },
  async "open-inventory"() {
    const sid = S.cfg && S.cfg.steamid64;
    const app = (S.batch && S.batch.appid) || 730;
    openUrl(sid ? `https://steamcommunity.com/profiles/${sid}/inventory/#${app}` : `https://steamcommunity.com/my/inventory/#${app}`);
  },
  async "list-save"() {
    const prices = {};
    for (const tr of $$("tr[data-line]")) {
      const v = Number($("[data-list-price]", tr).value);
      if (!(v > 0)) throw new Error("每一行都要填写挂单价");
      prices[tr.dataset.line] = v;
    }
    refreshBatch(await api(`batch/${S.batch.id}/list/save`, { prices }));
  },
  async confirm() { refreshBatch(await api(`batch/${S.batch.id}/confirm`, {})); },
  async "sell-guess"() {
    S.busy = { label: "读取库存" }; render();
    try { const bid = S.batch.id, r = await runJob(api(`batch/${bid}/sell/guess`, {})); if (sameBatch(bid)) S.sell = r; }
    finally { S.busy = false; render(); }
  },
  async "sell-use-gone"() {
    $$("tr[data-line]").forEach((tr) => {
      if (tr.dataset.gone !== "") { const i = $("[data-sold]", tr); i.value = tr.dataset.gone; i.dispatchEvent(new Event("input", { bubbles: true })); }
    });
    toast("已填入。请对照市场历史，把还挂着没卖的件数减掉。");
  },
  async "sell-save"() { await saveSales(false); },
  async "sell-finish"() {
    const partial = $$("tr[data-line]").some((tr) => Number($("[data-sold]", tr).value) < Number($("[data-sold]", tr).dataset.max));
    const msg = (partial ? "还有没卖出的饰品，它们会留在你的库存里，本批按已卖出的部分结算。\n\n" : "")
      + "请确认表格里的件数和成交价已经对照过 Steam“我的市场历史”。挂着没卖的饰品不能算作已卖。";
    if (!(await ask("确认本批成交记录？", msg, "确认完成", false))) return;
    await saveSales(true);
  },
  async scan() {
    const kind = scanKind();
    const limit = $("#scanLimit") ? Number($("#scanLimit").value) : undefined;
    if (S.cfg && limit) S.cfg.scan_limit = limit;  // 后台也会记住，下次打开仍是这个件数
    S.scan.running = true; S.scan.prog = { label: kind === "skin" ? "读取 SkinPan 候选" : kind === "case" ? "查武器箱平台价" : "查 Steam 实时价", progress: 0, total: 0 }; S.scan.selected = new Set(); render();
    try {
      S.scan.rows = await runJob(api("scan", { limit, kind }), (j) => {
        S.scan.prog = { ...jobPhase(j, "复核 Steam 实时价"), progress: j.progress, total: j.total };
        if (S.page === "market") paintProgress(S.scan.prog);
      });
      if (kind !== "tf2key") toast(`扫描完成，${S.scan.rows.length} 件符合条件`);
    } finally { S.scan.running = false; S.scan.prog = null; if (S.page === "market") render(); }
  },
  async "receive-all"() { document.querySelectorAll("[data-recv]").forEach((i) => (i.value = i.dataset.bought)); },
  async "inv-verify"() {
    S.busy = { label: "核对库存" }; render();
    try { await runJob(api(`batch/${S.batch.id}/inventory/verify`, {})); refreshBatch(await api(`batch/${S.batch.id}`)); }
    finally { S.busy = false; render(); }
  },
  async "inv-apply"() { refreshBatch(await api(`batch/${S.batch.id}/inventory/apply`, {})); toast("已按库存更新收到件数"); },
  async "tf2-save"() {
    const v = $("#tf2Buy").value;
    S.cfg = await api("config", { tf2_key_buy_cny: v === "" ? null : Number(v) });
    await ACTIONS.scan();
  },
  async "plan-from-scan"() {
    const rows = S.scan.selected.size ? S.scan.rows.filter((_, i) => S.scan.selected.has(i)) : S.scan.rows;
    S.scan.useForPlan = rows;
    S.plan = null; go("batch?new");
    setTimeout(() => toast("填好目标余额，点“生成购物清单”，会直接使用这些扫描结果"), 300);
  },
  async "order-expand"() { S.orderOpen = true; render(); },
  async "order-collapse"() {
    S.orderOpen = false; render();
    const box = document.getElementById("orderBox");
    if (box) { box.scrollTop = 0; box.closest(".card")?.scrollIntoView({ block: "nearest" }); }
  },
  async "pc-reset"() { if (S.pc) S.pc.zoom = null; rerenderPriceChart(); },
  async "bt-hist-fetch"(t) {
    S.btHist = await api("backtest/hist/fetch", { mode: t.dataset.mode || "full" }); refreshHistCard();
    toast(t.dataset.mode === "update" ? "开始更新数据（按离上次拉取过了多久补齐）" : "开始拉取历史价，App 开着就会在后台继续");
  },
  async "bt-hist-stop"() { S.btHist = await api("backtest/hist/stop", {}); refreshHistCard(); },
  async "bt-hist-run"() {
    S.busy = { label: "历史回测中" }; render();
    try { S.btHistResult = await runJob(api("backtest/hist/run", {})); S.btHist = await api("backtest/hist").catch(() => S.btHist); }
    finally { S.busy = false; render(); }
  },
  async "guard-set"(t) {
    const k = t.dataset.key, v = Number(t.dataset.value);
    if (t.dataset.adopt && !(await ask("采用历史回测建议的护栏阈值？", "生成清单时按新阈值拦饰品。随时可以在这里改回，或在上面的输入框里手动改。", "采用"))) return;
    S.cfg = await api("config", { [k]: v }); render(); toast("护栏阈值已更新");
  },
  async "rank-set"(t) {
    const risk = t.dataset.mode === "risk";
    if (risk && !(await ask("改用风险调整排序？", "生成清单时按“比例 ÷ (1 − 周波动)”挑饰品：比例稍差但波动小的饰品会排到前面。随时可以改回。", "改用"))) return;
    S.cfg = await api("config", { rank_mode: risk ? "risk" : "ratio" }); render(); toast(risk ? "已改用风险调整排序" : "已改回只看比例");
  },
  async "backtest-run"() {
    S.busy = { label: "回测中" }; render();
    try { S.btResult = await runJob(api("backtest/run", {})); S.btStatus = await api("backtest").catch(() => S.btStatus); }
    finally { S.busy = false; render(); }
  },
  async "logs-export"() {
    const r = await api("logs/export", { reveal: true });
    toast("已导出 " + r.name + "，已在访达中显示");
  },
  async "logs-reveal"() { await api("logs/reveal", {}); },
  async "logs-tail"() { S.logTail = (await api("logs?n=80")).tail; render(); },
  async "backup-create"() {
    const r = await api("backup/create", {});
    S.backups = { backups: r.backups, keep_auto: S.backups ? S.backups.keep_auto : 14 };
    toast("已备份：" + r.created.name); render();
  },
  async "backup-reveal"() { await api("backup/reveal", {}); },
  async export() { await api("export", { reveal: true }); toast("已导出“账本.xlsx”（带公式）和 CSV，并在访达中打开"); },
  async "verify-profile"() {
    const msg = $("#profileMsg"); msg.textContent = "验证中…"; msg.className = "small muted";
    try {
      const r = await api("profile", { profile: $("#profile").value });
      S.cfg = await api("config");
      render();
      const m = $("#profileMsg");
      if (r.cleared) { m.textContent = "已清除。"; return; }
      m.className = "small " + (r.inventory_error ? "" : "ratio-good");
      m.textContent = r.inventory_error ? `已识别 ID，但库存读取失败：${r.inventory_error}`
        : r.inventory_count ? `库存可以读取，目前 CS2 库存 ${r.inventory_count} 件。`
        : "库存是公开的，目前还没有 CS2 物品。第一次买入饰品后，程序就能自动核对收货。";
    } catch (e) { const m = $("#profileMsg"); m.textContent = e.message; m.className = "small ratio-bad"; }
  },
  async "save-config"() {
    const patch = {};
    $$("[data-cfg]").forEach((i) => (patch[i.dataset.cfg] = i.value));
    $$("[data-cfg-bool]").forEach((i) => (patch[i.dataset.cfgBool] = i.checked));
    S.cfg = await api("config", patch); render(); toast("设置已保存");
  },
};

// 改挂单价：不查 Steam，也不重画成交表（免得清掉还没保存的成交记录）
async function relistLine(tr, price) {
  const data = await api(`batch/${S.batch.id}/list/update`, { line_id: Number(tr.dataset.line), price });
  S.batch = data;
  tr.dataset.list = String(price);
  if (S.watch) S.watch.rows.forEach((r) => { if (r.line_id === Number(tr.dataset.line)) { r.list_price = price; r.undercut = false; } });
  sellRowHints(tr);
  toast("挂单价已更新，下次挂单监控按新价比较");
}

async function saveSales(finish) {
  const entries = {};
  for (const tr of $$("tr[data-line]")) {
    entries[tr.dataset.line] = { sold: Number($("[data-sold]", tr).value || 0), price: Number($("[data-sold-price]", tr).value || 0),
      net: Number($("[data-net-input]", tr).value || 0) };
  }
  const data = await api(`batch/${S.batch.id}/sell/save`, { entries, finish });
  toast(finish ? "本批已完成，账本已导出" : "已保存");
  if (finish) refreshBatch(data); else { S.batch = data; render(); }
}

// 用户正在某个输入框里打字时，后台刷新不要重绘页面（会清掉还没保存的内容）
function isEditing() {
  const a = document.activeElement;
  return !!a && ["INPUT", "TEXTAREA", "SELECT"].includes(a.tagName) && a.type !== "checkbox";
}
function safeRender() {
  if (isEditing()) { toast("有新数据，输入完成后刷新页面即可看到"); return; }
  render();
}

// ---------------- 心跳与倒计时 ----------------
async function ping() {
  try {
    const r = await api("ping");
    for (const n of r.notices || []) {
      toast(n.message);
      if (n.kind === "wish" && S.page === "wishlist") api("wishlist").then((w) => { S.wish = w; safeRender(); }).catch(() => {});
      if (n.kind === "unlock") {
        if (S.page === "batch" && n.batch && S.batch && n.batch !== S.batch.id) {
          api("batches").then((x) => { S.batches = x; const t = $(".batch-tabs"); if (t) t.outerHTML = batchTabs(); }).catch(() => {});
        } else if (S.page === "batch") loadBatch().then(() => { if (isEditing()) toast("批次状态有更新，保存当前输入后刷新页面即可看到"); else refreshBatch(S.batch); });
        else loadDash().then(safeRender);
      }
    }
  } catch (e) { /* setConn 已标记 */ }
}
setInterval(ping, 5000);
setInterval(async () => {  // 历史价拉取进行中：账本页每 5 秒刷新进度（只重画这张卡片）
  if (S.page !== "ledger" || !S.btHist || !S.btHist.active || document.hidden) return;
  try { S.btHist = await api("backtest/hist"); refreshHistCard(); } catch (e) { /* 下次再试 */ }
}, 5000);
setInterval(() => {
  const cd = $("#cd");
  if (cd && S.batch && S.batch.seconds_left > 0) { S.batch.seconds_left -= 30; cd.textContent = countdown(Math.max(0, S.batch.seconds_left)); }
}, 30000);

window.addEventListener("hashchange", route);
if (!TOKEN) {
  document.getElementById("main").innerHTML = `<div class="page"><div class="card"><h2>请从挂刀助手 App 打开</h2><p class="muted">这个页面需要启动令牌。双击“挂刀助手.app”即可。</p></div></div>`;
} else {
  ping();
  route();
}


// 活动看板的日期浮层：事件委托在 document 上，页面重绘后不用重新绑定
(function bindEventTips() {
  const show = (el, ev) => {
    const wrap = el.closest(".ev-wrap"), tip = wrap && wrap.querySelector(".ev-tip");
    if (!tip) return;
    tip.textContent = el.getAttribute("data-tip");
    tip.hidden = false;
    const box = wrap.getBoundingClientRect();
    let x = ev.clientX - box.left + 12, y = ev.clientY - box.top + 14;
    x = Math.min(x, box.width - tip.offsetWidth - 4);
    if (y + tip.offsetHeight > box.height + 40) y = ev.clientY - box.top - tip.offsetHeight - 10;
    tip.style.left = Math.max(0, x) + "px";
    tip.style.top = y + "px";
  };
  const hideAll = () => document.querySelectorAll(".ev-tip").forEach((t) => { t.hidden = true; });
  document.addEventListener("pointermove", (ev) => {
    const el = ev.target.closest && ev.target.closest(".ev-wrap [data-tip]");
    if (el) show(el, ev); else hideAll();
  });
  document.addEventListener("click", (ev) => {
    const el = ev.target.closest && ev.target.closest(".ev-wrap [data-tip]");
    if (el) show(el, ev);
  });
})();

// “没选的”折叠框：重绘时保持展开/收起
document.addEventListener("toggle", (e) => { if (e.target.matches && e.target.matches("details.skipped")) S.skippedOpen = e.target.open; }, true);
