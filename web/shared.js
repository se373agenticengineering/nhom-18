(function () {
  "use strict";

  const DEMO_ACCOUNTS = [
    { code: "nhanvien-012", userId: "emp_012", label: "nhanvien-012 (ops/staff · q1 · 5 phép)" },
    { code: "nhanvien-014", userId: "emp_014", label: "nhanvien-014 (ops/staff · q1 · 1 phép)" },
    { code: "nhanvien-015", userId: "emp_015", label: "nhanvien-015 (ops/staff · q1 · hết phép)" },
    { code: "quanly-q1", userId: "emp_011", label: "quanly-q1 (ops/manager · q1)" },
    { code: "quanly-kho", userId: "emp_009", label: "quanly-kho (ops/manager · kho_go_vap)" },
    { code: "nhansu", userId: "emp_002", label: "nhansu (hr/manager · hq)" },
    { code: "ketoan", userId: "emp_005", label: "ketoan (finance/staff · hq)" },
    { code: "ketoantruong", userId: "emp_004", label: "ketoantruong (finance/manager · hq)" },
    { code: "giamdoc", userId: "emp_001", label: "giamdoc (ops/director · hq)" },
    { code: "quantri", userId: "admin", label: "quantri (ops/admin · hq)" },
  ];

  const NAV_ITEMS = [
    { href: "/", label: "Nhân sự", group: "ops" },
    { href: "/sop", label: "SOP", group: "ops" },
    { href: "/invoices", label: "Hoá đơn", group: "ops", financeHighlight: true },
    { href: "/jobs", label: "Lịch", group: "ops" },
    { divider: true },
    { href: "/agents", label: "Agent", admin: true },
    { href: "/evals", label: "Eval", admin: true },
    { href: "/audit", label: "Audit", admin: true },
    { divider: true },
    { href: "http://127.0.0.1:8001", label: "Điều phối 8001", external: true },
    { href: "http://127.0.0.1:8001/monitor", label: "Monitor", external: true },
  ];

  window.gmAuth = { csrfToken: "", user: null };

  window.gmUI = {
    el(tag, text, cls) {
      const node = document.createElement(tag);
      if (text !== undefined && text !== null) node.textContent = String(text);
      if (cls) node.className = cls;
      return node;
    },
    pill(text, tone) {
      return window.gmUI.el("span", text, "gm-pill " + (tone || "muted"));
    },
    money(v) {
      return v == null ? "—" : Number(v).toLocaleString("vi-VN") + " đ";
    },
    when(iso, withSeconds) {
      if (!iso) return "—";
      try {
        return new Date(iso).toLocaleString("vi-VN", {
          timeZone: "Asia/Ho_Chi_Minh",
          dateStyle: "short",
          timeStyle: withSeconds ? "medium" : "short",
        });
      } catch (_e) {
        return String(iso);
      }
    },
    async copyText(text, btn) {
      if (!navigator.clipboard) return false;
      try {
        await navigator.clipboard.writeText(String(text));
        if (btn) {
          const prev = btn.textContent;
          btn.textContent = "Đã sao chép";
          setTimeout(() => {
            btn.textContent = prev;
          }, 1600);
        }
        return true;
      } catch (_e) {
        return false;
      }
    },
  };

  function createBrandMark() {
    const svgNS = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(svgNS, "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("class", "gm-brand-mark");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "1.75");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");

    const rect = document.createElementNS(svgNS, "rect");
    rect.setAttribute("x", "3");
    rect.setAttribute("y", "3");
    rect.setAttribute("width", "18");
    rect.setAttribute("height", "18");
    rect.setAttribute("rx", "5");

    const path = document.createElementNS(svgNS, "path");
    path.setAttribute("d", "M8 14.5c0-3 1.8-5.5 4-5.5s4 2.5 4 5.5M12 7v9.5");

    svg.append(rect, path);
    return svg;
  }

  function ensureSkipLink() {
    if (document.querySelector(".gm-skip-link")) return;
    const target = document.querySelector("main") || document.querySelector(".gm-wrap");
    if (target && !target.id) target.id = "gm-main-content";
    const skip = document.createElement("a");
    skip.className = "gm-skip-link";
    skip.href = target ? "#" + target.id : "#gm-shared-nav";
    skip.textContent = "Chuyển tới nội dung chính";
    document.body.insertBefore(skip, document.body.firstChild);
  }

  function ensureFooter(userInfo) {
    if (document.getElementById("gm-shared-footer")) return;
    const footer = document.createElement("footer");
    footer.id = "gm-shared-footer";
    footer.className = "gm-footer";

    const inner = document.createElement("div");
    inner.className = "gm-footer-inner";

    const left = document.createElement("span");
    left.textContent = "Cà phê Gỗ Mộc · Business Ops Agent (SE373 Nhóm 18) — Dữ liệu hoàn toàn hư cấu";

    const right = document.createElement("span");
    const modeLabel = userInfo && userInfo.mode ? " · Chế độ: " + userInfo.mode : "";
    right.textContent = "Cổng 8000 (Nghiệp vụ & Quản trị) · Cổng 8001 (Điều phối SSE & Duyệt)" + modeLabel;

    inner.append(left, right);
    footer.appendChild(inner);
    document.body.appendChild(footer);
  }

  function renderNav(userInfo) {
    ensureSkipLink();
    let nav = document.getElementById("gm-shared-nav");
    if (!nav) {
      nav = document.createElement("header");
      nav.id = "gm-shared-nav";
      nav.className = "gm-nav";
      const skip = document.querySelector(".gm-skip-link");
      if (skip && skip.nextSibling) {
        document.body.insertBefore(nav, skip.nextSibling);
      } else {
        document.body.insertBefore(nav, document.body.firstChild);
      }
    }

    const inner = document.createElement("div");
    inner.className = "gm-nav-inner";

    const left = document.createElement("div");
    left.className = "gm-nav-left";

    const brand = document.createElement("a");
    brand.href = "/";
    brand.className = "gm-nav-brand";
    brand.append(createBrandMark(), document.createTextNode("Cà phê Gỗ Mộc"));
    left.appendChild(brand);

    const menuBtn = document.createElement("button");
    menuBtn.type = "button";
    menuBtn.className = "gm-nav-menu-btn";
    menuBtn.setAttribute("aria-expanded", "false");
    menuBtn.setAttribute("aria-label", "Mở menu điều hướng");
    menuBtn.textContent = "☰";
    menuBtn.onclick = () => {
      const open = nav.classList.toggle("is-open");
      menuBtn.setAttribute("aria-expanded", open ? "true" : "false");
    };
    left.appendChild(menuBtn);

    const links = document.createElement("nav");
    links.className = "gm-nav-links";
    links.setAttribute("aria-label", "Điều hướng chính");

    const path = location.pathname;
    const identity = userInfo && userInfo.identity ? userInfo.identity : null;
    const isAdminOrDirector = !identity || identity.role === "director" || identity.role === "admin";
    const isFinanceOrDirector = Boolean(identity && (identity.department === "finance" || identity.role === "director"));

    for (const item of NAV_ITEMS) {
      if (item.divider) {
        if (!isAdminOrDirector) continue;
        const div = document.createElement("span");
        div.className = "gm-nav-divider";
        div.setAttribute("aria-hidden", "true");
        links.appendChild(div);
        continue;
      }
      if (item.admin && !isAdminOrDirector && path !== item.href) {
        continue;
      }
      const a = document.createElement("a");
      a.href = item.href;
      a.textContent = item.label;
      if (item.admin) {
        a.classList.add("admin-link");
        a.title = "Chỉ Giám đốc (director) hoặc Quản trị (admin)";
      }
      if (item.financeHighlight && isFinanceOrDirector) {
        a.classList.add("highlight-link");
      }
      if (!item.external && path === item.href) {
        a.classList.add("active");
        a.setAttribute("aria-current", "page");
      }
      if (item.external) {
        a.target = "_blank";
        a.rel = "noopener noreferrer";
      }
      links.appendChild(a);
    }
    left.appendChild(links);

    const right = document.createElement("div");
    right.className = "gm-nav-user";

    const badge = document.createElement("span");
    badge.className = "gm-badge" + (identity ? "" : " is-anon");
    const dot = document.createElement("span");
    dot.className = "gm-badge-dot";
    dot.setAttribute("aria-hidden", "true");
    badge.appendChild(dot);
    if (identity) {
      badge.appendChild(
        document.createTextNode(
          identity.user_id + " · " + identity.department + "/" + identity.role + " · " + (userInfo.mode || "demo")
        )
      );
    } else {
      badge.appendChild(document.createTextNode("Chưa đăng nhập"));
    }
    right.appendChild(badge);

    const select = document.createElement("select");
    select.className = "gm-nav-select";
    select.setAttribute("aria-label", "Chọn tài khoản demo");
    for (const acc of DEMO_ACCOUNTS) {
      const opt = document.createElement("option");
      opt.value = acc.code;
      opt.textContent = acc.label;
      if (identity && acc.userId === identity.user_id) {
        opt.selected = true;
      }
      select.appendChild(opt);
    }
    right.appendChild(select);

    const btnLogin = document.createElement("button");
    btnLogin.type = "button";
    btnLogin.className = "gm-nav-btn";
    btnLogin.textContent = identity ? "Đổi vai" : "Đăng nhập";
    btnLogin.onclick = async () => {
      btnLogin.disabled = true;
      try {
        const res = await fetch("/api/login", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ code: select.value }),
        });
        if (res.ok) {
          location.reload();
        } else {
          alert("Đăng nhập thất bại: " + (await res.text()));
        }
      } finally {
        btnLogin.disabled = false;
      }
    };
    right.appendChild(btnLogin);

    if (identity && window.gmAuth && window.gmAuth.csrfToken) {
      const btnOut = document.createElement("button");
      btnOut.type = "button";
      btnOut.className = "gm-nav-btn is-ghost";
      btnOut.textContent = "Thoát";
      btnOut.onclick = async () => {
        await fetch("/api/logout", {
          method: "POST",
          headers: { "X-CSRF-Token": window.gmAuth.csrfToken || "" },
        }).catch(() => {});
        location.reload();
      };
      right.appendChild(btnOut);
    }

    inner.append(left, right);
    nav.replaceChildren(inner);
    ensureFooter(userInfo);
  }

  // Gỗ Mộc Workspace: trang cũ được bọc vào khung mới (web/app.js) thay cho thanh menu ngang.
  const LEGACY_TITLES = {
    "/hr": "Nhân sự",
    "/invoices": "Hoá đơn & thanh toán",
    "/jobs": "Báo cáo định kỳ",
    "/sop": "Quy định nội bộ",
    "/audit": "Nhật ký & trace",
    "/agents": "Đội agent",
    "/evals": "Chất lượng",
  };

  function loadOnce(tag, attrs) {
    const key = attrs.href || attrs.src;
    if (document.querySelector(`${tag}[href="${key}"], ${tag}[src="${key}"]`)) return Promise.resolve();
    return new Promise((resolve, reject) => {
      const node = document.createElement(tag);
      for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
      node.onload = resolve;
      node.onerror = reject;
      document.head.appendChild(node);
    });
  }

  async function initSharedNav() {
    try {
      await Promise.all([
        loadOnce("link", { rel: "stylesheet", href: "/web/app.css" }),
        window.ws ? Promise.resolve() : loadOnce("script", { src: "/web/app.js" }),
      ]);
      const data = await window.ws.ready;
      window.gmAuth = { csrfToken: (data && data.csrf_token) || "", user: data };
      const admin = ["/audit", "/agents", "/evals"].includes(location.pathname);
      document.body.classList.toggle("ws-legacy-admin", admin);
      window.ws.mount({ legacy: true, title: LEGACY_TITLES[location.pathname] || document.title.split(/[·—(]/)[0].trim() });
      window.dispatchEvent(new CustomEvent("gm-auth-ready", { detail: data }));
    } catch (_e) {
      document.documentElement.classList.add("ws-ready");
      renderNav(null);
      window.dispatchEvent(new CustomEvent("gm-auth-ready", { detail: null }));
    }
  }

  window.gmRefreshNav = () => {};
  window.addEventListener("gm-auth-refresh", () => location.reload());

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initSharedNav);
  } else {
    initSharedNav();
  }
})();
