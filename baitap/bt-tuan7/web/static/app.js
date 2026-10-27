"use strict";

const $ = (id) => document.getElementById(id);
const state = { id: null, busy: false, ended: false, limit: 32000, features: {}, points: [], tools: new Map(), compactions: [], response: null };
const printable = (value) => typeof value === "string" ? value : JSON.stringify(value ?? null, null, 2);
const number = (value) => Number.isFinite(Number(value)) ? Math.max(0, Number(value)) : 0;
const format = (value) => new Intl.NumberFormat("vi-VN").format(number(value));

function notice(message = "") {
  $("notice").textContent = message;
  $("notice").hidden = !message;
}

function controls(label) {
  const active = Boolean(state.id) && !state.ended;
  $("send").disabled = $("message").disabled = !active || state.busy;
  $("compact").disabled = !active || state.busy || !state.features.compaction;
  $("end").disabled = !active || state.busy;
  $("create").disabled = state.busy || active;
  $("create").title = active ? "Kết thúc session hiện tại trước khi tạo session mới." : "";
  $("status").textContent = label || (state.busy ? "Agent đang chạy…" : state.ended ? "Session đã kết thúc" : active ? "Sẵn sàng" : "Chưa có session");
  $("status").className = `status ${state.busy ? "busy" : active ? "active" : ""}`;
}

async function request(path, options = {}) {
  const response = await fetch(path, { ...options, headers: { "Content-Type": "application/json", ...options.headers } });
  if (!response.ok) {
    let detail;
    try { detail = (await response.json()).detail; } catch { detail = response.statusText; }
    throw new Error(typeof detail === "string" ? detail : printable(detail || `HTTP ${response.status}`));
  }
  return response;
}

function message(role, content, extra = "") {
  $("welcome")?.remove();
  const article = document.createElement("article");
  article.className = `message ${role} ${extra}`;
  const name = document.createElement("div");
  name.className = "role";
  name.textContent = role === "user" ? "Bạn" : role === "assistant" ? "Agent" : "Hệ thống";
  const body = document.createElement("div");
  body.className = "content";
  body.textContent = content;
  article.append(name, body);
  $("messages").append(article);
  scrollChat();
  return body;
}

function scrollChat() { $("messages").scrollTop = $("messages").scrollHeight; }

function usage(data, record = false) {
  const prompt = number(data.prompt_tokens);
  $("prompt").textContent = format(prompt);
  $("completion").textContent = format(data.completion_tokens);
  $("cached").textContent = format(data.cached_tokens);
  $("estimated").hidden = !data.estimated;
  const ratio = prompt / state.limit * 100;
  $("context-percent").textContent = `${ratio.toFixed(1)}%`;
  $("context-fill").style.width = `${Math.min(100, ratio)}%`;
  $("context-fill").classList.toggle("high", ratio > 70);
  $("context-meter").setAttribute("aria-valuenow", String(Math.min(100, ratio)));
  $("context-meter").setAttribute("aria-valuetext", `${format(prompt)} / ${format(state.limit)} token (${ratio.toFixed(1)}%)`);
  if (record) { state.points.push(prompt); chart(); }
}

function chart() {
  const points = state.points;
  const max = Math.max(1, ...points);
  $("token-line").setAttribute("points", points.map((v, i) => `${points.length === 1 ? 4 : 4 + i / (points.length - 1) * 352},${60 - v / max * 54}`).join(" "));
  $("token-chart").setAttribute("aria-label", `Prompt token theo lượt: ${points.map(format).join(", ") || "chưa có dữ liệu"}`);
  $("chart-caption").textContent = points.length ? `${points.length} mốc · đỉnh ${format(max)} token · mới nhất ${format(points.at(-1))}` : "Prompt token qua từng lượt gọi · chưa có dữ liệu";
}

function toolView(data, inline) {
  const details = document.createElement("details");
  details.className = `tool ${inline ? "inline-tool" : ""}`;
  const summary = document.createElement("summary");
  const name = document.createElement("span"); name.textContent = data.name || "tool";
  const status = document.createElement("span"); status.className = "tool-state"; status.textContent = "Đang chạy";
  summary.append(name, status);
  const args = document.createElement("pre"); args.textContent = `Arguments\n${printable(data.arguments)}`;
  const result = document.createElement("pre"); result.textContent = "Đang chờ kết quả…";
  details.append(summary, args, result);
  (inline ? $("messages") : $("tool-list")).append(details);
  return { result, status };
}

function renderCompactions() {
  $("compactions").replaceChildren();
  for (const [index, item] of state.compactions.entries()) {
    const div = document.createElement("div"); div.className = "compaction";
    const p = document.createElement("p");
    p.textContent = `#${index + 1} · ${item.reason || "compact"}\n${format(item.tokens_before)} → ${format(item.tokens_after)} token · pruned: ${printable(item.pruned ?? 0)}`;
    div.append(p); $("compactions").append(div);
  }
  if (!state.compactions.length) $("compactions").textContent = "Chưa compact trong session này.";
}

function eventReceived(event) {
  const data = event.data || {};
  switch (event.type) {
    case "llm_call":
      state.response = null;
      controls(`Đang gọi model · lượt ${data.turn}`); break;
    case "text_delta":
      if (!state.response) state.response = message("assistant", "");
      state.response.textContent += data.text || "";
      scrollChat(); break;
    case "llm_response":
      usage(data.usage || {}, true);
      if (data.content) {
        if (state.response) state.response.textContent = data.content;
        else state.response = message("assistant", data.content);
      }
      break;
    case "tool_call": {
      $("tools-empty").hidden = true;
      const views = [toolView(data, false), toolView(data, true)];
      state.tools.set(data.id, views); $("tool-count").textContent = state.tools.size;
      scrollChat(); break;
    }
    case "tool_result":
      for (const view of state.tools.get(data.id) || []) {
        view.result.textContent = `Result\n${printable(data.result)}`;
        view.status.textContent = typeof data.result === "string" && data.result.startsWith("ERROR:") ? "Lỗi tool" : "Hoàn tất";
      }
      break;
    case "final":
      if (state.response) state.response.textContent = data.content || "(Phản hồi trống)";
      else message("assistant", data.content || "(Phản hồi trống)");
      state.response = null; break;
    case "error": notice(data.message || "Agent gặp lỗi."); message("system", data.message || "Agent gặp lỗi.", "error"); break;
    case "cancelled":
      message("system", "Đã dừng lượt chạy."); state.response = null; break;
    case "memory_injected":
      $("memory-injected").textContent = data.text || "Không có memory được inject.";
      $("memory-injected").scrollTop = $("memory-injected").scrollHeight;
      break;
    case "memory_extracted":
      $("memory-extracted").textContent = data.error ? `Trích xuất thất bại: ${data.error}` : printable(data.ops || []);
      break;
    case "compacted":
      $("checkpoint").textContent = printable(data.checkpoint);
      state.compactions.push(data); renderCompactions();
      if (!state.points.length || state.points.at(-1) !== number(data.tokens_before)) state.points.push(number(data.tokens_before));
      usage({ prompt_tokens: data.tokens_after, estimated: true }, true);
      message("system", `Đã compact: ${format(data.tokens_before)} → ${format(data.tokens_after)} token (${data.reason || "manual"}).`);
      break;
  }
}

async function readEvents(response) {
  if (!response.body) throw new Error("Trình duyệt không hỗ trợ đọc stream.");
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  function dispatch(block) {
    const data = block.split(/\r?\n/).filter((line) => line.startsWith("data:")).map((line) => line.slice(5).replace(/^ /, "")).join("\n");
    if (data && data !== "[DONE]") eventReceived(JSON.parse(data));
  }
  try {
    while (true) {
      const { value, done } = await reader.read();
      buffer += decoder.decode(value, { stream: !done });
      let separator;
      while ((separator = /\r?\n\r?\n/.exec(buffer))) {
        dispatch(buffer.slice(0, separator.index));
        buffer = buffer.slice(separator.index + separator[0].length);
      }
      if (done) { if (buffer.trim()) dispatch(buffer); break; }
    }
  } finally { reader.releaseLock(); }
}

async function refreshState() {
  if (!state.id) return;
  const data = await (await request(`/api/sessions/${state.id}/state`)).json();
  state.ended = Boolean(data.ended);
  state.limit = number(data.context_limit || data.config?.context_limit || state.limit) || 32000;
  // A compact event is a current context estimate; last_usage still describes the previous model call.
  const currentUsage = data.last_usage || data.usage;
  if (currentUsage && !state.compactions.length) usage(currentUsage);
  if (data.memory_injected) {
    $("memory-injected").textContent = printable(data.memory_injected);
    $("memory-injected").scrollTop = $("memory-injected").scrollHeight;
  }
  if (data.checkpoint) $("checkpoint").textContent = printable(data.checkpoint);
  if (Array.isArray(data.compactions) && data.compactions.length) { state.compactions = data.compactions; renderCompactions(); }
}

async function refreshMemory() {
  $("refresh-memory").disabled = true;
  try {
    const data = await (await request("/api/memory")).json();
    const rows = Array.isArray(data) ? data : data.memories || data.items || [...(data.active || []), ...(data.superseded || [])];
    $("memory-rows").replaceChildren();
    for (const row of rows) {
      const tr = document.createElement("tr");
      const old = row.status === "superseded" || Boolean(row.superseded_by) || row.active === false;
      tr.classList.toggle("superseded", old);
      for (const value of [`${row.topic || "—"} / ${row.key || row.id || "—"}`, row.value ?? row.content ?? "", old ? "Đã thay thế" : row.status || "Active"]) {
        const td = document.createElement("td"); td.textContent = printable(value); tr.append(td);
      }
      const metadata = document.createElement("details");
      const summary = document.createElement("summary");
      summary.textContent = `Nguồn / lịch sử #${row.id ?? "—"}`;
      const provenance = document.createElement("pre");
      provenance.textContent = [
        `ID: ${row.id ?? "—"}`,
        `Nguồn: ${row.source ?? "—"}`,
        `Session: ${row.session_id ?? "—"}`,
        `Thời điểm (theo store): ${row.created_at ?? "—"}`,
        `Thay bởi: ${row.superseded_by == null ? "—" : `#${row.superseded_by}`}`,
        `Lý do: ${row.reason ?? "—"}`,
      ].join("\n");
      metadata.append(summary, provenance);
      tr.cells[2].append(metadata);
      $("memory-rows").append(tr);
    }
    $("memory-status").textContent = rows.length ? `${rows.length} memory · bản đã thay thế được làm mờ.` : "Kho memory đang trống.";
  } catch (error) {
    $("memory-rows").replaceChildren();
    $("memory-status").textContent = `Không đọc được kho memory: ${error.message}`;
  }
  finally { $("refresh-memory").disabled = false; }
}

$("config-form").addEventListener("submit", async (event) => {
  event.preventDefault(); if (state.busy) return;
  notice(); state.busy = true; controls("Đang tạo session…");
  const form = new FormData(event.currentTarget);
  const features = Object.fromEntries(["memory", "compaction", "codemode", "native_log_tools"].map((key) => [key, form.has(key)]));
  const body = { features, tool_mode: form.get("tool_mode") };
  for (const key of ["base_url", "api_key", "model"]) if (form.get(key)) body[key] = String(form.get(key)).trim();
  if (form.get("context_limit")) body.context_limit = Number(form.get("context_limit"));
  try {
    const data = await (await request("/api/sessions", { method: "POST", body: JSON.stringify(body) })).json();
    state.id = data.session_id; state.ended = false; state.features = features;
    state.limit = number(data.context_limit || body.context_limit) || 32000;
    state.points = []; state.tools.clear(); state.compactions = []; state.response = null;
    $("messages").replaceChildren(); $("tool-list").replaceChildren(); $("tool-count").textContent = "0"; $("tools-empty").hidden = false;
    $("memory-injected").textContent = features.memory ? "Memory sẽ được inject khi gửi tin nhắn đầu tiên." : "Session này không bật memory.";
    $("memory-extracted").textContent = "Chưa có sự kiện trích xuất.";
    $("memory-rows").replaceChildren(); $("memory-status").textContent = "Bấm Làm mới để đọc kho memory dùng chung.";
    $("checkpoint").textContent = "Chưa có checkpoint."; renderCompactions(); usage({}); chart();
    $("session-label").textContent = `Session ${state.id}`;
    message("system", "Session sẵn sàng. Gửi tin nhắn để bắt đầu agent loop.");
    try { await refreshState(); } catch (error) { notice(`Đã tạo session, nhưng chưa đọc được trạng thái: ${error.message}`); }
    if (features.memory) await refreshMemory();
  } catch (error) { notice(`Không thể tạo session: ${error.message}`); }
  finally { state.busy = false; controls(); if (state.id && !state.ended) $("message").focus(); }
});

$("chat-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const text = $("message").value.trim();
  if (!text || !state.id || state.busy || state.ended) return;
  state.busy = true; state.response = null; notice(); controls();
  message("user", text); $("message").value = "";
  try {
    const response = await request(`/api/sessions/${state.id}/chat`, { method: "POST", body: JSON.stringify({ message: text }) });
    await readEvents(response);
    await refreshState();
    if (state.features.memory) await refreshMemory();
  } catch (error) {
    notice(`Không thể hoàn tất yêu cầu: ${error.message}`);
    message("system", error.message, "error");
    // A disconnected stream may have closed the server session to protect tool history.
    try { await refreshState(); } catch { /* Keep the original stream error visible. */ }
  }
  finally { state.busy = false; controls(); $("message").focus(); }
});

async function action(name) {
  if (!state.id || state.busy || state.ended) return;
  state.busy = true; notice(); controls(name === "end" ? "Đang kết thúc session…" : "Đang compact…");
  try {
    const data = await (await request(`/api/sessions/${state.id}/${name}`, { method: "POST", body: "{}" })).json();
    const events = Array.isArray(data) ? data : data.events || [];
    for (const event of events) eventReceived(event);
    if (name === "end") { state.ended = true; message("system", "Session đã kết thúc. Có thể tạo session mới để kiểm tra memory."); }
    await refreshState();
    if (state.features.memory) await refreshMemory();
  } catch (error) { notice(error.message); }
  finally { state.busy = false; controls(); }
}

$("compact").addEventListener("click", () => action("compact"));
$("end").addEventListener("click", () => action("end"));
$("refresh-memory").addEventListener("click", refreshMemory);
$("message").addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) { event.preventDefault(); $("chat-form").requestSubmit(); }
});
const tabs = [...document.querySelectorAll('[role="tab"]')];
function selectTab(tab) {
  for (const item of tabs) {
    const active = item === tab;
    item.setAttribute("aria-selected", String(active)); item.tabIndex = active ? 0 : -1;
    $(item.getAttribute("aria-controls")).hidden = !active;
  }
  if (tab.id === "tab-memory") {
    refreshMemory();
    $("memory-injected").scrollTop = $("memory-injected").scrollHeight;
  }
}
for (const [index, tab] of tabs.entries()) {
  tab.addEventListener("click", () => selectTab(tab));
  tab.addEventListener("keydown", (event) => {
    let next;
    if (event.key === "ArrowRight") next = tabs[(index + 1) % tabs.length];
    if (event.key === "ArrowLeft") next = tabs[(index + tabs.length - 1) % tabs.length];
    if (event.key === "Home") next = tabs[0];
    if (event.key === "End") next = tabs.at(-1);
    if (next) { event.preventDefault(); selectTab(next); next.focus(); }
  });
}
controls();
