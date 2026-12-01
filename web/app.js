"use strict";

const $ = id => document.getElementById(id);
const NUMBER = new Intl.NumberFormat("zh-CN");
const DATE = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit",
  hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
});
const TIME = new Intl.DateTimeFormat("zh-CN", {
  timeZone: "Asia/Shanghai", hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
});
const SOURCE = "https://kean-ss.colleague.elluciancloud.com/Student/Courses/Search";
const PAGE_SIZE = 30;
const STATUS = { Open: "开放", Closed: "关闭", Waitlisted: "候补", Cancelled: "已取消", Canceled: "已取消" };
const COUNTS = { reported: "已报告", unlimited: "不限", unavailable: "未报告" };
const TAGS = {
  occupied_up: ["净占用增加", "gain"], occupied_down: ["净占用减少", "loss"],
  capacity_up: ["扩容", "capacity"], capacity_down: ["缩容", "capacity"],
  no_seats: ["无余位", "loss"], seats_returned: ["重新有余位", "gain"],
  status: ["目录状态"], waitlist: ["候补字段"], listed: ["目录新见"], missing: ["本轮未返回"],
  updated: ["字段变化"],
};
const EVENT_FILTERS = {
  occupied: ["occupied_up", "occupied_down"], capacity: ["capacity_up", "capacity_down"],
  seats: ["no_seats", "seats_returned"], status: ["status"], waitlist: ["waitlist"],
  listing: ["listed", "missing"],
};
const FIELDS = {
  enrolled: "占用", available: "余位", capacity: "容量", waitlisted: "候补", status: "目录状态",
  seat_counts: "席位字段", course: "课程", name: "教学班", title: "课程名", location: "地点代码",
  location_name: "地点", term: "学期代码", term_name: "学期名",
};

const state = {
  scans: [], scopes: new Map(), scope: null, frame: null, selected: null,
  follow: true, playing: false, timer: null, frameRequest: 0, refreshing: false,
  tablePage: 0, eventLimit: 12, moreLocations: false, historyRequest: 0,
};

function element(tag, content = "", className = "") {
  const result = document.createElement(tag);
  result.textContent = content;
  result.className = className;
  return result;
}

function text(id, value) {
  if ($(id).textContent !== String(value)) $(id).textContent = value;
}

function date(value, short = false) {
  return value ? (short ? TIME : DATE).format(new Date(value)) : "—";
}

function number(value) {
  return value == null ? "—" : NUMBER.format(value);
}

function signed(value) {
  if (!value) return "0";
  return `${value > 0 ? "+" : "−"}${number(Math.abs(value))}`;
}

function status(value) {
  return STATUS[value] || value || "—";
}

function scopeKey(scope) {
  return [scope.terms, scope.subjects, scope.locations].map(values => values.join(",")).join("|");
}

function scopeLabel(scope) {
  return [scope.terms.join(" / "), scope.subjects.join("、"), scope.locations.join("、")].filter(Boolean).join(" · ");
}

function linkSource(scope) {
  const query = new URLSearchParams({ searchResultsView: "SectionListing" });
  for (const [key, values] of Object.entries(scope)) {
    if (values.length) query.set(key, values.join(","));
  }
  $("source").href = `${SOURCE}?${query}`;
}

function frames() {
  return state.scopes.get(state.scope)?.filter(scan => scan.status === "ok") || [];
}

function setOptions(select, options) {
  const old = select.value;
  const oldKeys = [...select.options].map(option => [option.value, option.text]);
  if (JSON.stringify(oldKeys) === JSON.stringify(options)) return;
  select.replaceChildren(...options.map(([value, name]) => new Option(name, value)));
  if (options.some(([value]) => value === old)) select.value = old;
}

async function fetchJSON(path) {
  const response = await fetch(path, { cache: "no-store" });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return response.json();
}

function showNotice(message) {
  text("notice", message);
  $("notice").hidden = !message;
}

function collectorStatus() {
  const recent = state.scopes.get(state.scope)?.at(-1);
  const running = state.scans.find(scan => scan.status === "running");
  $("connection").dataset.kind = running ? "active" : recent?.status === "error" ? "error" : "idle";
  if (running) {
    const progress = running.pages_total == null ? "" : ` · ${running.pages_done}/${running.pages_total} 页`;
    text("connection", `采集中${progress}`);
  } else {
    text("connection", recent?.status === "error" ? "最近采集失败" : recent ? "本地快照" : "等待采集");
  }
  if (recent?.status === "error") {
    const retry = recent.retry_at && Date.parse(recent.retry_at) > Date.now() ? `。冷却至 ${date(recent.retry_at)}` : "";
    showNotice(`本范围最近一次采集失败，页面保留上一次完整快照。${recent.error}${retry}`);
  } else if (running && scopeKey(running.scope) !== state.scope) {
    showNotice(`正在采集 ${scopeLabel(running.scope)}。可在采集范围中查看进度。`);
  } else {
    showNotice("");
  }
}

async function refreshScans() {
  if (state.refreshing) return;
  state.refreshing = true;
  try {
    const { scans } = await fetchJSON("/api/scans");
    state.scans = scans;
    state.scopes = new Map();
    for (const scan of scans) {
      const key = scopeKey(scan.scope);
      if (!state.scopes.has(key)) state.scopes.set(key, []);
      state.scopes.get(key).push(scan);
    }
    const options = [...state.scopes].map(([key, all]) => [key, scopeLabel(all[0].scope)]);
    setOptions($("scope"), options.length ? options : [["", "暂无观测"]]);
    $("scope").disabled = !options.length;
    if (options.length && !state.scopes.has(state.scope)) {
      const widest = scans.filter(scan => scan.status === "ok")
        .sort((a, b) => b.rows_seen - a.rows_seen || b.id - a.id)[0];
      state.scope = widest ? scopeKey(widest.scope) : options[0][0];
    }
    $("scope").value = state.scope || "";
    collectorStatus();
    if ($("scans").open) renderScans();
    renderPlayback();
    const latest = frames().at(-1);
    if ((state.follow || !state.selected) && latest && latest.id !== state.selected) {
      await loadFrame(latest.id);
    }
  } catch (error) {
    $("connection").dataset.kind = "error";
    text("connection", "本地连接断开");
    showNotice(`无法读取本地数据库。${error.message}`);
  } finally {
    state.refreshing = false;
  }
}

async function loadFrame(id) {
  const request = ++state.frameRequest;
  state.selected = id;
  renderPlayback();
  try {
    const frame = await fetchJSON(`/api/frame?scan=${id}`);
    if (request !== state.frameRequest) return;
    state.frame = frame;
    linkSource(frame.scan.scope);
    const sections = [...frame.sections, ...frame.events.map(event => event.section)];
    const terms = new Map(sections.map(row => [row.term, row.term_name]));
    const locations = new Map(sections.filter(row => row.location).map(row => [row.location, row.location_name]));
    setOptions($("term"), [["", "全部学期"], ...[...terms].sort()]);
    setOptions($("location"), [["", "全部地点"], ...[...locations].sort((a, b) => a[1].localeCompare(b[1]))]);
    text("summary", `${date(frame.scan.started_at)} 至 ${date(frame.scan.finished_at)} · 北京时间 UTC+8`);
    render();
  } catch (error) {
    if (request !== state.frameRequest) return;
    state.selected = state.frame?.scan.id || null;
    showNotice(`无法读取快照。${error.message}`);
  } finally {
    renderPlayback();
  }
}

function renderPlayback() {
  const snapshots = frames();
  const position = snapshots.findIndex(scan => scan.id === state.selected);
  const scan = snapshots[position];
  const slider = $("timeline");
  slider.max = Math.max(0, snapshots.length - 1);
  if (document.activeElement !== slider) slider.value = Math.max(0, position);
  slider.disabled = snapshots.length < 2;
  slider.setAttribute("aria-valuetext", scan ? date(scan.finished_at) : "等待首轮采集");
  text("frame-time", scan ? `${date(scan.finished_at)}  ·  ${position + 1}/${snapshots.length}` : "等待首轮采集");
  $("back").disabled = position <= 0;
  $("forward").disabled = position < 0 || position >= snapshots.length - 1;
  $("play").disabled = snapshots.length < 2;
  $("live").disabled = !snapshots.length || state.follow;
  text("live", state.follow && snapshots.length ? "跟随最新中" : "跟随最新");
  text("play", state.playing ? "暂停" : "播放");
}

function stopPlayback() {
  clearTimeout(state.timer);
  state.playing = false;
  renderPlayback();
}

function jump(position) {
  const target = frames()[position];
  if (!target) return;
  stopPlayback();
  state.follow = false;
  loadFrame(target.id);
}

async function playStep(position) {
  const target = frames()[position];
  if (!target) { stopPlayback(); return; }
  await loadFrame(target.id);
  if (state.playing) state.timer = setTimeout(() => playStep(position + 1), 1250);
}

function matches(row) {
  if ($("term").value && row.term !== $("term").value) return false;
  if ($("location").value && row.location !== $("location").value) return false;
  const query = $("search").value.trim().toUpperCase().split(/[\s*\-]+/).filter(Boolean);
  const values = `${row.name} ${row.title} ${row.section_id} ${row.course}`.toUpperCase();
  return query.every(word => values.includes(word));
}

function seatState(row) {
  if (row.available == null) return "unknown";
  return row.available > 0 ? "open" : "full";
}

function seatSummary(rows) {
  const summary = { open: 0, full: 0, unknown: 0 };
  for (const row of rows) summary[seatState(row)]++;
  return summary;
}

function enrolledDelta(event) {
  const [before, after] = event.changes.enrolled || [];
  return Number.isInteger(before) && Number.isInteger(after) ? after - before : 0;
}

function renderMetrics(rows, events) {
  const total = seatSummary(rows);
  const unlimited = rows.filter(row => row.seat_counts === "unlimited").length;
  const locations = new Set(rows.map(row => row.location).filter(Boolean));
  text("total-stat", state.frame ? number(rows.length) : "—");
  text("locations-stat", `覆盖 ${number(locations.size)} 个地点`);
  text("open-stat", state.frame ? number(total.open) : "—");
  text("full-stat", state.frame ? number(total.full) : "—");
  text("unlimited-stat", `另有 ${number(unlimited)} 班不限座位`);
  text("unknown-stat", `另有 ${number(total.unknown - unlimited)} 班未报告余位`);
  const changes = events.map(enrolledDelta);
  const up = changes.filter(value => value > 0).reduce((sum, value) => sum + value, 0);
  const down = changes.filter(value => value < 0).reduce((sum, value) => sum + value, 0);
  text("delta-stat", state.frame?.previous ? signed(up + down) : "—");
  text("delta-caption", state.frame?.previous ? `增加 ${number(up)} · 减少 ${number(-down)}` : "等待可比较的快照");
}

function renderLocations(rows) {
  const groups = new Map();
  for (const row of rows) {
    if (!groups.has(row.location)) groups.set(row.location, []);
    groups.get(row.location).push(row);
  }
  const sorted = [...groups.values()].sort((a, b) => b.length - a.length);
  const visible = state.moreLocations ? sorted : sorted.slice(0, 7);
  $("location-list").replaceChildren(...visible.map(group => {
    const row = group[0];
    const label = row.location_name || "未列地点";
    const heading = element("div", "", "location-name");
    const filter = element("button", label, "filter-link");
    filter.type = "button";
    filter.disabled = !row.location;
    filter.setAttribute("aria-label", `筛选 ${label}`);
    filter.onclick = () => { $("location").value = row.location; filtersChanged(); $("location").focus(); };
    heading.append(filter, element("span", number(group.length), "mono muted"));
    const counts = seatSummary(group);
    const bar = element("div", "", "bar");
    bar.setAttribute("role", "img");
    bar.setAttribute("aria-label", `有余位 ${counts.open} 班，无余位 ${counts.full} 班，未报告或不限 ${counts.unknown} 班`);
    bar.title = bar.getAttribute("aria-label");
    for (const [category, count] of Object.entries(counts)) {
      const segment = element("span", "", `fill-${category}`);
      segment.style.flexGrow = count;
      bar.append(segment);
    }
    const item = element("li");
    item.append(heading, bar);
    return item;
  }));
  $("location-empty").hidden = sorted.length > 0;
  $("location-more").hidden = sorted.length <= 7;
  text("location-more", state.moreLocations ? "收起地点" : `查看全部 ${sorted.length} 个地点`);
}

function renderRanks(events) {
  const totals = new Map();
  for (const event of events) {
    const delta = enrolledDelta(event);
    if (!delta) continue;
    const { course, term, term_name } = event.section;
    const key = `${term}|${course}`;
    if (!totals.has(key)) totals.set(key, { course, term, term_name, up: 0, down: 0 });
    const total = totals.get(key);
    if (delta > 0) total.up += delta;
    else total.down += delta;
  }
  const ranked = [...totals.values()].sort((a, b) => (b.up - b.down) - (a.up - a.down)).slice(0, 8);
  $("rank-list").replaceChildren(...ranked.map(row => {
    const item = element("li");
    const filter = element("button", row.course, "filter-link");
    filter.type = "button";
    filter.append(element("span", row.term_name, "cell-detail"));
    filter.onclick = () => { $("search").value = row.course; $("term").value = row.term; filtersChanged(); $("search").focus(); };
    const values = element("span", "", "rank-value mono");
    values.append(element("span", signed(row.up), "gain"), element("span", signed(row.down), "loss"));
    values.setAttribute("aria-label", `净占用增加 ${row.up}，减少 ${-row.down}`);
    item.append(filter, values);
    return item;
  }));
  $("rank-empty").hidden = ranked.length > 0;
  text("rank-empty", state.frame?.previous ? "这一轮未观察到可比的占用变化。" : "等待可比较的快照。");
}

function sectionButton(row) {
  const button = element("button", row.name, "section-link");
  button.type = "button";
  button.setAttribute("aria-label", `查看 ${row.name} 教学班历史`);
  button.onclick = () => openHistory(row);
  return button;
}

function eventValue(field, value) {
  if (field === "status") return status(value);
  if (field === "seat_counts") return COUNTS[value] || "—";
  return value ?? "—";
}

function renderEvents(events) {
  const selected = EVENT_FILTERS[$("event-filter").value];
  const visible = selected ? events.filter(event => event.tags.some(tag => selected.includes(tag))) : events;
  text("event-count", number(visible.length));
  text("comparison", state.frame?.previous ? `每班的观测区间见下方 · 第 ${state.frame.previous.id} 轮 → 第 ${state.frame.scan.id} 轮` : "首轮建立基线");
  $("event-list").replaceChildren(...visible.slice(0, state.eventLimit).map(event => {
    const item = element("li");
    const section = event.section;
    const missing = event.tags.includes("missing");
    const clock = element("time", date(event.observed_at, true), "event-time mono");
    clock.dateTime = event.observed_at;
    clock.title = date(event.observed_at);
    clock.append(element("span", missing ? "扫描结束" : "本次观测"));
    const content = element("div");
    const heading = element("div", "", "event-head");
    heading.append(sectionButton(section));
    for (const tag of event.tags) {
      const [name, kind] = TAGS[tag];
      const badge = element("span", name, "tag");
      if (kind) badge.dataset.kind = kind;
      heading.append(badge);
    }
    const differences = Object.entries(event.changes).map(([field, [before, after]]) =>
      `${FIELDS[field]} ${eventValue(field, before)} → ${eventValue(field, after)}`,
    );
    const net = enrolledDelta(event);
    if (net && differences.length) differences[0] += ` (${signed(net)})`;
    content.append(heading, element("p", `${section.term_name} · ${section.location_name || "未列地点"}`, "event-detail"));
    if (differences.length) content.append(element("p", differences.join("　"), "event-detail"));
    const window = event.before_at
      ? `观测区间 ${date(event.before_at)} → ${date(event.observed_at)}`
      : "上一轮目录未返回该教学班";
    content.append(element("p", window, "event-detail window"));
    item.append(clock, content);
    return item;
  }));
  $("event-empty").hidden = visible.length > 0;
  text("event-empty", !state.frame ? "等待首轮采集。" : state.frame.previous
    ? "在当前筛选条件下，本轮没有观察到变化。" : "首轮观测已保存。下一轮同范围的采集会生成变化记录。");
  $("event-more").hidden = visible.length <= state.eventLimit;
}

function renderSections(rows) {
  const filter = $("seat-filter").value;
  const visible = rows.filter(row => !filter || seatState(row) === filter);
  visible.sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }) || a.term.localeCompare(b.term));
  const pages = Math.ceil(visible.length / PAGE_SIZE);
  state.tablePage = Math.min(state.tablePage, Math.max(0, pages - 1));
  const start = state.tablePage * PAGE_SIZE;
  text("section-count", number(visible.length));
  $("section-list").replaceChildren(...visible.slice(start, start + PAGE_SIZE).map(row => {
    const tr = element("tr");
    const name = element("td", "", "section-name");
    name.append(sectionButton(row), element("span", row.title, "cell-detail"));
    const place = element("td", row.term_name, "section-location");
    place.append(element("span", row.location_name || "未列地点", "cell-detail"));
    tr.append(name, place,
      element("td", row.seat_counts === "unlimited" ? "不限" : `${number(row.enrolled)} / ${number(row.capacity)}`, "number mono"),
      element("td", number(row.available), `number mono ${seatState(row) === "open" ? "gain" : ""}`),
      element("td", number(row.waitlisted), "number mono"),
      element("td", status(row.status)),
      element("td", date(row.observed_at, true), "mono"),
    );
    tr.lastChild.title = date(row.observed_at);
    return tr;
  }));
  $("section-empty").hidden = visible.length > 0;
  text("section-empty", state.frame ? "当前筛选条件下没有教学班。" : "暂无教学班。");
  $("pagination").hidden = pages <= 1;
  $("prev-page").disabled = state.tablePage === 0;
  $("next-page").disabled = state.tablePage >= pages - 1;
  text("page-label", `${state.tablePage + 1} / ${pages}`);
}

function renderScans() {
  const frame = state.frame?.scan;
  const timings = frame?.page_timings || [];
  const rtt = timings.map(page => page.rtt_ms).sort((a, b) => a - b);
  text("scan-window", timings.length
    ? `本快照 ${timings.length} 页，首末页响应 ${date(timings[0].observed_at)} → ${date(timings.at(-1).observed_at)}，单页响应中位 ${number(rtt[Math.floor(rtt.length / 2)])} ms。`
    : "每条席位时间取自对应目录页的响应接收时间。");
  $("scan-list").replaceChildren(...state.scans.slice().reverse().map(scan => {
    const row = element("tr");
    const label = scan.status === "ok" ? "已保存" : scan.status === "running" ? "采集中" : `失败 · ${scan.error}`;
    for (const value of [scopeLabel(scan.scope), `${date(scan.started_at)} → ${date(scan.finished_at)}`,
      `${scan.pages_done} / ${scan.pages_total ?? "—"}`, number(scan.requests), label]) row.append(element("td", value));
    return row;
  }));
}

function render() {
  const rows = (state.frame?.sections || []).filter(matches);
  const events = (state.frame?.events || []).filter(event => matches(event.section));
  renderMetrics(rows, events);
  renderLocations(rows);
  renderRanks(events);
  renderEvents(events);
  renderSections(rows);
  if ($("scans").open) renderScans();
}

function filtersChanged() {
  state.tablePage = 0;
  state.eventLimit = 12;
  render();
}

async function openHistory(section) {
  const frame = state.frame;
  if (!frame) return;
  const request = ++state.historyRequest;
  stopPlayback();
  text("history-title", section.name);
  text("history-description", `${section.title} · ${section.term_name} · ${section.location_name || "未列地点"} · ID ${section.section_id}`);
  text("history-note", "读取历史观测…");
  $("history-list").replaceChildren();
  $("history").showModal();
  try {
    const params = new URLSearchParams({ scan: frame.scan.id, section: section.section_id });
    const history = await fetchJSON(`/api/history?${params}`);
    if (request !== state.historyRequest) return;
    text("history-note", `同范围内截至所选快照的 ${history.length} 轮观测。`);
    $("history-list").replaceChildren(...history.slice().reverse().map(entry => {
      const tr = element("tr");
      tr.append(element("td", date(entry.observed_at || entry.finished_at), "mono"));
      for (const key of ["enrolled", "capacity", "available", "waitlisted"]) tr.append(element("td", number(entry[key]), "number mono"));
      const label = !entry.section_id ? "本轮未返回" : entry.seat_counts === "unlimited" ? `${status(entry.status)} · 不限` : status(entry.status);
      tr.append(element("td", label));
      return tr;
    }));
  } catch (error) {
    if (request === state.historyRequest) text("history-note", `读取失败。${error.message}`);
  }
}

$("scope").onchange = () => {
  stopPlayback();
  ++state.frameRequest;
  state.scope = $("scope").value;
  linkSource(state.scopes.get(state.scope)[0].scope);
  state.follow = true;
  state.selected = null;
  state.frame = null;
  $("term").value = "";
  $("location").value = "";
  filtersChanged();
  collectorStatus();
  const latest = frames().at(-1);
  if (latest) loadFrame(latest.id);
  else {
    text("summary", "等待完整快照 · 北京时间 UTC+8");
    setOptions($("term"), [["", "全部学期"]]);
    setOptions($("location"), [["", "全部地点"]]);
    renderPlayback();
  }
};
$("timeline").oninput = () => {
  const candidate = frames()[Number($("timeline").value)];
  if (candidate) text("frame-time", date(candidate.finished_at));
};
$("timeline").onchange = () => jump(Number($("timeline").value));
$("back").onclick = () => jump(frames().findIndex(scan => scan.id === state.selected) - 1);
$("forward").onclick = () => jump(frames().findIndex(scan => scan.id === state.selected) + 1);
$("play").onclick = () => {
  if (state.playing) { stopPlayback(); return; }
  const snapshots = frames();
  const position = snapshots.findIndex(scan => scan.id === state.selected);
  state.follow = false;
  state.playing = true;
  playStep(position >= snapshots.length - 1 ? 0 : position + 1);
};
$("live").onclick = () => {
  stopPlayback();
  state.follow = true;
  const latest = frames().at(-1);
  if (latest) loadFrame(latest.id);
};
$("term").onchange = $("location").onchange = $("seat-filter").onchange = filtersChanged;
$("search").oninput = filtersChanged;
$("event-filter").onchange = () => { state.eventLimit = 12; render(); };
$("event-more").onclick = () => { state.eventLimit += 20; render(); };
$("location-more").onclick = () => { state.moreLocations = !state.moreLocations; render(); };
$("prev-page").onclick = () => { state.tablePage--; render(); };
$("next-page").onclick = () => { state.tablePage++; render(); };
$("scans").ontoggle = renderScans;
$("close-history").onclick = () => $("history").close();
$("history").onclose = () => { ++state.historyRequest; };

refreshScans();
setInterval(refreshScans, 3000);
