// Supabase project public configuration. Publishable keys are designed for browser use;
// access is restricted by database grants and Row Level Security policies.
const SUPABASE_URL = "https://xakztrgycmlisstxvgmf.supabase.co";
const SUPABASE_PUBLISHABLE_KEY = "sb_publishable_II3IhxJHAt8fBliljLT3dQ_KjUO_IW1";

const $ = id => document.getElementById(id);
let investors = [];
let opinions = [];
let viewDate = new Date(new Date().getFullYear(), new Date().getMonth(), 1);
let selectedDate = dateKey(new Date());

function pad(n) { return String(n).padStart(2, "0"); }
function dateKey(d) { return d.getFullYear() + "-" + pad(d.getMonth() + 1) + "-" + pad(d.getDate()); }
function fmtDate(s) {
  const [y, m, d] = s.split("-").map(Number);
  return y + " 年 " + m + " 月 " + d + " 日";
}
function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  })[c]);
}
function directionText(d) { return d === "bull" ? "看多" : d === "bear" ? "看空" : "中性"; }
function directionClass(d) { return d === "bear" ? "bear" : d === "neutral" ? "neutral" : ""; }
function visible() {
  return opinions.filter(o =>
    ($("investorFilter").value === "all" || o.investorId === $("investorFilter").value) &&
    ($("marketFilter").value === "all" || o.market === $("marketFilter").value)
  );
}

async function supabaseGet(path) {
  const response = await fetch(SUPABASE_URL + "/rest/v1/" + path, {
    headers: {
      apikey: SUPABASE_PUBLISHABLE_KEY,
      Authorization: "Bearer " + SUPABASE_PUBLISHABLE_KEY
    }
  });
  if (!response.ok) {
    const detail = await response.text();
    throw new Error("資料庫回應 " + response.status + "：" + detail.slice(0, 240));
  }
  return response.json();
}

function setConnection(title, message, failed = false) {
  $("connectionTitle").textContent = title;
  $("connectionMessage").textContent = message;
  $("connectionTitle").style.color = failed ? "#ff9a9e" : "#f2d58e";
}

function renderStats() {
  const a = visible();
  $("statTotal").textContent = a.length;
  $("statBull").textContent = a.filter(o => o.direction === "bull").length;
  $("statBear").textContent = a.filter(o => o.direction === "bear").length;
  $("statPending").textContent = a.filter(o => o.status !== "已評估").length;
}
function renderCalendar() {
  const y = viewDate.getFullYear(), m = viewDate.getMonth();
  const first = new Date(y, m, 1);
  const start = new Date(y, m, 1 - first.getDay());
  const today = dateKey(new Date());
  $("monthTitle").textContent = y + " / " + pad(m + 1);
  const html = [];
  for (let i = 0; i < 42; i++) {
    const d = new Date(start);
    d.setDate(start.getDate() + i);
    const key = dateKey(d);
    const items = visible().filter(o => o.date === key);
    html.push('<button class="day ' + (d.getMonth() !== m ? "muted " : "") +
      (key === selectedDate ? "selected " : "") + (key === today ? "today" : "") +
      '" data-date="' + key + '"><span class="day-number">' + d.getDate() +
      '</span><span class="day-events">' +
      items.slice(0, 2).map(o => '<span class="event-pill ' + directionClass(o.direction) + '">' +
        directionText(o.direction) + " · " + escapeHtml(o.investor.split("｜")[0]) +
        '</span>').join("") +
      (items.length > 2 ? '<span class="more-events">+' + (items.length - 2) + " 筆</span>" : "") +
      '</span></button>');
  }
  $("calendar").innerHTML = html.join("");
  document.querySelectorAll(".day").forEach(b => b.addEventListener("click", () => {
    selectedDate = b.dataset.date;
    viewDate = new Date(Number(selectedDate.slice(0, 4)), Number(selectedDate.slice(5, 7)) - 1, 1);
    render();
  }));
}
function card(o) {
  return '<div class="opinion-card" data-id="' + o.id + '">' +
    '<span class="direction ' + directionClass(o.direction) + '">' + directionText(o.direction) +
    '</span><div class="opinion-main"><strong>' + escapeHtml(o.investor) + " · " +
    escapeHtml(o.title) + '</strong><p>' + escapeHtml(o.market) + "｜" +
    escapeHtml(o.summary) + '</p></div><div class="opinion-meta">' +
    escapeHtml(o.horizon || "未設定期限") + '</div></div>';
}
function openDetail(o) {
  $("dialogTitle").textContent = o.title;
  const timestamp = o.timeSeconds == null ? "未提供" :
    Math.floor(o.timeSeconds / 60) + ":" + pad(o.timeSeconds % 60);
  $("dialogBody").innerHTML =
    '<div class="detail-grid">' +
    '<div class="detail-item"><small>投資者</small><b>' + escapeHtml(o.investor) + '</b></div>' +
    '<div class="detail-item"><small>發表日期</small><b>' + fmtDate(o.date) + '</b></div>' +
    '<div class="detail-item"><small>市場／標的</small><b>' + escapeHtml(o.market) + '</b></div>' +
    '<div class="detail-item"><small>發表時方向</small><b>' + directionText(o.direction) + '</b></div>' +
    '<div class="detail-item"><small>預測期限</small><b>' + escapeHtml(o.horizon || "未明確") + '</b></div>' +
    '<div class="detail-item"><small>信心表達</small><b>' + escapeHtml(o.confidence || "未明確表達") + '</b></div>' +
    '<div class="detail-item"><small>追蹤狀態</small><b>' + escapeHtml(o.status) + '</b></div>' +
    '<div class="detail-item"><small>影片時間戳</small><b>' + timestamp + '</b></div></div>' +
    '<blockquote class="quote">「' + escapeHtml(o.quote || "尚無逐字稿引用") + '」</blockquote>' +
    '<p class="eyebrow">SOURCE VIDEO</p><a class="source-link" href="' +
    escapeHtml(o.url) + '" target="_blank" rel="noopener">開啟原始 YouTube 影片 ↗</a>' +
    '<p class="detail-foot">資料來自已確認的資料庫紀錄。方向代表發表當時的觀點，不是交易訊號。</p>';
  $("detailDialog").showModal();
}
function renderDay() {
  const list = visible().filter(o => o.date === selectedDate);
  $("selectedDateTitle").textContent = fmtDate(selectedDate);
  $("selectedCount").textContent = list.length + " 筆觀點";
  $("dayOpinions").innerHTML = list.length ? list.map(card).join("") :
    '<div class="empty">這一天沒有已確認且符合篩選條件的觀點紀錄。</div>';
  document.querySelectorAll(".opinion-card").forEach(el => el.addEventListener("click", () =>
    openDetail(opinions.find(o => o.id === el.dataset.id))));
}
function renderRecent() {
  const a = visible().slice().sort((x, y) => y.date.localeCompare(x.date)).slice(0, 5);
  $("recentList").innerHTML = a.length ? a.map(o =>
    '<div class="recent-row" data-id="' + o.id + '"><div><strong>' +
    directionText(o.direction) + "｜" + escapeHtml(o.title) + '</strong><small>' +
    escapeHtml(o.investor) + " · " + escapeHtml(o.market) +
    '</small></div><time>' + o.date.slice(5) + '</time></div>').join("") :
    '<div class="empty">目前尚無已確認的觀點紀錄。</div>';
  document.querySelectorAll(".recent-row").forEach(el => el.addEventListener("click", () =>
    openDetail(opinions.find(o => o.id === el.dataset.id))));
}
function render() { renderStats(); renderCalendar(); renderDay(); renderRecent(); }

function populateFilters() {
  $("investorFilter").innerHTML = '<option value="all">全部投資者</option>';
  investors.forEach(v => {
    const op = document.createElement("option");
    op.value = v.id;
    op.textContent = v.display_name;
    $("investorFilter").append(op);
  });
  $("marketFilter").innerHTML = '<option value="all">全部市場</option>';
  [...new Set(opinions.map(o => o.market))].sort().forEach(v => {
    const op = document.createElement("option");
    op.value = v;
    op.textContent = v;
    $("marketFilter").append(op);
  });
}

async function loadRealData() {
  setConnection("正在連接資料庫", "讀取投資者及已確認的觀點紀錄。");
  try {
    const [investorRows, viewRows] = await Promise.all([
      supabaseGet("investors?select=id,display_name,slug,channel_url&is_active=eq.true&order=display_name"),
      supabaseGet("investment_views?select=id,market_name,market_code,direction,view_summary,evidence_quote,evidence_start_seconds,forecast_horizon_text,confidence,extraction_status,created_at,videos!inner(title,published_at,video_url,investors!inner(id,display_name))&extraction_status=eq.approved&order=created_at.desc")
    ]);
    investors = investorRows;
    opinions = viewRows.map(row => {
      const video = row.videos || {};
      const investor = video.investors || {};
      const direction = row.direction === "bullish" ? "bull" : row.direction === "bearish" ? "bear" : "neutral";
      return {
        id: row.id,
        investorId: investor.id,
        investor: investor.display_name || "未知投資者",
        date: (video.published_at || row.created_at).slice(0, 10),
        market: row.market_name || row.market_code || "未分類市場",
        direction,
        title: row.view_summary || "未命名觀點",
        summary: row.view_summary || "",
        horizon: row.forecast_horizon_text || "未明確設定",
        confidence: row.confidence == null ? "未明確表達" : row.confidence + "%",
        quote: row.evidence_quote,
        timeSeconds: row.evidence_start_seconds,
        status: row.extraction_status === "approved" ? "已確認，待評估" : "待確認",
        url: video.video_url || "https://www.youtube.com/"
      };
    });
    populateFilters();
    if (opinions.length) {
      selectedDate = opinions[0].date;
      viewDate = new Date(Number(selectedDate.slice(0, 4)), Number(selectedDate.slice(5, 7)) - 1, 1);
    }
    render();
    if (opinions.length) {
      setConnection("資料庫已連線", "已載入 " + investors.length + " 位投資者、" + opinions.length + " 筆已確認觀點。");
    } else {
      setConnection("資料庫已連線", "已載入 " + investors.length + " 位投資者；目前還沒有已確認的觀點資料。");
    }
  } catch (error) {
    console.error(error);
    setConnection("資料庫連線失敗", "目前無法讀取資料。請確認 Supabase Data API 是否已啟用 public schema；錯誤：" + error.message, true);
    investors = [];
    opinions = [];
    populateFilters();
    render();
  }
}

$("prevMonth").onclick = () => { viewDate.setMonth(viewDate.getMonth() - 1); renderCalendar(); };
$("nextMonth").onclick = () => { viewDate.setMonth(viewDate.getMonth() + 1); renderCalendar(); };
$("currentMonth").onclick = () => { viewDate = new Date(new Date().getFullYear(), new Date().getMonth(), 1); selectedDate = dateKey(new Date()); render(); };
$("investorFilter").onchange = render;
$("marketFilter").onchange = render;
$("closeDialog").onclick = () => $("detailDialog").close();
$("todayLabel").textContent = new Intl.DateTimeFormat("zh-TW", {year:"numeric",month:"2-digit",day:"2-digit"}).format(new Date());
render();
loadRealData();
