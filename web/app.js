/* Gỗ Mộc Workspace — khung ứng dụng dùng chung (docs/web-workspace-spec.md §3–7).
 * Quy tắc: không gửi danh tính từ trình duyệt; dữ liệu từ server chỉ chèn bằng textContent. */
(function () {
  "use strict";

  // ---------------------------------------------------------------- tiện ích DOM
  function el(tag, attrs, ...kids) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v == null || v === false) continue;
      if (k === "class") node.className = v;
      else if (k === "text") node.textContent = String(v);
      else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
      else node.setAttribute(k, v === true ? "" : String(v));
    }
    for (const kid of kids.flat()) {
      if (kid == null || kid === false) continue;
      node.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
    }
    return node;
  }

  const ICONS = {
    home: "M3 10.5 12 3l9 7.5M5 9v11h5v-6h4v6h5V9",
    spark: "M12 3v4M12 17v4M3 12h4M17 12h4M6 6l2.5 2.5M15.5 15.5 18 18M6 18l2.5-2.5M15.5 8.5 18 6",
    users: "M16 19v-1a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v1M9 10a3 3 0 1 0 0-6 3 3 0 0 0 0 6M22 19v-1a4 4 0 0 0-3-3.9M16 4.1a3 3 0 0 1 0 5.8",
    box: "M21 8 12 3 3 8v8l9 5 9-5zM3 8l9 5 9-5M12 13v8",
    receipt: "M6 3h12v18l-3-2-3 2-3-2-3 2zM9 8h6M9 12h6M9 16h3",
    chart: "M4 20V10M10 20V4M16 20v-7M22 20H2",
    check: "M9 11l3 3 8-8M20 12v7a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h9",
    clock: "M12 7v5l3 2M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18",
    book: "M4 19.5A2.5 2.5 0 0 1 6.5 17H20V3H6.5A2.5 2.5 0 0 0 4 5.5zM4 19.5A2.5 2.5 0 0 0 6.5 22H20v-5",
    shield: "M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10",
    bot: "M12 8V4M8 4h8M5 8h14v10a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2zM9 13h.01M15 13h.01",
    gauge: "M12 14l4-4M3.3 17a9 9 0 1 1 17.4 0",
    activity: "M22 12h-4l-3 9L9 3l-3 9H2",
    bell: "M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9M10.3 21a1.9 1.9 0 0 0 3.4 0",
    search: "M11 19a8 8 0 1 0 0-16 8 8 0 0 0 0 16M21 21l-4.3-4.3",
    menu: "M4 6h16M4 12h16M4 18h16",
    close: "M18 6 6 18M6 6l12 12",
    send: "M22 2 11 13M22 2l-7 20-4-9-9-4z",
    plus: "M12 5v14M5 12h14",
    trash: "M3 6h18M8 6V4h8v2M6 6l1 14h10l1-14",
    eye: "M2 12s3-7 10-7 10 7 10 7-3 7-10 7-10-7-10-7Z M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6Z",
    eyeOff: "M9.88 9.88a3 3 0 1 0 4.24 4.24M10.73 5.08A10.43 10.43 0 0 1 12 5c7 0 10 7 10 7a13.16 13.16 0 0 1-1.67 2.68M6.61 6.61A13.526 13.526 0 0 0 2 12s3 7 10 7a9.74 9.74 0 0 0 5.39-1.61M3 3l18 18",
    arrow: "M9 18l6-6-6-6",
    lock: "M5 11h14v10H5zM8 11V7a4 4 0 0 1 8 0v4",
    panel: "M3 5h18v14H3zM9 5v14",
    mail: "M4 6h16v12H4zM4 7l8 6 8-6",
    cup: "M17 8h1a4 4 0 0 1 0 8h-1M3 8h14v9a4 4 0 0 1-4 4H7a4 4 0 0 1-4-4zM6 2v2M10 2v2M14 2v2",
  };

  function icon(name, cls) {
    const ns = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("class", "ws-icon" + (cls ? " " + cls : ""));
    svg.setAttribute("aria-hidden", "true");
    const p = document.createElementNS(ns, "path");
    p.setAttribute("d", ICONS[name] || ICONS.spark);
    svg.append(p);
    return svg;
  }

  // ---------------------------------------------------------------- định dạng
  const fmt = {
    money: (v) => (v == null ? "—" : Number(v).toLocaleString("vi-VN") + " ₫"),
    num: (v) => (v == null ? "—" : Number(v).toLocaleString("vi-VN")),
    date: (v) => {
      if (!v) return "—";
      const d = new Date(String(v).replace(" ", "T"));
      return isNaN(d) ? String(v) : d.toLocaleDateString("vi-VN", { timeZone: "Asia/Ho_Chi_Minh" });
    },
    when: (v) => {
      if (!v) return "—";
      const d = new Date(String(v).replace(" ", "T"));
      return isNaN(d)
        ? String(v)
        : d.toLocaleString("vi-VN", { timeZone: "Asia/Ho_Chi_Minh", dateStyle: "short", timeStyle: "short" });
    },
  };

  // ---------------------------------------------------------------- vai trò & menu
  const ROLE_LABEL = { driver: "Tài xế", staff: "Nhân viên", manager: "Quản lý", director: "Giám đốc", admin: "Quản trị" };
  const DEPT_LABEL = { ops: "Vận hành", hr: "Nhân sự", finance: "Kế toán", sales: "Bán hàng", marketing: "Marketing", cs: "CSKH" };

  const BRANCH_LABEL = { hq: "Văn phòng", kho_go_vap: "Kho Gò Vấp", q1: "Quán Quận 1", q3: "Quán Quận 3", binh_thanh: "Quán Bình Thạnh", phu_nhuan: "Quán Phú Nhuận", thu_duc: "Quán Thủ Đức" };
  const branchName = (b) => BRANCH_LABEL[b] || b || "—";

  function roleKey(id) {
    if (!id) return "anon";
    if (id.role === "driver") return "driver";
    if (id.department === "ops" && id.branch === "kho_go_vap" && id.role === "staff") return "warehouse";
    if (id.role === "admin") return "admin";
    if (id.role === "director") return "director";
    if (id.department === "hr") return "hr";
    if (id.department === "finance") return id.role === "manager" ? "finance_lead" : "finance";
    if (id.department === "marketing") return id.role === "manager" ? "marketing_lead" : "marketing";
    if (id.department === "ops" && id.role === "manager") return id.branch === "kho_go_vap" ? "store_lead_wh" : "store_lead";
    return "staff";
  }

  // Ai thấy mục nào do server quyết (`pages` trong config/policy.yaml, trả qua /api/actions); ở đây chỉ có nhãn và thứ tự.
  const NAV_RULES = [
    { group: null, items: [
      { href: "/home", label: "Tổng quan", icon: "home" },
      { href: "/assistant", label: "Trợ lý", icon: "spark" },
    ] },
    { group: "Công việc", items: [
      { href: "/requests", label: "Yêu cầu của tôi", icon: "check" },
      { href: "/hr", label: "Nhân sự", icon: "users" },
      { href: "/transfers", label: "Chuyến hàng", icon: "box" },
      { href: "/inventory", label: "Kho", icon: "box" },
      { href: "/sales", label: "Bán hàng", icon: "chart" },
      { href: "/cs", label: "CSKH & Hộp thư", icon: "mail" },
      { href: "/invoices", label: "Hoá đơn", icon: "receipt" },
      { href: "/marketing", label: "Lịch Marketing", icon: "clock" },
      { href: "/approvals", label: "Phê duyệt", icon: "check", count: "approvals" },
      { href: "/jobs", label: "Báo cáo định kỳ", icon: "clock" },
    ] },
    { group: "Tra cứu", items: [{ href: "/sop", label: "Quy định nội bộ", icon: "book" }] },
    { group: "Quản trị", items: [
      { href: "/audit", label: "Nhật ký", icon: "shield" },
      { href: "/usage", label: "Sử dụng LLM", icon: "shield" },
      { href: "/agents", label: "Đội agent", icon: "bot" },
      { href: "/evals", label: "Chất lượng", icon: "gauge" },
    ] },
  ];

  function navFor() {
    return NAV_RULES.map((g) => ({
      group: g.group,
      items: g.items.filter((i) => canOpen(i.href)),
    })).filter(
      (g) => g.items.length
    );
  }

  function isCurrent(item) {
    const path = location.pathname;
    return path === item.href.split("#")[0];
  }

  // ---------------------------------------------------------------- API
  const state = { me: null, info: null, counts: {}, actions: new Set(), askable: new Set(), pages: new Set(["/home"]) };
  const can = (name) => state.actions.has(name);
  /** Vai trò này mở được trang không. Mọi link nội bộ phải qua đây: không mở được thì không hiện link. */
  const canOpen = (href) => href.startsWith("#") || state.pages.has(href.split(/[?#]/)[0]);
  /** Nơi xem một phiếu: người duyệt vào Phê duyệt, người gửi vào Yêu cầu của tôi. Không có trang nào thì trả null. */
  const approvalHref = (aid) => {
    const page = ["/approvals", "/requests"].find(canOpen);
    return page ? page + (aid ? "#" + encodeURIComponent(aid) : "") : null;
  };

  const ERR = {
    401: "Phiên đăng nhập đã hết. Vui lòng đăng nhập lại.",
    403: "Bạn không có quyền thực hiện việc này.",
    policy_denied: "Bạn không có quyền thực hiện việc này.",
    self_approval_denied: "Bạn không thể tự duyệt phiếu do mình tạo.",
    self_approval: "Bạn không thể tự duyệt phiếu do mình tạo.",
    validation_failed: "Thông tin chưa hợp lệ, vui lòng kiểm tra lại.",
    not_found: "Không tìm thấy dữ liệu phù hợp.",
    tool_timeout: "Hệ thống phản hồi chậm. Việc có thể đã được ghi nhận — kiểm tra lại trước khi thử lại.",
    network: "Có lỗi khi kết nối. Thử lại sau ít phút.",
  };

  class ApiError extends Error {
    constructor(status, code, message, field, outcome) {
      super(message);
      this.status = status;
      this.code = code;
      this.field = field;
      this.outcome = outcome;
    }
  }

  function messageFor(status, code, detail) {
    if (code && ERR[code]) return code === "validation_failed" && detail ? detail : ERR[code];
    if (ERR[status]) return ERR[status];
    if (status === 422) return ERR.validation_failed;
    if (status >= 500) return ERR.network;
    return typeof detail === "string" && detail ? detail : ERR.network;
  }

  async function api(path, opts) {
    const o = opts || {};
    const method = (o.method || (o.body !== undefined ? "POST" : "GET")).toUpperCase();
    const headers = { Accept: "application/json" };
    let body;
    if (o.body instanceof FormData) body = o.body;
    else if (o.body !== undefined) {
      headers["Content-Type"] = "application/json";
      body = JSON.stringify(o.body);
    }
    if (method !== "GET" && state.me) headers["X-CSRF-Token"] = state.me.csrf_token || "";
    let res;
    try {
      res = await fetch(path, { method, headers, body, credentials: "same-origin" });
    } catch (_e) {
      throw new ApiError(0, "network", ERR.network);
    }
    let data = null;
    const text = await res.text();
    try {
      data = text ? JSON.parse(text) : null;
    } catch (_e) {
      data = text;
    }
    if (!res.ok) {
      const detail = data && data.detail !== undefined ? data.detail : data;
      const code = detail && typeof detail === "object" ? (detail.code || (detail.error && detail.error.code)) : null;
      const raw = detail && typeof detail === "object" ? (detail.message || (detail.error && detail.error.message)) : detail;
      if (res.status === 401 && !o.allow401) {
        location.href = "/login?next=" + encodeURIComponent(location.pathname + location.search + location.hash);
      }
      throw new ApiError(res.status, code, messageFor(res.status, code, raw));
    }
    return data;
  }

  /** Gọi action dùng chung; trả ActionResult. Lỗi nghiệp vụ không ném, nằm ở result.error. */
  async function action(name, inputs, draftMeta) {
    const r = await api("/api/actions/" + encodeURIComponent(name), {
      body: { inputs: inputs || {}, ...(draftMeta || {}) },
    });
    if (r && r.status === "failed" && r.error) r.message = messageFor(0, r.error.code, r.error.message);
    return r;
  }

  // ---------------------------------------------------------------- toast & dialog
  function toast(text, opts) {
    const o = opts || {};
    let box = document.querySelector(".ws-toasts");
    if (!box) {
      box = el("div", { class: "ws-toasts" });
      document.body.append(box);
    }
    const t = el("div", { class: "ws-toast" + (o.tone === "bad" ? " t-bad" : ""), role: o.tone === "bad" ? "alert" : "status" }, el("span", { text }));
    if (o.link) t.append(el("a", { href: o.link.href, text: o.link.label }));
    t.append(el("button", { type: "button", "aria-label": "Đóng thông báo", onclick: () => t.remove() }, "×"));
    box.append(t);
    if (o.tone !== "bad") setTimeout(() => t.remove(), 5000);
  }

  function confirmDialog(opts) {
    return new Promise((resolve) => {
      const opener = document.activeElement;
      const ok = el("button", { class: "ws-btn", type: "button", text: opts.ok || "Xác nhận" });
      const cancel = el("button", { class: "ws-btn is-ghost", type: "button", text: "Huỷ" });
      const dlg = el(
        "dialog",
        { class: "ws-dialog", "aria-labelledby": "ws-dlg-t" },
        el("h2", { id: "ws-dlg-t", text: opts.title }),
        ...(opts.lines || []).map((l) => el("p", { class: "ws-sub", text: l })),
        el("div", { class: "ws-actions" }, cancel, ok)
      );
      const done = (v) => {
        dlg.close();
        dlg.remove();
        if (opener && opener.focus) opener.focus();
        resolve(v);
      };
      ok.onclick = () => done(true);
      cancel.onclick = () => done(false);
      dlg.addEventListener("cancel", (e) => {
        e.preventDefault();
        done(false);
      });
      document.body.append(dlg);
      dlg.showModal();
      cancel.focus();
    });
  }

  function empty(text, cta) {
    return el("div", { class: "ws-empty" }, el("p", { text }), cta || null);
  }

  function errorBox(err, retry) {
    return el(
      "div",
      { class: "ws-error", role: "alert" },
      el("p", { text: err && err.message ? err.message : ERR.network }),
      retry ? el("button", { class: "ws-btn is-ghost", type: "button", onclick: retry, text: "Thử lại" }) : null
    );
  }

  function skeleton(lines) {
    return el("div", { "aria-busy": "true", "aria-label": "Đang tải" }, ...Array.from({ length: lines || 3 }, (_, i) =>
      el("div", { class: "ws-skel", style: "margin:10px 0;width:" + (90 - i * 15) + "%" })
    ));
  }

  function badge(status) {
    const map = {
      pending: ["Chờ duyệt", "t-warn"],
      pending_approval: ["Chờ duyệt", "t-warn"],
      waiting_approval: ["Chờ duyệt", "t-warn"],
      approved: ["Đã duyệt", "t-ok"],
      expired: ["Hết hạn", "t-bad"],
      bank_review_pending: ["Chờ kiểm tra", "t-warn"],
      bank_review_done: ["Đã kiểm tra", "t-ok"],
      done: ["Hoàn tất", "t-ok"],
      rejected: ["Từ chối", "t-bad"],
      failed: ["Lỗi", "t-bad"],
      denied: ["Bị chặn quyền", "t-bad"],
      skipped: ["Bỏ qua", ""],
      running: ["Đang xử lý", "t-info"],
      ok: ["Xong", "t-ok"],
      no_data: ["Không có dữ liệu", ""],
      invalid_param: ["Gọi lại", "t-warn"],
      error: ["Lỗi", "t-bad"],
      needs_confirmation: ["Chờ bạn xác nhận", "t-info"],
    };
    const [label, tone] = map[status] || [status || "—", ""];
    return el("span", { class: "ws-badge " + tone }, status === "denied" ? icon("lock") : null, label);
  }

  function approvalBadge(approval) {
    if (isExpired(approval)) return badge("expired");
    if (approval.kind === "supplier_bank_change") {
      if (approval.status === "approved") return badge("bank_review_done");
      if (isPending(approval)) return badge("bank_review_pending");
    }
    return badge(approval.status);
  }

  // ---------------------------------------------------------------- khung
  function brand() {
    return el("a", { class: "ws-brand", href: "/home", "aria-label": "Gỗ Mộc Workspace — Tổng quan" }, icon("cup"), el("span", { text: "Gỗ Mộc" }));
  }

  // Đóng/mở thanh menu bên trái; lưu lựa chọn của người dùng, chưa chọn thì theo độ rộng màn hình.
  const SIDEBAR_KEY = "ws.sidebar";
  const sidebarPref = () => {
    try {
      return localStorage.getItem(SIDEBAR_KEY);
    } catch (_e) {
      return null;
    }
  };
  function sidebarOpen() {
    const pref = sidebarPref();
    return pref ? pref === "open" : window.matchMedia("(min-width: 1024px)").matches;
  }
  function syncSidebar() {
    const open = sidebarOpen();
    const app = document.querySelector(".ws-app");
    if (app) {
      app.classList.toggle("is-open", open);
      app.classList.toggle("is-closed", !open);
    }
    for (const b of document.querySelectorAll(".ws-collapse")) {
      b.setAttribute("aria-expanded", String(open));
      b.setAttribute("aria-label", open ? "Thu gọn menu" : "Mở rộng menu");
      b.title = open ? "Thu gọn menu" : "Mở rộng menu";
    }
  }
  function sidebarToggle() {
    return el("button", {
      class: "ws-collapse",
      type: "button",
      "aria-controls": "ws-main",
      onclick: () => {
        try {
          localStorage.setItem(SIDEBAR_KEY, sidebarOpen() ? "closed" : "open");
        } catch (_e) {
          /* không lưu được thì chỉ áp dụng cho lần này */
        }
        syncSidebar();
      },
    }, icon("arrow"));
  }
  window.addEventListener("resize", syncSidebar);

  function navTree(id, inSheet) {
    const nav = el("nav", { class: "ws-nav", "aria-label": "Điều hướng chính" }, brand());
    if (!inSheet) nav.append(sidebarToggle());
    for (const g of navFor()) {
      if (g.group) nav.append(el("div", { class: "ws-group", text: g.group }));
      for (const item of g.items) {
        const a = el("a", { class: "ws-item", href: item.href, title: item.label }, icon(item.icon), el("span", { class: "ws-label", text: item.label }));
        if (isCurrent(item)) a.setAttribute("aria-current", "page");
        if (item.count) a.append(el("span", { class: "ws-count", "data-count": item.count, hidden: true }));
        nav.append(a);
      }
    }
    return nav;
  }

  function initials(name) {
    // Bỏ phần chung của tên hư cấu ("Nhân vật … Mộc", "(hư cấu)") để mỗi người một chữ khác nhau
    const own = String(name || "").replace(/\(.*?\)/g, "").replace(/^\s*Nhân vật\s+/, "").replace(/\s+Mộc\s*$/, "").trim();
    const parts = own.split(/\s+/);
    return (parts[parts.length - 1][0] || "?").toUpperCase();
  }

  // ---------------------------------------------------------------- lịch sử một phiếu
  /** Nút "Lịch sử" kèm khối danh sách: ai làm gì lúc nào, do người bấm hay qua trợ lý. Chỉ dùng textContent. */
  function historyToggle(approvalId) {
    const panel = el("div", { class: "ws-history", hidden: true, "aria-live": "polite", style: "margin-top:10px" });
    const btn = el("button", { class: "ws-btn is-ghost", type: "button", "aria-expanded": "false", text: "Lịch sử" });
    let seq = 0;
    async function load() {
      const mine = ++seq;
      panel.replaceChildren(el("p", { class: "ws-sub", text: "Đang tải lịch sử…" }));
      try {
        const data = await api("/api/history/" + encodeURIComponent(approvalId));
        if (mine !== seq) return;
        const events = (data && data.events) || [];
        panel.replaceChildren(events.length
          ? el("ol", { style: "margin:0;padding-left:20px" }, ...events.map((e) =>
            el("li", {}, el("strong", { text: e.actor }), " " + e.action + " · " + fmt.when(e.at), e.source ? el("span", { class: "ws-sub", text: " · " + e.source }) : null)))
          : el("p", { class: "ws-sub", text: "Chưa có lịch sử." }));
      } catch (e) {
        if (mine === seq) panel.replaceChildren(errorBox(e, load));
      }
    }
    btn.onclick = () => {
      const open = panel.hidden;
      panel.hidden = !open;
      btn.setAttribute("aria-expanded", String(open));
      if (open) load();
    };
    return { button: btn, panel };
  }

  // ---------------------------------------------------------------- chuông thông báo
  /** Chuông cho mọi vai trò: đếm thông báo chưa đọc, bấm mở danh sách. Dữ liệu server chỉ vào DOM bằng textContent. */
  function notificationBell() {
    let items = [];
    let busy = false; // không bao giờ có hai request làm mới cùng lúc
    let failed = false;
    let epoch = 0; // tăng mỗi khi người dùng đổi trạng thái đọc, để bỏ kết quả làm mới đã gửi từ trước
    const dot = el("span", { class: "ws-dot", hidden: true });
    const btn = el("button", { class: "ws-iconbtn", type: "button", "aria-haspopup": "dialog", "aria-expanded": "false", "aria-controls": "ws-notif-panel", "aria-label": "Thông báo" }, icon("bell"), dot);
    const heading = el("h2", { class: "ws-notif-title", id: "ws-notif-title", text: "Thông báo", tabindex: "-1" });
    const markAll = el("button", { class: "ws-btn is-ghost", type: "button", text: "Đánh dấu tất cả đã đọc" });
    const status = el("p", { class: "ws-sub", role: "status" });
    const list = el("ul", { class: "ws-notif-list" });
    const panel = el("section", { class: "ws-notif", id: "ws-notif-panel", role: "dialog", "aria-labelledby": "ws-notif-title", hidden: true },
      el("div", { class: "ws-notif-head" }, heading, markAll), status, list);
    const wrap = el("div", { class: "ws-notif-wrap" }, btn, panel);

    const unread = () => items.filter((i) => !i.read).length;
    function render() {
      const n = unread();
      dot.textContent = n > 99 ? "99+" : String(n);
      dot.hidden = n === 0;
      btn.setAttribute("aria-label", n ? "Thông báo, " + n + " chưa đọc" : "Thông báo");
      markAll.disabled = n === 0;
      status.textContent = failed ? "Chưa cập nhật được, đang hiện danh sách lần trước." : "";
      status.hidden = !failed;
      if (!items.length) {
        list.replaceChildren(el("li", { class: "ws-sub ws-notif-empty", text: "Chưa có thông báo nào trong 14 ngày qua." }));
        return;
      }
      const focusedId = document.activeElement && list.contains(document.activeElement) ? document.activeElement.dataset.id : null;
      list.replaceChildren(...items.map((i) => {
        const row = el("button", { class: "ws-notif-row" + (i.read ? "" : " is-unread"), type: "button", "data-id": i.id },
          el("strong", { text: i.title }), el("span", { text: i.body }), el("span", { class: "ws-sub", text: fmt.when(i.created_at) + (i.read ? "" : " · chưa đọc") }));
        row.onclick = async () => {
          try {
            await api("/api/notifications/read", { body: { ids: [i.id] } });
          } catch (_e) {
            /* vẫn mở trang đích; lần sau sẽ đánh dấu lại */
          }
          if (i.href) location.href = i.href;
          else row.classList.remove("is-unread");
        };
        return el("li", {}, row);
      }));
      // Dựng lại danh sách không được làm mất focus bàn phím đang đứng trên một dòng.
      if (focusedId) {
        const again = [...list.querySelectorAll(".ws-notif-row")].find((r) => r.dataset.id === focusedId);
        if (again) again.focus();
        else heading.focus();
      }
    }
    async function refresh() {
      if (busy) return;
      busy = true;
      const started = epoch;
      try {
        const data = await api("/api/notifications");
        if (started === epoch) items = (data && data.items) || [];
        failed = false;
      } catch (_e) {
        failed = true; // giữ danh sách cũ
      } finally {
        busy = false;
        render();
      }
    }
    function close(focusBtn) {
      if (panel.hidden) return;
      panel.hidden = true;
      btn.setAttribute("aria-expanded", "false");
      if (focusBtn) btn.focus();
    }
    function open() {
      panel.hidden = false;
      btn.setAttribute("aria-expanded", "true");
      render();
      heading.focus();
      refresh();
    }
    btn.onclick = () => (panel.hidden ? open() : close(true));
    markAll.onclick = async () => {
      markAll.disabled = true;
      epoch++;
      try {
        await api("/api/notifications/read", { body: { all: true } });
        epoch++;
        items = items.map((i) => ({ ...i, read: true }));
      } catch (_e) {
        toast("Không đánh dấu được, hãy thử lại.");
      }
      render();
    };
    wrap.addEventListener("keydown", (e) => {
      if (e.key === "Escape" && !panel.hidden) {
        e.stopPropagation();
        close(true);
      }
    });
    document.addEventListener("click", (e) => {
      if (!wrap.contains(e.target)) close(false);
    });
    wrap.addEventListener("focusout", (e) => {
      if (!panel.hidden && e.relatedTarget && !wrap.contains(e.relatedTarget)) close(false);
    });
    setInterval(() => {
      if (document.visibilityState === "visible") refresh();
    }, 30000);
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible") refresh();
    });
    render();
    refresh();
    return wrap;
  }

  function mount(opts) {
    const o = opts || {};
    const me = state.me;
    const id = me && me.identity;
    document.documentElement.lang = "vi";
    document.body.classList.add("ws");

    const page = el("div", { class: "ws-page" + (o.rail ? " has-rail" : "") });
    const content = o.content || el("div", { class: "ws-content" });
    page.append(content);
    if (o.rail) page.append(o.rail);

    const title = o.title || document.title.split("·")[0].trim();
    document.title = title + " · Gỗ Mộc";
    const hello = el("h1", { class: "ws-title", text: o.greeting || title });
    const bell = notificationBell();
    const avatar = el("button", { class: "ws-avatar", type: "button", "aria-haspopup": "true", "aria-expanded": "false", "aria-label": "Tài khoản" }, initials(me && me.name));
    const menu = el(
      "div",
      { class: "ws-menu", hidden: true, role: "menu" },
      el(
        "div",
        { class: "ws-who" },
        el("strong", { text: (me && me.name) || "Khách" }),
        el("p", { class: "ws-sub", text: id ? (ROLE_LABEL[id.role] || id.role) + " · " + (DEPT_LABEL[id.department] || id.department) + " · " + branchName(id.branch) : "" })
      ),
      el("button", { type: "button", role: "menuitem", text: "Liên kết Telegram", onclick: () => {
        menu.hidden = true;
        avatar.setAttribute("aria-expanded", "false");
        avatar.focus();
        openTelegramLink();
      } }),
      el("a", { href: "/login", role: "menuitem", text: "Đổi tài khoản demo" }),
      el("button", { type: "button", role: "menuitem", onclick: logout, text: "Đăng xuất" })
    );
    avatar.onclick = () => {
      const open = menu.hidden;
      menu.hidden = !open;
      avatar.setAttribute("aria-expanded", String(open));
    };
    document.addEventListener("click", (e) => {
      if (!menu.hidden && !menu.contains(e.target) && e.target !== avatar) {
        menu.hidden = true;
        avatar.setAttribute("aria-expanded", "false");
      }
    });
    const search = el("button", { class: "ws-search", type: "button", onclick: () => palette.open(), "aria-label": "Tìm kiếm và lệnh nhanh" }, icon("search"), "Tìm hoặc hỏi trợ lý…", el("kbd", { text: "Ctrl K" }));

    const main = el(
      "main",
      { class: "ws-main", id: "ws-main", tabindex: "-1" },
      el("header", { class: "ws-topbar" }, hello, search, bell, avatar, menu),
      page
    );

    const sheet = el("div", { class: "ws-sheet", hidden: true, onclick: (e) => e.target === sheet && (sheet.hidden = true) }, navTree(id, true));
    const tabs = el(
      "nav",
      { class: "ws-tabbar", "aria-label": "Điều hướng nhanh" },
      tab("/home", "Tổng quan", "home"),
      tab(firstWork(id), "Việc", "box"),
      el("button", { type: "button", onclick: () => assistant.open() }, icon("spark"), "Trợ lý"),
      canOpen("/approvals") ? tab("/approvals", "Duyệt", "check") : canOpen("/requests") ? tab("/requests", "Yêu cầu", "check") : null,
      el("button", { type: "button", "aria-label": "Mở toàn bộ menu", onclick: () => (sheet.hidden = false) }, icon("menu"), "Thêm")
    );

    const app = el("div", { class: "ws-app" }, el("aside", { class: "ws-sidebar" }, navTree(id)), main);
    // Tiêu đề thẻ trùng tên trang: giữ cho trình đọc màn hình, không hiện hai lần
    const firstHead = content.querySelector("h2");
    if (firstHead && firstHead.textContent.trim() === title) firstHead.classList.add("ws-sr");
    document.body.replaceChildren(el("a", { class: "ws-skip", href: "#ws-main", text: "Bỏ qua đến nội dung" }), app, tabs, sheet);
    assistant.attach();
    syncSidebar();
    const here = app.querySelector('.ws-sidebar [aria-current="page"]');
    if (here) here.scrollIntoView({ block: "nearest" }); // menu dài: mục đang mở luôn nhìn thấy
    loadCounts();
    window.addEventListener("hashchange", () => {
      for (const a of document.querySelectorAll(".ws-item, .ws-tabbar a")) {
        const href = a.getAttribute("href");
        const cur = location.pathname === href.split("#")[0];
        if (cur) a.setAttribute("aria-current", "page");
        else a.removeAttribute("aria-current");
      }
    });
    return { content, main, page };
  }

  function tab(href, label, ic) {
    const a = el("a", { href }, icon(ic), label);
    const cur = location.pathname === href;
    if (cur) a.setAttribute("aria-current", "page");
    return a;
  }

  function firstWork(id) {
    const rk = roleKey(id);
    if (["driver", "warehouse"].includes(rk)) return "/transfers";
    if (["store_lead", "store_lead_wh"].includes(rk)) return "/inventory";
    if (["finance", "finance_lead"].includes(rk)) return "/invoices";
    if (rk === "admin") return "/audit";
    if (rk.startsWith("marketing")) return "/marketing";
    if (rk === "staff" && ["sales", "cs"].includes(id.department)) return "/" + id.department;
    return "/hr";
  }

  function openTelegramLink() {
    const title = el("h2", { id: "telegram-link-title", text: "Liên kết Telegram" });
    const status = el("p", { "aria-live": "polite", text: "Đang kiểm tra liên kết…" });
    const openBot = el("a", { class: "ws-btn", target: "_blank", rel: "noopener noreferrer", hidden: true, text: "Mở bot Telegram" });
    const create = el("button", { class: "ws-btn", type: "button", disabled: true, text: "Tạo liên kết" });
    const check = el("button", { class: "ws-btn is-ghost", type: "button", hidden: true, text: "Kiểm tra lại" });
    const unlink = el("button", { class: "ws-btn is-ghost", type: "button", hidden: true, text: "Gỡ liên kết" });
    const close = el("button", { class: "ws-btn is-ghost", type: "button", text: "Đóng" });
    const dialog = el("dialog", { class: "ws-dialog", "aria-labelledby": title.id },
      title, status, el("div", { class: "ws-actions" }, close, check, create, openBot, unlink));

    async function refresh() {
      try {
        const result = await api("/api/me/telegram");
        unlink.hidden = !result.linked;
        create.hidden = result.linked || !result.available;
        if (result.linked) {
          status.textContent = "Tài khoản Telegram đã liên kết.";
          create.hidden = check.hidden = openBot.hidden = true;
          openBot.removeAttribute("href");
        } else if (result.available) {
          status.textContent = openBot.hidden
            ? "Tạo liên kết để mở bot bằng tài khoản Telegram của bạn."
            : "Mở bot, bấm Start trong Telegram rồi quay lại kiểm tra. Liên kết dùng một lần trong 10 phút.";
          create.disabled = false;
        } else {
          status.textContent = "Quản trị viên cần cấu hình tên bot Telegram trước khi liên kết.";
        }
      } catch (error) {
        status.textContent = error.message;
      }
    }

    create.onclick = async () => {
      create.disabled = true;
      try {
        const { url } = await api("/api/me/telegram/link", { method: "POST" });
        openBot.href = url;
        openBot.hidden = check.hidden = false;
        create.textContent = "Tạo liên kết mới";
        status.textContent = "Mở bot, bấm Start trong Telegram rồi quay lại kiểm tra. Liên kết dùng một lần trong 10 phút.";
        openBot.focus();
      } catch (error) {
        status.textContent = error.message;
      } finally {
        create.disabled = false;
      }
    };
    unlink.onclick = async () => {
      unlink.disabled = true;
      try {
        const confirmed = await confirmDialog({
          title: "Gỡ liên kết Telegram?",
          lines: ["Bot sẽ ngừng nhận diện tài khoản Telegram này là hồ sơ nhân viên hiện tại."],
          ok: "Gỡ liên kết",
        });
        if (!confirmed) return;
        await api("/api/me/telegram", { method: "DELETE" });
        create.textContent = "Tạo liên kết";
        await refresh();
        if (dialog.open && unlink.hidden) {
          status.textContent = "Đã gỡ liên kết Telegram. Bạn có thể liên kết từ hồ sơ nhân viên khác.";
          (create.hidden ? close : create).focus();
        }
      } catch (error) {
        status.textContent = error.message;
      } finally {
        unlink.disabled = false;
      }
    };
    check.onclick = refresh;
    close.onclick = () => dialog.close();
    dialog.addEventListener("close", () => dialog.remove(), { once: true });
    document.body.append(dialog);
    dialog.showModal();
    refresh();
  }

  async function logout() {
    try {
      await api("/api/logout", { method: "POST" });
    } catch (_e) {
      /* vẫn về trang đăng nhập */
    }
    location.href = "/login";
  }

  // ---------------------------------------------------------------- phiếu duyệt (qua trợ lý API, cùng phiên)
  const PENDING = new Set(["pending", "pending_approval", "waiting_approval"]);
  const isExpired = (a) => Boolean(a && (a.status === "expired" || (PENDING.has(a.status) && a.expires_at && Date.parse(a.expires_at) <= Date.now())));
  const isPending = (a) => PENDING.has(a && a.status) && !isExpired(a);

  function paymentApprovalDetails(approval) {
    if (approval.kind !== "payment_request") return [];
    const p = approval.payload || {};
    return [
      ["Số tiền đề nghị", p.amount == null ? null : fmt.money(p.amount)],
      ["Số hoá đơn", p.invoice_no],
      ["Mã PO", p.po_no],
      ["Ngày hoá đơn", p.invoice_date ? fmt.date(p.invoice_date) : null],
      ["Mã số thuế nhà cung cấp", p.supplier_tax_code],
      ["Tiền trước thuế", p.subtotal == null ? null : fmt.money(p.subtotal)],
      ["Tiền thuế VAT", p.vat_amount == null ? null : fmt.money(p.vat_amount)],
      ["Phiếu nhập kho", p.receipt_no],
      ["Kết quả đối chiếu", p.reconciliation_status === "matched" ? "Khớp PO và phiếu nhập" : null],
      ["Lý do", p.reason],
    ].filter(([, value]) => value != null && value !== "");
  }
  const APPROVAL_KIND = { sales_quote: "Chiết khấu báo giá", leave_request: "Nghỉ phép", payment_request: "Đề nghị thanh toán", stock_request: "Yêu cầu chuyển hàng", scheduled_job: "Báo cáo định kỳ", supplier_bank_change: "Đổi tài khoản NCC", employee_request: "Hồ sơ nhân viên mới", marketing_content_plan: "Lịch Marketing" };
  /** Tên phiếu đọc được ngay ai xin gì; phiếu cũ có tiêu đề kỹ thuật được dựng lại từ nội dung. */
  function approvalTitle(a) {
    const p = a.payload || {};
    if (a.kind === "leave_request") return "Nghỉ phép: " + (p.employee_name || a.requested_by_name || a.requested_by || "nhân viên");
    if (a.kind === "sales_quote" && p.customer_name) return "Chiết khấu " + p.discount + "% cho " + p.customer_name;
    return a.title || APPROVAL_KIND[a.kind] || a.approval_id;
  }
  /** Vài con số cần để quyết định, hiện ngay trên thẻ: [nhãn, giá trị, có đáng lưu ý không]. */
  function approvalFacts(a) {
    const p = a.payload || {};
    const days = (v) => (v == null || v === "" ? null : fmt.num(v) + " ngày");
    let facts = [];
    if (a.kind === "leave_request") {
      const range = p.date_from ? fmt.date(p.date_from) + (p.date_to && p.date_to !== p.date_from ? " – " + fmt.date(p.date_to) : "") : null;
      facts = [["Ngày nghỉ", range], ["Số ngày", days(p.requested_days)], p.balance_after != null
        ? ["Phép còn sau khi duyệt", days(p.balance_after), Number(p.balance_after) < 0]
        : ["Phép hiện còn", days(p.balance_before), Number(p.balance_before) < Number(p.requested_days || 0)],
      ["Trợ lý đề xuất", p.recommendation === "recommend_reject" ? "Không nên duyệt" : null, true], ["Lý do", p.reason]];
    } else if (a.kind === "payment_request") {
      facts = paymentApprovalDetails(a).filter(([label]) => ["Số tiền đề nghị", "Số hoá đơn", "Mã PO"].includes(label));
      if (p.supplier_name) facts.push(["Nhà cung cấp", p.supplier_name]);
    } else if (a.kind === "stock_request") {
      facts = [["Chuyển tới", p.branch ? branchName(p.branch) : null], ["Số lượng", p.quantity == null ? null : fmt.num(p.quantity)], ["Mức độ", p.emergency ? "Khẩn, duyệt sau" : null, true]];
    } else if (a.kind === "sales_quote") {
      facts = [["Tổng thanh toán", p.total == null ? null : fmt.money(p.total)], ["Chiết khấu", p.discount == null ? null : p.discount + "%", p.discount > 10], ["Mặt hàng", (p.lines || []).length ? p.lines.length + " loại" : null]];
    }
    return facts.filter(([, v]) => v != null && v !== "");
  }
  function approvalFactList(a) {
    const facts = approvalFacts(a);
    return facts.length ? el("dl", { class: "ws-facts" }, ...facts.map(([k, v, hot]) => el("div", { class: hot ? "is-hot" : "" }, el("dt", { text: k }), el("dd", { text: v })))) : null;
  }
  async function listApprovals(params) {
    const q = new URLSearchParams(params || {}).toString();
    const data = await api("/api/assistant/approvals" + (q ? "?" + q : ""));
    return (data && data.approvals) || [];
  }

  async function loadCounts() {
    if (!state.me) return;
    try {
      const items = await listApprovals();
      const uid = state.me.identity.user_id;
      const n = items.filter((a) => a.approver_user_id === uid && isPending(a)).length;
      state.counts.approvals = n;
      for (const node of document.querySelectorAll('[data-count="approvals"]')) {
        node.textContent = String(n);
        node.hidden = n === 0;
      }
    } catch (_e) {
      /* đếm lỗi thì ẩn huy hiệu */
    }
  }

  // ---------------------------------------------------------------- trợ lý
  const SUGGEST = {
    "/hr": [
      "Cho em nghỉ phép năm thứ Sáu tuần sau để giải quyết việc riêng",
      "Tôi còn bao nhiêu ngày phép?",
      "Xem lịch ca làm việc của tôi tuần này",
      "Nhân viên chính thức có bao nhiêu ngày phép năm?",
    ],
    "/transfers": [
      "Xem danh sách chuyến chuyển hàng hiện có",
      "Xem danh sách chuyến chuyển hàng được giao cho tôi",
      "Tôi còn chuyến chuyển hàng nào cần giao không?",
      "Quy trình nhận hàng tại kho thế nào?",
    ],
    "/inventory": [
      "Kiểm tra tồn kho dưới mức ở quán Q1",
      "Lập yêu cầu chuyển hàng cho hàng dưới mức",
      "Đặt thêm ly giấy rồi báo kế toán chuẩn bị thanh toán",
    ],
    "/invoices": [
      "Đối chiếu hoá đơn vừa tải lên",
      "Xem các khoản công nợ sắp đến hạn",
      "Quy trình duyệt chi trên 20 triệu thế nào?",
    ],
    "/sales": [
      "Doanh thu các quán tuần này",
      "So sánh doanh thu tháng này với tháng trước",
      "Tra cứu khách hàng thân thiết trong CRM",
    ],
    "/cs": [
      "Kiểm tra hộp thư CSKH mới nhất",
      "Khách báo ly cà phê bị nứt ở quán Q1, xử lý thế nào?",
      "Khách đặt sỉ 150 ly cần báo giá và giao hàng",
      "Chính sách đổi trả hoàn tiền thế nào?",
    ],
    "/marketing": [
      "Lên lịch đăng Facebook và Instagram tháng tới",
      "Nhận diện thương hiệu Gỗ Mộc có gì cần lưu ý?",
      "Lịch khuyến mãi hiện hành của công ty là gì?",
    ],
    "/approvals": [
      "Có gì cần tôi duyệt không?",
      "Tóm tắt việc của tôi tuần này",
    ],
    "/jobs": [
      "Gửi báo cáo tồn kho mỗi sáng thứ Hai",
      "Tóm tắt việc của tôi tuần này",
    ],
    "/sop": [
      "Nhân viên chính thức có bao nhiêu ngày phép năm?",
      "Quy trình duyệt chi trên 20 triệu thế nào?",
      "Quy trình nhận hàng tại kho thế nào?",
      "Đổi ca làm việc cần báo trước bao lâu?",
    ],
  };

  const ROLE_SUGGEST = {
    driver: [
      "Xem danh sách chuyến chuyển hàng được giao cho tôi",
      "Tôi còn chuyến chuyển hàng nào cần giao không?",
      "Quy trình nhận hàng tại kho thế nào?",
      "Quy định đi trễ thế nào?",
      "Bạn giúp được gì cho tôi?",
    ],
    admin: [
      "Quy trình duyệt chi trên 20 triệu thế nào?",
      "Nhân viên chính thức có bao nhiêu ngày phép năm?",
      "Quy định bảo mật thông tin công ty thế nào?",
      "Bạn giúp được gì cho tôi?",
    ],
    cs: [
      "Kiểm tra hộp thư CSKH mới nhất",
      "Khách báo ly cà phê bị nứt ở quán Q1, xử lý thế nào?",
      "Khách đặt sỉ 150 ly cần báo giá và giao hàng",
      "Chính sách đổi trả hoàn tiền thế nào?",
    ],
    cs_lead: [
      "Có gì cần tôi duyệt không?",
      "Kiểm tra hộp thư CSKH mới nhất",
      "Khách báo ly cà phê bị nứt ở quán Q1, xử lý thế nào?",
      "Tóm tắt việc của tôi tuần này",
    ],
    hr: [
      "Rà soát bất thường chấm công quán Q1 tuần trước",
      "Xem danh sách nhân viên công ty",
      "Có gì cần tôi duyệt không?",
      "Nhân viên chính thức có bao nhiêu ngày phép năm?",
    ],
    store_lead: [
      "Có gì cần tôi duyệt không?",
      "Tóm tắt việc của tôi tuần này",
      "Kiểm tra tồn kho dưới mức ở quán Q1",
      "Lập yêu cầu chuyển thêm 20 hộp sữa tươi về quán Q1",
      "Đổi ca làm việc cần báo trước bao lâu?",
    ],
    store_lead_wh: [
      "Có gì cần tôi duyệt không?",
      "Kiểm tra tồn kho dưới mức toàn kho",
      "Xem danh sách chuyến chuyển hàng hiện có",
      "Quy trình nhận hàng tại kho thế nào?",
    ],
    warehouse: [
      "Xem danh sách chuyến chuyển hàng hiện có",
      "Kiểm tra tồn kho dưới mức tại kho Gò Vấp",
      "Quy trình nhận hàng tại kho thế nào?",
      "Tôi còn bao nhiêu ngày phép?",
    ],
    finance: [
      "Xem các khoản công nợ sắp đến hạn",
      "Quy trình duyệt chi trên 20 triệu thế nào?",
      "Tra cứu nhà cung cấp sữa tươi",
      "Tôi còn bao nhiêu ngày phép?",
    ],
    finance_lead: [
      "Có gì cần tôi duyệt không?",
      "Xem các khoản công nợ sắp đến hạn",
      "Quy trình duyệt chi trên 20 triệu thế nào?",
      "Tóm tắt việc của tôi tuần này",
    ],
    marketing: [
      "Lên lịch đăng Facebook và Instagram tháng tới",
      "Nhận diện thương hiệu Gỗ Mộc có gì cần lưu ý?",
      "Tôi còn bao nhiêu ngày phép?",
      "Bạn giúp được gì cho tôi?",
    ],
    marketing_lead: [
      "Có gì cần tôi duyệt không?",
      "Lên lịch đăng Facebook và Instagram tháng tới",
      "Nhận diện thương hiệu Gỗ Mộc có gì cần lưu ý?",
      "Tóm tắt việc của tôi tuần này",
    ],
    sales: [
      "Doanh thu các quán tuần này",
      "Tra cứu khách hàng thân thiết trong CRM",
      "Chính sách chiết khấu bán hàng doanh nghiệp thế nào?",
      "Tôi còn bao nhiêu ngày phép?",
    ],
    sales_lead: [
      "Có gì cần tôi duyệt không?",
      "Doanh thu các quán tuần này",
      "Tra cứu khách hàng thân thiết trong CRM",
      "Chính sách chiết khấu bán hàng doanh nghiệp thế nào?",
      "Tóm tắt việc của tôi tuần này",
    ],
    director: [
      "Có gì cần tôi duyệt không?",
      "Tóm tắt việc của tôi tuần này",
      "Doanh thu các quán tuần này và tồn kho dưới mức",
      "Kiểm tra hộp thư CSKH mới nhất",
      "Quy trình duyệt chi trên 20 triệu thế nào?",
    ],
    staff: [
      "Tôi còn bao nhiêu ngày phép?",
      "Cho em nghỉ phép năm thứ Sáu tuần sau để giải quyết việc riêng",
      "Xem lịch ca làm việc của tôi tuần này",
      "Nhân viên chính thức có bao nhiêu ngày phép năm?",
      "Đổi ca làm việc cần báo trước bao lâu?",
    ],
  };

  // Gợi ý chỉ hiện khi người dùng thật sự được làm việc đó (đối chiếu /api/actions).
  const SUGGEST_NEEDS = [
    [/doanh thu/i, "sales.get_sales_summary"], [/tồn kho dưới mức|báo cáo tồn kho/i, "ops.list_below_min"], [/^Gửi báo cáo/i, "scheduler.job.create"],
    [/yêu cầu chuyển|đặt thêm/i, "ops.create_stock_request"], [/danh sách chuyến|chuyến chuyển hàng nào/i, "ops.list_stock_transfers"],
    [/trong CRM/i, "sales.search_customer"], [/hộp thư CSKH/i, "cs.triage_inbox"],
    [/^Khách (báo|đặt)/i, "cs.handle_email"], [/công nợ/i, "finance.list_payables_due"],
    [/tra cứu nhà cung cấp/i, "finance.get_supplier_info"], [/^Đối chiếu/i, "finance.reconcile_invoice"],
    [/kế toán chuẩn bị thanh toán/i, "finance.prepare_payment"], [/chấm công/i, "hr.review_attendance"],
    [/danh sách nhân viên/i, "hr.list_employees"], [/lên lịch đăng/i, "marketing.generate_content_plan"],
    [/^Tôi còn bao nhiêu ngày phép/i, "hr.get_leave_balance"], [/nghỉ phép năm thứ/i, "hr.review_leave"],
    [/lịch ca/i, "hr.get_shift_schedule"], [/cần tôi duyệt/i, "ops.list_approvals"],
  ];
  const canAsk = (text) => (canOpen("/inventory") || !/tồn kho/i.test(text)) && SUGGEST_NEEDS.every(([re, action]) => !re.test(text) || state.askable.has(action));
  const SHOP_LABEL = { q1: "quán Q1", q3: "quán Q3", binh_thanh: "quán Bình Thạnh", phu_nhuan: "quán Phú Nhuận", thu_duc: "quán Thủ Đức", kho_go_vap: "kho Gò Vấp" };

  function suggestionsFor(path, id) {
    const own = id.department === "ops" && SHOP_LABEL[id.branch];
    const approves = canOpen("/approvals");
    const fits = (text) =>
      (id.role === "driver" || !/giao cho tôi|cần giao không/i.test(text)) && (approves || !/cần tôi duyệt/i.test(text));
    return rawSuggestions(path, id).map((text) => (own ? text.replace("quán Q1", own) : text)).filter((text) => canAsk(text) && fits(text));
  }

  function rawSuggestions(path, id) {
    const rk = roleKey(id);
    if (rk === "driver" || rk === "admin") return ROLE_SUGGEST[rk];
    let key = rk;
    if (rk === "staff" && id && (id.department === "cs" || id.department === "sales")) {
      key = id.role === "manager" ? `${id.department}_lead` : id.department;
    }
    const baseList = ROLE_SUGGEST[key] || ROLE_SUGGEST[rk] || ROLE_SUGGEST.staff;
    const roleList =
      id && id.role === "manager" && !baseList.includes("Có gì cần tôi duyệt không?")
        ? ["Có gì cần tôi duyệt không?", ...baseList]
        : baseList;
    const pageList = SUGGEST[path];
    if (!pageList) return roleList;
    return [...new Set([...pageList, ...roleList])].slice(0, 5);
  }

  const AGENT_DEPT_LABEL = { ...DEPT_LABEL, orchestrator: "Điều phối" };
  const agentLabel = (department) => department ? "Agent " + (AGENT_DEPT_LABEL[department] || department) : "Việc";

  /** Dựng câu trả lời của trợ lý thành tiêu đề, đoạn và danh sách; chỉ dùng textContent. */
  // Một bước xử lý: mặc định chỉ hiện tiêu đề (do agent đặt) và trạng thái; bấm mới mở phần chi tiết dạng markdown.
  function stepItem(title, status, detail) {
    const head = [el("span", { class: "ws-step-title", text: title }), status ? badge(status) : null];
    if (!detail || !String(detail).trim()) return el("li", { class: "ws-step" }, el("div", { class: "ws-step-head" }, ...head));
    return el("li", { class: "ws-step" }, el("details", {}, el("summary", { class: "ws-step-head" }, ...head), el("div", { class: "ws-step-detail" }, richText(String(detail)))));
  }

  // Trích dẫn quy định dạng [doc_id §n.m] (UC-02): hiện số thứ tự, bấm vào mở đúng mục trong /sop.
  const CITE_RE = /\[([A-Za-z0-9][A-Za-z0-9-]*) §\s*(\d+(?:\.\d+)*)\]/;
  const citationKey = (doc, section) => doc.toLowerCase() + "/" + String(section).split(".").slice(0, 2).join(".");
  const citationKeys = (text) => [...new Set([...String(text).matchAll(new RegExp(CITE_RE, "g"))].map((m) => citationKey(m[1], m[2])))];
  const policyHref = (doc, section) => "/sop#" + (section ? citationKey(doc, section) : doc.toLowerCase());
  const sectionLabel = (section, title) =>
    title ? (title.startsWith("Điều") ? title : "Mục " + title) : (String(section).includes(".") ? "Mục " : "Điều ") + section;
  const plainText = (md) => String(md).replace(/^\s*\|?[\s:|-]{3,}$/gm, "").replace(/\*\*|`|^>\s?/gm, "").replace(/\s*\|\s*/g, " · ").replace(/(\s·\s?)+(?=\n|$)|^\s·\s/gm, "").replace(/\s+/g, " ").trim();
  let policyCatalog = null;
  function policyTitles() {
    policyCatalog = policyCatalog || api("/api/sop/documents").then((r) => new Map(r.items.map((d) => [d.doc_id, d])), () => { policyCatalog = null; return new Map(); });
    return policyCatalog;
  }
  // Ngoài trang /sop thì mở tab mới để không mất đoạn chat đang xem.
  const citeLink = (key, attrs) => el("a", { href: "/sop#" + key, ...(location.pathname === "/sop" ? {} : { target: "_blank", rel: "noopener" }), ...attrs });

  /** `opts.sources === false`: bỏ danh sách nguồn cuối câu trả lời (trang /sop có thẻ nguồn riêng). */
  function richText(text, opts) {
    const box = el("div", { class: "ws-rich" });
    const cites = citationKeys(text);
    const named = [];
    const name = (key, node, apply) => { named.push([key, node, apply]); return node; };
    const citeNumber = (raw) => {
      const m = CITE_RE.exec(raw);
      const key = citationKey(m[1], m[2]);
      const n = cites.indexOf(key) + 1;
      const label = sectionLabel(key.split("/")[1]);
      return name(key, citeLink(key, { class: "cite-ref", text: n, title: label, "aria-label": "Nguồn " + n + ": " + label }), (node, title) => {
        node.title = title + " · " + label;
        node.setAttribute("aria-label", "Nguồn " + n + ": " + node.title);
      });
    };
    const inline = (line) => line.split(/(\[[A-Za-z0-9][A-Za-z0-9-]* §\s*[\d.]*\d\]|\*\*[^*]+\*\*|\*[^*]+\*|`[^`]+`|\[[^\]]+\]\(https?:\/\/[^\s)]+\))/).map((part, i) => {
      if (i % 2 === 0) return document.createTextNode(part);
      if (CITE_RE.test(part) && part.startsWith("[")) return citeNumber(part);
      if (part.startsWith("**")) return el("strong", {}, ...inline(part.slice(2, -2)));
      if (part.startsWith("*")) return el("em", { text: part.slice(1, -1) });
      if (part.startsWith("`")) return el("code", { text: part.slice(1, -1) });
      const link = /^\[([^\]]+)\]\((.+)\)$/.exec(part);
      return el("a", { href: link[2], text: link[1], rel: "noopener noreferrer", target: "_blank" });
    });
    let list = null;
    let table = [];
    const cells = (row) => row.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
    const flushTable = () => {
      if (!table.length) return;
      const hasSep = table.length > 1 && /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(table[1]);
      const head = hasSep ? cells(table[0]) : null;
      const body = table.slice(hasSep ? 2 : 0).map(cells);
      box.append(el("div", { class: "ws-rich-table" }, el("table", {},
        head ? el("thead", {}, el("tr", {}, ...head.map((c) => el("th", {}, ...inline(c))))) : null,
        el("tbody", {}, ...body.map((r) => el("tr", {}, ...r.map((c) => el("td", {}, ...inline(c)))))))));
      table = [];
    };
    for (const raw of String(text).split("\n")) {
      const line = raw.trimEnd();
      if (/^\s*\|.*\|\s*$/.test(line)) {
        list = null;
        table.push(line);
        continue;
      }
      flushTable();
      const bullet = /^\s*([•\-*]|\d+[.)])\s+(.*)$/.exec(line);
      if (bullet) {
        const ordered = /^\d/.test(bullet[1]);
        const tag = ordered ? "OL" : "UL";
        if (!list || list.tagName !== tag) {
          list = el(tag.toLowerCase(), ordered ? { start: parseInt(bullet[1], 10) } : { class: "ws-rich-list" });
          box.append(list);
        }
        list.append(el("li", {}, ...inline(bullet[2])));
        continue;
      }
      list = null;
      if (!line.trim()) continue;
      const heading = /^#{1,6}\s+(.+)$/.exec(line);
      if (heading) box.append(el("p", { class: "ws-rich-h" }, ...inline(heading[1])));
      else if (line.startsWith("> ")) box.append(el("blockquote", {}, ...inline(line.slice(2))));
      else box.append(el("p", {}, ...inline(line)));
    }
    flushTable();
    if (cites.length && !(opts && opts.sources === false)) {
      box.append(el("div", { class: "cite-list" }, el("span", { class: "cite-list-h", text: "Nguồn" }), el("ol", {}, ...cites.map((key) => {
        const label = sectionLabel(key.split("/")[1]);
        return el("li", {}, name(key, citeLink(key, { text: label }), (node, title) => { node.textContent = title + " · " + label; }));
      }))));
    }
    if (named.length) policyTitles().then((docs) => {
      for (const [key, node, apply] of named) {
        const doc = docs.get(key.split("/")[0]);
        if (doc) apply(node, doc.title);
      }
    });
    return box;
  }

  // `crypto.randomUUID` chỉ có trên HTTPS/localhost; `getRandomValues` chạy được cả khi mở bằng http://<IP>.
  function randomId() {
    return Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, "0")).join("");
  }

  const assistant = {
    drawer: null,
    chat: null,
    input: null,
    historyBox: null,
    historyBtn: null,
    historyOpen: false,
    busy: false,
    threadId: null,
    viewSeq: 0, // tăng mỗi khi khung chat đổi nội dung, để bỏ phản hồi tải đoạn chat đến muộn
    draftSlot: null,
    activeDraft: null,
    storageKey() {
      const uid = (state.me && state.me.identity && state.me.identity.user_id) || "anon";
      return "gm_asst_thread_" + uid;
    },
    saveThread(id) {
      this.threadId = id || null;
      try {
        if (this.threadId) sessionStorage.setItem(this.storageKey(), this.threadId);
        else sessionStorage.removeItem(this.storageKey());
      } catch (_) {}
    },
    welcomeNode() {
      if (state.info && (!state.info.assistant || state.info.assistant_ready === false)) {
        return el("div", { class: "ws-msg bot", text: "Trợ lý tạm thời chưa sẵn sàng. Bạn vẫn tự làm được mọi việc trên các trang." });
      }
      return el("div", { class: "ws-msg bot", text: "Chào " + ((state.me && state.me.name) || "bạn") + ". Tôi làm thay các việc nằm trong quyền của bạn; việc ghi luôn tạo phiếu chờ duyệt." });
    },
    setActiveDraft(draft) {
      this.activeDraft = draft && draft.status !== "created" && draft.status !== "cancelled" ? draft : null;
      if (!this.draftSlot) return;
      this.draftSlot.replaceChildren();
      if (this.activeDraft) {
        this.draftSlot.append(draftCard(this.activeDraft, (d) => this.cancelDraft(d)));
        if (this.chat) this.chat.append(this.draftSlot); // ô nhỏ nằm ngay dưới câu trả lời của agent
      } else this.draftSlot.remove();
    },
    // Còn đang xem đúng bản nháp (cùng hội thoại, cùng draft, cùng revision) đã chụp lúc bấm nút hay không.
    isViewingDraft(meta) {
      return Boolean(
        meta && this.threadId === meta.thread_id && this.activeDraft
          && this.activeDraft.draft_id === meta.draft_id && this.activeDraft.revision === meta.revision
      );
    },
    async cancelDraft(draft) {
      if (!this.threadId || !draft || !draft.draft_id || !draft.revision) return;
      // Chụp ngữ cảnh lúc bấm: phản hồi đến muộn không được tác động lên hội thoại khác.
      const meta = { thread_id: this.threadId, draft_id: draft.draft_id, revision: draft.revision };
      const card = this.draftSlot && this.draftSlot.querySelector(".ws-draft");
      if (card) card.querySelectorAll("button").forEach((button) => { button.disabled = true; });
      try {
        await api("/api/assistant/threads/" + encodeURIComponent(meta.thread_id) + "/draft/cancel", {
          body: { draft_id: meta.draft_id, revision: meta.revision },
        });
        if (this.isViewingDraft(meta)) this.setActiveDraft(null);
        toast("Đã hủy bản nháp.");
      } catch (err) {
        if (card) card.querySelectorAll("button").forEach((button) => { button.disabled = false; });
        toast(err.message, { tone: "bad" });
      }
    },
    resetChat() {
      if (this.busy) return;
      this.viewSeq += 1;
      this.saveThread(null);
      this.setActiveDraft(null);
      this.toggleHistory(false);
      if (this.chat) this.chat.replaceChildren(this.welcomeNode());
      if (this.input) this.input.focus();
    },
    toggleHistory(force) {
      if (!this.historyBox || !this.historyBtn) return;
      this.historyOpen = typeof force === "boolean" ? force : !this.historyOpen;
      this.historyBox.hidden = !this.historyOpen;
      this.historyBtn.setAttribute("aria-expanded", String(this.historyOpen));
      if (this.historyOpen) this.loadHistoryList();
    },
    async loadHistoryList() {
      if (!this.historyBox) return;
      this.historyBox.replaceChildren(el("p", { class: "ws-sub", style: "margin:4px 6px", text: "Đang tải lịch sử hội thoại…" }));
      try {
        const res = await api("/api/assistant/threads");
        const items = (res && res.threads) || [];
        if (!items.length) {
          this.historyBox.replaceChildren(el("p", { class: "ws-sub", style: "margin:4px 6px", text: "Chưa có đoạn chat nào được lưu." }));
          return;
        }
        const list = el("div", { class: "ws-history-list" });
        for (const t of items) {
          const openBtn = el(
            "button",
            {
              class: "ws-history-open",
              type: "button",
              onclick: () => this.openThread(t.thread_id),
            },
            el("strong", { text: t.title || "Đoạn chat" }),
            el("span", { class: "ws-sub", text: (t.turn_count || 0) + " lượt · " + fmt.when(t.updated_at) })
          );
          const delBtn = el(
            "button",
            {
              class: "ws-iconbtn ws-history-del",
              type: "button",
              title: "Xoá đoạn chat này",
              "aria-label": "Xoá đoạn chat " + (t.title || t.thread_id),
              onclick: async (e) => {
                e.stopPropagation();
                try {
                  await api("/api/assistant/threads/" + encodeURIComponent(t.thread_id), { method: "DELETE" });
                  if (this.threadId === t.thread_id) this.resetChat();
                  else this.loadHistoryList();
                } catch (err) {
                  toast(err.message, "bad");
                }
              },
            },
            icon("trash")
          );
          list.append(el("div", { class: "ws-history-item" + (this.threadId === t.thread_id ? " is-active" : "") }, openBtn, delBtn));
        }
        this.historyBox.replaceChildren(
          el("div", { class: "ws-history-head" }, el("strong", { text: "Các đoạn chat gần đây" }), el("button", { class: "ws-iconbtn", type: "button", "aria-label": "Đóng lịch sử", onclick: () => this.toggleHistory(false) }, icon("close"))),
          list
        );
      } catch (err) {
        this.historyBox.replaceChildren(el("p", { class: "ws-sub", style: "margin:4px 6px;color:var(--bad)", text: err.message }));
      }
    },
    // Trả `true` khi đã hiện đoạn chat; `false` nếu người dùng đã chuyển sang nội dung khác trong lúc chờ.
    async openThread(threadId) {
      if (this.busy) return false;
      const seq = ++this.viewSeq;
      const data = await api("/api/assistant/threads/" + encodeURIComponent(threadId));
      if (seq !== this.viewSeq || this.busy) return false;
      this.toggleHistory(false);
      this.saveThread(data.thread_id || threadId);
      const nodes = [this.welcomeNode()];
      for (const turn of data.turns || []) {
        if (turn.user_message) nodes.push(el("div", { class: "ws-msg me", text: turn.user_message }));
        const bot = el("div", { class: "ws-msg bot" });
        this.render(
          bot,
          { ...(turn.meta || {}), answer: turn.assistant_answer, route: turn.route, thread_id: data.thread_id || threadId },
          turn.run_id,
          { skipSaveThread: true, skipDraftSlot: true }
        );
        nodes.push(bot);
      }
      this.chat.replaceChildren(...nodes);
      this.setActiveDraft(data.active_draft || null);
      this.chat.scrollTop = this.chat.scrollHeight;
      if (this.input) this.input.focus();
      return true;
    },
    attach() {
      if (document.body.dataset.noAssistant !== undefined) return;
      if (document.body.dataset.assistantPage === undefined) {
        const fab = el("button", { class: "ws-fab", type: "button", "aria-label": "Mở trợ lý (Ctrl+J)", onclick: () => this.open() }, icon("spark"), el("span", { text: "Trợ lý" }));
        document.body.append(fab);
      }
      document.addEventListener("keydown", (e) => {
        if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "j") {
          e.preventDefault();
          this.drawer && !this.drawer.hidden ? this.close() : this.open();
        }
        if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k") {
          e.preventDefault();
          palette.open();
        }
      });
    },
    build(container, opts) {
      const id = state.me && state.me.identity;
      this.chat = el("div", { class: "ws-chat", "aria-live": "polite" });
      this.input = el("textarea", { id: "ws-asst-input", name: "message", rows: 1, placeholder: "Nhờ trợ lý làm gì?", "aria-label": "Nội dung gửi trợ lý" });
      this.input.addEventListener("keydown", (e) => {
        if (e.key === "Enter" && !e.shiftKey) {
          e.preventDefault();
          form.requestSubmit();
        }
      });
      const form = el("form", {}, this.input, el("button", { class: "ws-btn", type: "submit", "aria-label": "Gửi" }, icon("send")));
      form.addEventListener("submit", (e) => {
        e.preventDefault();
        this.send(this.input.value);
      });
      const chips = el("div", { class: "ws-chips", "aria-label": "Gợi ý câu hỏi nhanh" });
      for (const s of suggestionsFor(location.pathname, id)) {
        chips.append(el("button", { class: "ws-chip", type: "button", onclick: () => { this.input.value = s; this.input.focus(); }, text: s }));
      }
      const newBtn = el(
        "button",
        { class: "ws-btn is-ghost ws-asst-act", type: "button", title: "Tạo đoạn chat mới", "aria-label": "Tạo đoạn chat mới", onclick: () => this.resetChat() },
        icon("plus"),
        el("span", { text: "Mới" })
      );
      this.historyBtn = el(
        "button",
        { class: "ws-btn is-ghost ws-asst-act", type: "button", title: "Lịch sử đoạn chat", "aria-expanded": "false", onclick: () => this.toggleHistory() },
        icon("clock"),
        el("span", { text: "Lịch sử" })
      );
      const headActions = el(
        "div",
        { class: "ws-drawer-actions" },
        newBtn,
        this.historyBtn,
        container ? null : el("button", { class: "ws-iconbtn", type: "button", "aria-label": "Đóng trợ lý", onclick: () => this.close() }, icon("close"))
      );
      const head = el(
        "div",
        { class: "ws-drawer-head" },
        el("div", {}, el("h2", { id: "ws-asst-t", text: "Trợ lý Gỗ Mộc" })),
        headActions
      );
      this.historyOpen = false;
      this.historyBox = el("div", { class: "ws-history-panel", hidden: true, role: "region", "aria-label": "Lịch sử đoạn chat" });
      this.chat.append(this.welcomeNode());
      this.draftSlot = el("div", { class: "ws-active-draft-slot", "aria-live": "polite" });
      const wrap = container || el("section", { class: "ws-drawer", hidden: true, role: "dialog", "aria-modal": "false", "aria-labelledby": "ws-asst-t" });
      wrap.append(head, this.historyBox, this.chat, el("div", { class: "ws-compose" }, chips, form));
      const params = new URLSearchParams(location.search);
      const requestedThread = params.get("thread");
      let savedThread = requestedThread;
      if (!savedThread && !(opts && opts.fresh) && !params.get("q")) {
        try {
          savedThread = sessionStorage.getItem(this.storageKey());
        } catch (_) {
          savedThread = null;
        }
      }
      if (savedThread) {
        this.openThread(savedThread).catch(() => this.saveThread(null));
      }
      return wrap;
    },
    open(text) {
      if (document.body.dataset.assistantPage !== undefined) {
        this.input && this.input.focus();
        return;
      }
      if (!this.drawer) {
        this.drawer = this.build(null, { fresh: Boolean(text) });
        document.body.append(this.drawer);
        this.drawer.addEventListener("keydown", (e) => e.key === "Escape" && this.close());
      }
      this.opener = document.activeElement;
      this.drawer.hidden = false;
      if (text) this.input.value = text;
      this.input.focus();
    },
    close() {
      if (this.drawer) this.drawer.hidden = true;
      if (this.opener && this.opener.focus) this.opener.focus();
    },
    async send(text) {
      const msg = String(text || "").trim();
      if (!msg || this.busy) return;
      if (!this.threadId) this.saveThread("chat_" + randomId());
      this.viewSeq += 1;
      this.busy = true;
      this.input.value = "";
      this.chat.append(el("div", { class: "ws-msg me", text: msg }));
      const bot = el("div", { class: "ws-msg bot" }, el("span", { text: "Đang xử lý…" }));
      const steps = el("ul", { class: "ws-steps" });
      const trace = this.traceBox(steps, true);
      bot.append(trace);
      this.chat.append(bot);
      this.chat.scrollTop = this.chat.scrollHeight;
      try {
        const payload = { message: msg, inputs: { thread_id: this.threadId } };
        const created = await api("/api/assistant/runs", { body: payload });
        await this.stream(created.run_id, bot, steps, trace);
      } catch (err) {
        bot.className = "ws-msg bot t-bad";
        bot.replaceChildren(el("span", { text: err.message }));
      } finally {
        this.busy = false;
        loadCounts();
      }
    },
    // Khung nhỏ có cuộn riêng cho các bước xử lý; mở sẵn khi đang chạy, thu gọn khi đã xong.
    traceBox(ul, open) {
      const sum = el("summary", { text: "Các bước xử lý" });
      const det = el("details", { class: "ws-trace" }, sum, ul);
      det.open = Boolean(open);
      const refresh = () => { sum.textContent = "Các bước xử lý (" + ul.children.length + ")"; };
      refresh();
      det.refresh = refresh;
      return det;
    },
    stream(runId, bot, steps, trace) {
      return new Promise((resolve) => {
        const es = new EventSource("/api/assistant/runs/" + encodeURIComponent(runId) + "/events");
        const onStep = (m) => {
          const d = (JSON.parse(m.data) || {}).data || {};
          const out = d.output && typeof d.output === "object" ? d.output : {};
          const title = d.title || out.title || (d.department ? agentLabel(d.department) + " · " + (d.action || "đang xử lý") : d.node || d.tool || d.name);
          const detail = d.summary || out.summary || "";
          const internal = !d.progress && !d.department && !d.title && !out.title;
          if (title && !internal) {
            const item = stepItem(String(title), d.status || out.status, detail);
            if (d.progress) item.dataset.key = d.progress;
            // Cùng một bước (đang chạy rồi xong) thì cập nhật tại chỗ.
            const old = d.progress && [...steps.children].find((li) => li.dataset.key === d.progress);
            if (old) old.replaceWith(item);
            else steps.append(item);
            if (trace) trace.refresh();
            steps.scrollTop = steps.scrollHeight;
          }
          this.chat.scrollTop = this.chat.scrollHeight;
        };
        es.addEventListener("step", onStep);
        es.addEventListener("progress", onStep);
        es.addEventListener("run_finished", (m) => {
          es.close();
          const live = [...steps.children].filter((li) => li.dataset.key);
          this.render(bot, ((JSON.parse(m.data) || {}).data) || {}, runId, { live });
          resolve();
        });
        es.addEventListener("run_failed", (m) => {
          es.close();
          const d = ((JSON.parse(m.data) || {}).data) || {};
          bot.className = "ws-msg bot t-bad";
          bot.replaceChildren(el("span", { text: messageFor(0, d.error && d.error.code, d.error && d.error.message) }));
          resolve();
        });
        es.onerror = () => {
          es.close();
          bot.className = "ws-msg bot t-bad";
          bot.replaceChildren(el("span", { text: ERR.network }));
          resolve();
        };
      });
    },
    render(bot, r, runId, opts) {
      const answer = r.answer || (r.handoff && r.handoff.question) || "Đã xử lý xong.";
      const results = r.results && typeof r.results === "object" ? Object.values(r.results) : [];
      // Câu trả lời là của agent; việc bị từ chối hay lỗi thì mở sẵn khung bước để thấy trạng thái thật.
      const failed = results.some((s) => s && s.status === "failed");
      bot.replaceChildren();
      bot.append(richText(answer));
      const live = (opts && opts.live) || [];
      if (results.length || live.length) {
        const ul = el("ul", { class: "ws-steps" }, ...live);
        const drafts = [];
        for (const s of results) {
          const st = s && s.error && s.error.code === "policy_denied" ? "denied" : (s && s.status) || "done";
          ul.append(stepItem(s.title || agentLabel(s.department), st, s.summary));
        }
        bot.append(this.traceBox(ul, failed));
      }
      const resultDraft = results.find((s) => s && s.status === "needs_confirmation" && s.output && s.output.draft);
      if (!(opts && opts.skipDraftSlot)) {
        if (Object.prototype.hasOwnProperty.call(r, "active_draft")) this.setActiveDraft(r.active_draft);
        else if (resultDraft) this.setActiveDraft(resultDraft.output.draft);
      }
      const ids = new Set([r.approval_id, ...results.map((s) => s && s.approval_id), ...(r.pending_approvals || []).map((p) => (typeof p === "string" ? p : p && p.approval_id))].filter(Boolean));
      const acts = el("div", { class: "ws-acts" });
      for (const s of results) {
        if (s?.department === "marketing" && /^mkt_[0-9a-f]{32}$/.test(s.output?.plan_id || "")) {
          acts.append(el("a", { class: "ws-btn is-ghost", href: "/marketing?plan=" + s.output.plan_id, text: "Xem bản nháp lịch" }));
        }
      }
      const sr = r.schedule_result && typeof r.schedule_result === "object" ? r.schedule_result : null;
      if (sr && sr.outcome === "needs_confirmation" && sr.confirmation_id) {
        const cid = sr.confirmation_id;
        const okBtn = el("button", { class: "ws-btn", type: "button", text: "Xác nhận lưu lịch" });
        const noBtn = el("button", { class: "ws-btn is-ghost", type: "button", text: "Huỷ" });
        const handleConfirm = async (accept) => {
          okBtn.disabled = true;
          noBtn.disabled = true;
          const reply = el("div", { class: "ws-msg bot" }, el("span", { text: accept ? "Đang lưu lịch…" : "Đang huỷ…" }));
          this.chat.append(reply);
          this.chat.scrollTop = this.chat.scrollHeight;
          try {
            const res = await api("/api/jobs/confirm", { body: { confirmation_id: cid, accept } });
            reply.replaceChildren(el("span", { text: (res && res.message) || (accept ? "Đã lưu lịch báo cáo." : "Đã huỷ, không lưu lịch này.") }));
            const nextActs = el("div", { class: "ws-acts" });
            if (accept && res && (res.outcome === "saved" || res.outcome === "pending_approval")) {
              if (canOpen("/jobs")) nextActs.append(el("a", { class: "ws-btn is-ghost", href: "/jobs", text: "Mở Báo cáo định kỳ" }));
            }
            if (res && res.approval_id && approvalHref()) {
              nextActs.append(el("a", { class: "ws-btn is-ghost", href: approvalHref(res.approval_id), "data-approval": res.approval_id, text: "Xem phiếu duyệt " + res.approval_id }));
            }
            if (nextActs.childNodes.length) reply.append(nextActs);
            loadCounts();
          } catch (err) {
            reply.className = "ws-msg bot t-bad";
            reply.replaceChildren(el("span", { text: err.message }));
            okBtn.disabled = false;
            noBtn.disabled = false;
          }
          this.chat.scrollTop = this.chat.scrollHeight;
        };
        okBtn.onclick = () => handleConfirm(true);
        noBtn.onclick = () => handleConfirm(false);
        acts.append(okBtn, noBtn);
      }
      if (!(opts && opts.skipSaveThread)) {
        const nextThread = r.thread_id || this.threadId || runId || null;
        this.saveThread(nextThread);
      }
      if (approvalHref()) for (const aid of ids) acts.append(el("a", { class: "ws-btn is-ghost", href: approvalHref(aid), "data-approval": aid, text: "Xem phiếu duyệt " + aid }));
      if (runId && canOpen("/audit")) acts.append(el("a", { class: "ws-btn is-ghost", href: "/audit?run_id=" + encodeURIComponent(runId), text: "Xem trace" }));
      if (acts.childNodes.length) bot.append(acts);
      this.chat.scrollTop = this.chat.scrollHeight;
    },
  };

  // ---------------------------------------------------------------- ô xác nhận Tạo / Chỉnh sửa cho việc ghi của trợ lý
  const BRANCH_OPTS = [["q1", "Quán Quận 1"], ["q3", "Quán Quận 3"], ["binh_thanh", "Quán Bình Thạnh"], ["phu_nhuan", "Quán Phú Nhuận"], ["thu_duc", "Quán Thủ Đức"], ["kho_go_vap", "Kho Gò Vấp"], ["hq", "Văn phòng"]];
  const DRAFT_FIELDS = {
    "ops.create_stock_request": [["sku", "Mặt hàng", "text"], ["qty", "Số lượng", "number"], ["branch", "Chi nhánh nhận hàng", BRANCH_OPTS]],
    "hr.review_leave": [
      ["reason", "Lý do", "textarea"],
      ["date_from", "Ngày bắt đầu", "date"],
      ["date_to", "Ngày kết thúc", "date"],
      ["leave_type", "Loại phép", [["annual", "Phép năm"], ["unpaid", "Nghỉ không lương"]]],
      ["session", "Buổi nghỉ", [["full_day", "Cả ngày"], ["morning", "Buổi sáng"], ["afternoon", "Buổi chiều"]]],
    ],
    "hr.create_employee": [
      ["name", "Họ và tên", "text"],
      ["department", "Phòng ban", [["ops", "Vận hành"], ["sales", "Bán hàng"], ["hr", "Nhân sự"], ["finance", "Kế toán"], ["marketing", "Marketing"], ["cs", "Chăm sóc khách hàng"]]],
      ["role", "Vai trò", [["staff", "Nhân viên"], ["manager", "Quản lý"], ["driver", "Tài xế"]]],
      ["branch", "Nơi làm việc", BRANCH_OPTS],
      ["joined_date", "Ngày vào làm", "date"],
      ["manager_id", "Mã quản lý trực tiếp", "text", true],
    ],
    "finance.prepare_payment": [["supplier_id", "Mã số thuế nhà cung cấp", "text"], ["amount", "Số tiền (₫)", "number"], ["ref", "Số PO", "text", true], ["reason", "Lý do thanh toán", "textarea"]],
  };
  let draftSeq = 0;

  function draftCard(draft, onCancel) {
    // Ô có danh sách từ server (ví dụ mặt hàng) luôn là ô chọn, để không gửi được mã không có thật.
    const serverOptions = draft.options || {};
    const fields = (DRAFT_FIELDS[draft.action] || []).map((f) => (Array.isArray(serverOptions[f[0]])
      ? [f[0], f[1], serverOptions[f[0]].map((o) => [o.value, o.label]), f[3]] : f));
    const values = { ...(draft.inputs || {}) };
    const missing = new Set(draft.missing || []);
    const box = el("div", { class: "ws-draft", role: "group", "aria-label": draft.title });
    const route = draft.action === "ops.create_stock_request" ? el("p") : null;
    if (route) box.append(route);
    // Dòng tóm tắt khi thẻ đang thu gọn: người bấm Tạo phải thấy mình đang gửi gì.
    const summary = el("p", { class: "ws-draft-summary" });
    const view = el("dl", { class: "ws-kv" });
    const form = el("form", { class: "ws-form", novalidate: true, hidden: true });
    const body = el("div", { class: "ws-draft-body", hidden: true }, view, form);
    let expanded = false;
    let editing = false;
    const toggle = el("button", { class: "ws-draft-toggle", type: "button", "aria-expanded": "false" });
    const syncBody = () => {
      body.hidden = !(expanded || editing);
      summary.hidden = !body.hidden;
      toggle.setAttribute("aria-expanded", String(!body.hidden));
    };
    toggle.onclick = () => { expanded = !expanded; syncBody(); };
    const status = el("p", { class: "ws-sub", "aria-live": "polite" });
    const create = el("button", { class: "ws-btn", type: "button", text: "Tạo" });
    const edit = el("button", { class: "ws-btn is-ghost", type: "button", text: "Chỉnh sửa", "aria-expanded": "false" });
    const inputs = {};
    const seq = ++draftSeq;
    const show = (f, v) => {
      if (Array.isArray(f[2])) return (f[2].find((o) => o[0] === v) || [v, v])[1] || "—";
      if (f[0] === "amount" && v) return fmt.money(v);
      if (f[2] === "date" && v) return fmt.date(v);
      return v == null || v === "" ? "—" : String(v);
    };
    const shown = (f) => (missing.has(f[0]) ? "Còn thiếu" : show(f, values[f[0]]));
    const paintView = () => {
      view.replaceChildren(...fields.map((f) => el("div", {}, el("dt", { text: f[1] }), el("dd", { class: missing.has(f[0]) ? "t-bad" : null, text: shown(f) }))));
      // Nơi nhận đã nằm ở dòng tuyến đường, không lặp lại trong tóm tắt.
      summary.textContent = fields.filter((f) => !(route && f[0] === "branch") && shown(f) !== "—").map((f) => f[1] + ": " + shown(f)).join(" · ");
      if (route) route.textContent = "Từ: Kho Gò Vấp → Đến: " + ((BRANCH_OPTS.find((x) => x[0] === values.branch) || [])[1] || values.branch || "chưa chọn chi nhánh");
    };
    for (const f of fields) {
      const id = "d" + seq + "-" + f[0];
      let input;
      if (Array.isArray(f[2])) input = el("select", { id }, el("option", { value: "", text: "Chọn…" }), ...f[2].map(([v, t]) => el("option", { value: v, text: t, selected: values[f[0]] === v })));
      else if (f[2] === "textarea") input = el("textarea", { id, text: values[f[0]] || "" });
      else input = el("input", { id, type: f[2], value: values[f[0]] ?? "", min: f[2] === "number" ? "1" : null, autocomplete: "off" });
      if (missing.has(f[0])) input.setAttribute("aria-invalid", "true");
      inputs[f[0]] = input;
      form.append(el("div", { class: "ws-field" }, el("label", { for: id, text: f[1] + (f[3] ? " (tuỳ chọn)" : "") }), input));
      const near = (serverOptions[f[0]] || []).filter((o) => o.suggested).slice(0, 4);
      if (missing.has(f[0]) && near.length) {
        form.append(el("div", { class: "ws-actions", role: "group", "aria-label": "Gợi ý " + f[1].toLowerCase() },
          ...near.map((o) => el("button", { class: "ws-btn is-ghost", type: "button", text: o.label,
            onclick: () => { input.value = o.value; input.removeAttribute("aria-invalid"); } }))));
      }
    }
    const setEditing = (on) => {
      editing = on;
      form.hidden = !on;
      view.hidden = on;
      syncBody();
      edit.textContent = on ? "Xong" : "Chỉnh sửa";
      edit.setAttribute("aria-expanded", String(on));
      if (on) (form.querySelector('[aria-invalid="true"]') || form.querySelector("input,select,textarea")).focus();
    };
    const collect = () => {
      missing.clear();
      for (const f of fields) {
        const v = inputs[f[0]].value.trim();
        values[f[0]] = f[2] === "number" && v ? Number(v) : v;
        const bad = !f[3] && (v === "" || (f[2] === "number" && !(Number(v) > 0)));
        if (bad) inputs[f[0]].setAttribute("aria-invalid", "true");
        else inputs[f[0]].removeAttribute("aria-invalid");
        if (bad) missing.add(f[0]);
      }
      paintView();
      return missing.size === 0;
    };
    edit.onclick = () => { if (!form.hidden) collect(); setEditing(form.hidden); };
    form.onsubmit = (ev) => { ev.preventDefault(); create.click(); };
    create.onclick = async () => {
      if (!form.hidden || missing.size) {
        if (!collect()) { setEditing(true); status.textContent = "Điền đủ các mục còn thiếu rồi bấm Tạo."; return; }
      }
      create.setAttribute("aria-busy", "true");
      create.disabled = edit.disabled = true;
      if (onCancel) box.querySelectorAll(".ws-actions button").forEach((button) => { button.disabled = true; });
      status.textContent = "";
      const body = Object.fromEntries(Object.entries(values).filter(([, v]) => v !== "" && v != null));
      // Chụp hội thoại, draft và revision ngay lúc bấm; chỉ cập nhật giao diện chung nếu người dùng vẫn đang xem đúng bản nháp đó.
      const draftMeta = draft.draft_id && draft.revision != null
        ? { draft_id: draft.draft_id, thread_id: assistant.threadId, revision: draft.revision }
        : null;
      const stillViewing = () => !draftMeta || assistant.isViewingDraft(draftMeta);
      try {
        const r = await action(draft.action, body, draftMeta);
        const viewing = stillViewing(); // kiểm một lần: setActiveDraft(null) bên dưới làm phép kiểm này luôn sai
        if (r.status === "failed") throw new ApiError(0, r.error && r.error.code, r.message || r.summary, r.field, r.outcome);
        setEditing(false);
        if (draftMeta && viewing) assistant.setActiveDraft(null);
        create.remove();
        edit.remove();
        box.classList.add("is-done");
        tag.className = "ws-badge " + (r.approval_id ? "t-warn" : "t-ok");
        tag.textContent = r.approval_id ? "Chờ duyệt" : "Đã tạo";
        tag.hidden = false;
        status.replaceChildren(el("span", { text: r.summary + " " }));
        if (r.approval_id && approvalHref()) {
          const detailLabel = draft.action === "hr.review_leave" ? "Mở chi tiết đơn nghỉ phép" : "Mở chi tiết phiếu duyệt";
          const notice = el("div", { class: "ws-msg bot" }, richText(r.summary));
          notice.append(el("p", { class: "ws-acts" }, el("a", { class: "ws-btn is-ghost", href: approvalHref(r.approval_id), text: detailLabel })));
          if (viewing) {
            assistant.chat.append(notice);
            assistant.chat.scrollTop = assistant.chat.scrollHeight;
          }
        }
        loadCounts();
      } catch (e) {
        status.textContent = e.message;
        // Máy chủ đã đổi phiên bản bản nháp (xung đột 409 hoặc gửi lỗi rồi mở lại): tải lại đoạn chat để thẻ
        // dùng phiên bản mới. Lỗi 409 không có lượt chat nào được lưu nên thêm thông báo sau khi tải lại.
        const serverChanged = e.status === 409 || (e.status === 0 && e.code !== "network" && e.outcome !== "unknown");
        if (serverChanged && draft.draft_id && assistant.threadId && stillViewing()) {
          assistant.openThread(assistant.threadId).then((applied) => {
            if (!applied || e.status !== 409) return;
            assistant.chat.append(el("div", { class: "ws-msg bot" }, richText(e.message)));
            assistant.chat.scrollTop = assistant.chat.scrollHeight;
          }).catch(() => {});
        }
        if (e.outcome === "unknown") {
          // Chưa rõ phiếu đã được ghi hay chưa: giữ thẻ để hiện thông báo nhưng khóa mọi nút, không cho gửi lại.
          box.querySelectorAll(".ws-actions button").forEach((button) => { button.hidden = true; });
          status.textContent = e.message + " Hãy kiểm tra mục Phê duyệt trước khi gửi lại.";
          return;
        }
        create.disabled = edit.disabled = false;
        if (onCancel) box.querySelectorAll(".ws-actions button").forEach((button) => { button.disabled = false; });
        create.removeAttribute("aria-busy");
      }
    };
    paintView();
    const tag = el("span", { class: "ws-badge t-info", text: "Bản nháp" });
    const cancel = onCancel && draft.draft_id
      ? el("button", { class: "ws-btn is-ghost", type: "button", text: "Hủy bản nháp" })
      : null;
    if (cancel) cancel.onclick = () => onCancel(draft);
    toggle.append(el("strong", { text: draft.title }), tag, el("span", { class: "ws-draft-chev", "aria-hidden": "true", text: "▾" }));
    box.append(toggle, summary, body, el("div", { class: "ws-actions" }, create, edit, cancel), status);
    if (missing.size) setTimeout(() => setEditing(true), 0);
    return box;
  }

  // ---------------------------------------------------------------- bảng lệnh Ctrl+K
  const palette = {
    open() {
      const id = state.me && state.me.identity;
      const entries = [];
      for (const g of navFor()) for (const i of g.items) entries.push({ label: "Mở: " + i.label, go: () => (location.href = i.href) });
      const quick = [
        { label: "Gửi đơn nghỉ phép", href: "/hr", need: "/hr" },
        { label: "Tạo yêu cầu chuyển hàng", href: "/inventory#new", need: "/inventory", action: "ops.create_stock_request" },
        { label: "Đối chiếu hoá đơn", href: "/invoices", need: "/invoices" },
      ];
      const allowed = new Set(entries.map((e) => e.label.slice(5)));
      for (const q of quick) {
        const ok = canOpen(q.need) && (!q.action || can(q.action));
        if (ok) entries.push({ label: q.label, go: () => (location.href = q.href) });
      }
      void allowed;
      const input = el("input", { type: "search", placeholder: "Gõ để tìm trang, lệnh hoặc hỏi trợ lý", "aria-label": "Tìm kiếm" });
      const list = el("ul", { role: "listbox" });
      const dlg = el("dialog", { class: "ws-dialog ws-palette", "aria-label": "Tìm kiếm và lệnh nhanh" }, el("div", { class: "ws-field" }, input), list);
      let sel = 0;
      let remote = []; // kết quả /api/search của lần gõ mới nhất
      let seq = 0; // số thứ tự lần gõ; phản hồi của lần gõ cũ bị bỏ
      let timer = null;
      const draw = () => {
        const q = input.value.trim().toLowerCase();
        const shown = entries.filter((e) => !q || e.label.toLowerCase().includes(q));
        shown.push(...remote);
        if (q) shown.push({ label: "Hỏi trợ lý: " + input.value.trim(), go: () => assistant.open(input.value.trim()) });
        sel = Math.min(sel, Math.max(shown.length - 1, 0));
        const rows = [];
        let lastGroup = null;
        shown.forEach((e, i) => {
          if (e.group && e.group !== lastGroup) rows.push(el("li", { class: "ws-palette-group", role: "presentation", style: "font-size:12px;padding:8px 8px 2px;opacity:.7", text: e.group }));
          lastGroup = e.group || null;
          rows.push(el("li", {}, el("button", { type: "button", role: "option", "aria-selected": String(i === sel), onclick: () => { close(); e.go(); } },
            el("span", { text: e.label }), e.sub ? el("span", { class: "ws-sub", text: " · " + e.sub }) : null)));
        });
        list.replaceChildren(...rows);
        list._shown = shown;
      };
      async function remoteSearch(q, mine) {
        try {
          const data = await api("/api/search?q=" + encodeURIComponent(q), { allow401: true });
          if (mine !== seq) return; // đã gõ tiếp hoặc đã đóng: bỏ kết quả cũ
          remote = [];
          for (const g of (data && data.groups) || []) {
            for (const it of g.items) remote.push({ group: g.label, label: it.title, sub: it.sub, go: () => (location.href = it.href) });
          }
          draw();
        } catch (_e) {
          /* tìm kiếm lỗi thì chỉ còn trang và lệnh */
        }
      }
      const close = () => {
        seq++;
        clearTimeout(timer);
        dlg.close();
        dlg.remove();
      };
      input.addEventListener("input", () => {
        sel = 0;
        remote = [];
        const mine = ++seq;
        clearTimeout(timer);
        const q = input.value.trim();
        if (q.length >= 2) timer = setTimeout(() => remoteSearch(q, mine), 250);
        draw();
      });
      input.addEventListener("keydown", (e) => {
        const shown = list._shown || [];
        if (e.key === "ArrowDown") sel = Math.min(sel + 1, shown.length - 1);
        else if (e.key === "ArrowUp") sel = Math.max(sel - 1, 0);
        else if (e.key === "Enter" && shown[sel]) {
          e.preventDefault();
          close();
          shown[sel].go();
          return;
        } else return;
        e.preventDefault();
        draw();
      });
      dlg.addEventListener("close", () => {
        seq++;
        dlg.remove();
      });
      document.body.append(dlg);
      draw();
      dlg.showModal();
      input.focus();
    },
  };

  // ---------------------------------------------------------------- ngày nghiệp vụ (giờ Việt Nam)
  // Ngày nghiệp vụ tính theo Asia/Ho_Chi_Minh, không theo UTC của toISOString() hay múi giờ máy người dùng.
  const VN_DAY = new Intl.DateTimeFormat("en-CA", { timeZone: "Asia/Ho_Chi_Minh", year: "numeric", month: "2-digit", day: "2-digit" });
  function vnDate(v) {
    if (typeof v === "string" && !/(Z|[+-]\d{2}:?\d{2})$/i.test(v.trim())) {
      const m = /^(\d{4}-\d{2}-\d{2})/.exec(v.trim()); // chuỗi không có múi giờ: đã là giờ Việt Nam
      if (m) return m[1];
    }
    const d = v instanceof Date ? v : new Date(v);
    return Number.isNaN(d.getTime()) ? "" : VN_DAY.format(d);
  }
  // Ngày nghiệp vụ theo server (`/api/me`.today): trùng ngày thật khi chạy demo, trùng mốc dữ liệu khi ghim OPSAGENT_TODAY.
  let dayOffset = 0;
  const vnToday = () => vnShift(vnDate(new Date()), dayOffset);
  function syncToday(day) {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(day || "")) return;
    dayOffset = Math.round((Date.parse(day) - Date.parse(vnDate(new Date()))) / 864e5);
  }
  // Cộng/trừ ngày trên chuỗi yyyy-mm-dd (tính ở UTC nên không lệch ngày); weekday: 0 = Chủ nhật.
  function vnShift(day, n) {
    const [y, m, d] = day.split("-").map(Number);
    const t = new Date(Date.UTC(y, m - 1, d + n));
    return t.toISOString().slice(0, 10);
  }
  const vnWeekday = (day) => { const [y, m, d] = day.split("-").map(Number); return new Date(Date.UTC(y, m - 1, d)).getUTCDay(); };

  // ---------------------------------------------------------------- lịch & biểu đồ
  function miniCalendar(marks, opts) {
    const onSelect = opts && opts.onSelect;
    let selected = null;
    const todayKey = vnToday();
    const [ty, tm, td] = todayKey.split("-").map(Number);
    let y = ty;
    let m = tm - 1;
    const box = el("div");
    const draw = () => {
      const first = new Date(y, m, 1);
      const start = (first.getDay() + 6) % 7; // tuần bắt đầu thứ Hai
      const days = new Date(y, m + 1, 0).getDate();
      const grid = el("div", { class: "ws-cal", role: "grid", "aria-label": "Lịch tháng " + (m + 1) + "/" + y });
      for (const d of ["T2", "T3", "T4", "T5", "T6", "T7", "CN"]) grid.append(el("div", { class: "dow", text: d }));
      const prevDays = new Date(y, m, 0).getDate();
      for (let i = 0; i < start; i++) grid.append(el("div", { class: "d out", text: prevDays - start + 1 + i }));
      for (let d = 1; d <= days; d++) {
        const key = y + "-" + String(m + 1).padStart(2, "0") + "-" + String(d).padStart(2, "0");
        const today = key === todayKey;
        const future = key > todayKey; // so chuỗi yyyy-mm-dd cùng độ dài nên so thứ tự được
        const cell = el(onSelect && !future ? "button" : "div", {
          class: "d" + (today ? " today" : "") + (selected === key ? " sel" : "") + (onSelect && !future ? " pick" : ""),
          text: d,
          "aria-current": today ? "date" : null,
        });
        if (onSelect && !future) {
          cell.type = "button";
          cell.setAttribute("aria-pressed", String(selected === key));
          cell.setAttribute("aria-label", "Xem số liệu ngày " + d + "/" + (m + 1) + "/" + y);
          cell.onclick = () => {
            selected = selected === key ? null : key; // bấm lại ngày đang chọn để bỏ chọn
            draw();
            onSelect(selected);
          };
        }
        if (marks && marks[key]) {
          cell.title = marks[key];
          cell.style.boxShadow = "inset 0 -3px 0 #c99a4a";
        }
        grid.append(cell);
      }
      const head = el(
        "div",
        { class: "ws-cal-head" },
        el("button", { class: "ws-iconbtn", type: "button", "aria-label": "Tháng trước", onclick: () => { m--; if (m < 0) { m = 11; y--; } draw(); } }, "‹"),
        el("span", { text: "Tháng " + (m + 1) + ", " + y }),
        el("button", { class: "ws-iconbtn", type: "button", "aria-label": "Tháng sau", onclick: () => { m++; if (m > 11) { m = 0; y++; } draw(); } }, "›")
      );
      box.replaceChildren(head, grid);
    };
    draw();
    box.clearSelection = () => {
      selected = null;
      draw();
    };
    return box;
  }

  function barChart(points, opts) {
    const o = opts || {};
    const ns = "http://www.w3.org/2000/svg";
    const W = window.innerWidth < 640 ? 340 : 640; // chữ trên trục giữ cỡ gần 12px ở cả hai màn hình
    const H = window.innerWidth < 640 ? 200 : 260;
    const pad = { l: 40, r: 10, t: 16, b: 28 };
    // Trục chia 4 khoảng tròn số (1, 2, 2,5 hoặc 5 × 10ⁿ), không ra mốc lẻ như 3-5-8-11
    const top = Math.max(1, ...points.map((p) => p.value));
    const raw = top / 4;
    const unit = 10 ** Math.floor(Math.log10(raw));
    let tick = [1, 2, 2.5, 5, 10].map((k) => k * unit).find((k) => k >= raw - 1e-9);
    if (points.every((p) => Number.isInteger(p.value)) && top < 1000) tick = Math.max(1, Math.ceil(tick));
    const max = tick * 4;
    const svg = document.createElementNS(ns, "svg");
    svg.setAttribute("viewBox", `0 0 ${W} ${H}`);
    svg.setAttribute("role", "img");
    const t = document.createElementNS(ns, "title");
    t.textContent = o.title || "Biểu đồ";
    svg.append(t);
    for (let i = 0; i <= 4; i++) {
      const yy = pad.t + ((H - pad.t - pad.b) * i) / 4;
      const line = document.createElementNS(ns, "line");
      line.setAttribute("x1", pad.l);
      line.setAttribute("x2", W - pad.r);
      line.setAttribute("y1", yy);
      line.setAttribute("y2", yy);
      line.setAttribute("class", "grid");
      svg.append(line);
      const lab = document.createElementNS(ns, "text");
      lab.setAttribute("x", 0);
      lab.setAttribute("y", yy + 4);
      lab.textContent = o.axis ? o.axis(max * (1 - i / 4)) : fmt.num(max * (1 - i / 4));
      svg.append(lab);
    }
    const step = (W - pad.l - pad.r) / Math.max(points.length, 1);
    const bw = Math.min(44, step * 0.55);
    const hi = points.reduce((b, p, i) => (p.value > points[b].value ? i : b), 0);
    points.forEach((p, i) => {
      const h = ((H - pad.t - pad.b) * p.value) / max;
      const x = pad.l + step * i + step / 2 - bw / 2;
      const r = document.createElementNS(ns, "rect");
      r.setAttribute("x", x);
      r.setAttribute("y", H - pad.b - h);
      r.setAttribute("width", bw);
      r.setAttribute("height", Math.max(h, 1));
      r.setAttribute("rx", 6);
      r.setAttribute("class", "bar" + (i === hi ? " is-hi" : ""));
      const tt = document.createElementNS(ns, "title");
      tt.textContent = p.label + ": " + (o.fmt ? o.fmt(p.value) : p.value);
      r.append(tt);
      svg.append(r);
      const lab = document.createElementNS(ns, "text");
      lab.setAttribute("x", x + bw / 2);
      lab.setAttribute("y", H - 8);
      lab.setAttribute("text-anchor", "middle");
      lab.textContent = p.label;
      svg.append(lab);
    });
    const table = el(
      "table",
      { class: "ws-sr" },
      el("caption", { text: o.title || "Dữ liệu biểu đồ" }),
      el("tbody", {}, ...points.map((p) => el("tr", {}, el("th", { text: p.label }), el("td", { text: o.fmt ? o.fmt(p.value) : p.value }))))
    );
    return el("div", { class: "ws-chart" }, svg, table);
  }

  /** Một bộ số xem được nhiều kiểu; kiểu đã chọn nhớ theo `o.key`. Mỗi điểm: {label, value, color}. */
  function chartViews(points, o) {
    const show = o.fmt || fmt.num;
    const total = points.reduce((n, p) => n + p.value, 0);
    const pct = (p) => (total ? Math.round((p.value / total) * 1000) / 10 : 0);
    const dot = (p) => el("span", { class: "ws-dot", style: "background:" + p.color, "aria-hidden": "true" });
    const VIEWS = {
      number: ["Số liệu", () => el("dl", { class: "ws-tiles" }, ...points.map((p) => el("div", {}, el("dt", {}, dot(p), p.label), el("dd", { text: show(p.value) }))))],
      bar: ["Cột", () => barChart(points, o)],
      share: ["Tỉ lệ", () => el("div", {},
        el("div", { class: "ws-share", "aria-hidden": "true" }, ...points.filter((p) => p.value > 0).map((p) => el("span", { style: "flex-grow:" + p.value + ";background:" + p.color, title: p.label + ": " + show(p.value) + " (" + fmt.num(pct(p)) + "%)" }))),
        el("ul", { class: "ws-legend" }, ...points.map((p) => el("li", {}, dot(p), el("span", { text: p.label }), el("strong", { text: show(p.value) }), el("span", { class: "ws-sub", text: fmt.num(pct(p)) + "%" })))))],
    };
    const store = "gomoc-view-" + o.key;
    let view = o.view;
    try { view = localStorage.getItem(store) || view; } catch (_e) { /* trình duyệt chặn lưu: dùng kiểu mặc định */ }
    if (!VIEWS[view]) view = o.view;
    const seg = el("div", { class: "ws-seg", role: "group", "aria-label": "Kiểu hiển thị" });
    const slot = el("div", { style: "margin-top:14px" });
    const draw = () => {
      seg.replaceChildren(...Object.entries(VIEWS).map(([k, [label]]) => el("button", { type: "button", "aria-pressed": String(k === view), text: label, onclick: () => {
        view = k;
        try { localStorage.setItem(store, k); } catch (_e) { /* như trên */ }
        draw();
        seg.querySelector('[aria-pressed="true"]').focus();
      } })));
      slot.replaceChildren(VIEWS[view][1]());
    };
    draw();
    return el("div", {}, seg, slot);
  }

  // ---------------------------------------------------------------- khởi động
  async function boot() {
    try {
      state.info = await api("/api/workspace", { allow401: true });
    } catch (_e) {
      state.info = { assistant: false };
    }
    try {
      state.me = await api("/api/me", { allow401: true });
      syncToday(state.me && state.me.today);
    } catch (err) {
      state.me = null;
      if (document.body.dataset.public === undefined) {
        location.href = "/login?next=" + encodeURIComponent(location.pathname + location.search + location.hash);
        return new Promise(() => {});
      }
    }
    if (state.me) {
      try {
        const allowed = (await api("/api/actions", { allow401: true })) || {};
        state.actions = new Set(allowed.actions || []);
        state.askable = new Set(allowed.askable || []);
        state.pages = new Set(allowed.pages || ["/home"]);
      } catch (_e) {
        state.actions = new Set();
      }
    }
    if (window.gmAuth && state.me) window.gmAuth = { csrfToken: state.me.csrf_token || "", user: state.me };
    return state.me;
  }

  const ready = new Promise((resolve) => {
    const go = () => boot().then(resolve);
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", go);
    else go();
  });

  window.ws = {
    draftCard,
    el, icon, fmt, api, action, toast, confirm: confirmDialog, empty, errorBox, skeleton, badge, approvalBadge,
    richText, citationKey, citationKeys, policyHref, sectionLabel, plainText,
    historyToggle, mount, ready, state, can, canOpen, approvalHref, roleKey, ROLE_LABEL, DEPT_LABEL, listApprovals, isPending, loadCounts, assistant,
    suggestionsFor, vnDate, vnToday, vnShift, vnWeekday, miniCalendar, barChart, chartViews, branchName, APPROVAL_KIND, approvalTitle, approvalFacts, approvalFactList, ApiError, messageFor, paymentApprovalDetails,
  };
})();
