(function () {
  const DEMO_ACCOUNTS = [
    { code: "nhanvien-012", label: "nhanvien-012 (ops/staff · q1)" },
    { code: "quanly-q1", label: "quanly-q1 (ops/manager · q1)" },
    { code: "quanly-kho", label: "quanly-kho (ops/manager · kho)" },
    { code: "nhansu", label: "nhansu (hr/manager · hq)" },
    { code: "ketoan", label: "ketoan (finance/staff · hq)" },
    { code: "ketoantruong", label: "ketoantruong (finance/manager · hq)" },
    { code: "giamdoc", label: "giamdoc (ops/director · hq)" },
    { code: "quantri", label: "quantri (ops/admin · hq)" },
  ];

  const NAV_ITEMS = [
    { href: "/", label: "Nghỉ phép (UC-03)" },
    { href: "/sop", label: "Hỏi đáp SOP (UC-02)" },
    { href: "/invoices", label: "Hoá đơn 3 bên (UC-04)" },
    { href: "/jobs", label: "Báo cáo định kỳ (UC-06)" },
    { href: "/agents", label: "Đội Agent", admin: true },
    { href: "/evals", label: "Eval", admin: true },
    { href: "/audit", label: "Audit & Trace", admin: true },
    { href: "http://127.0.0.1:8001", label: "Điều phối & Duyệt (8001)", external: true },
    { href: "http://127.0.0.1:8001/monitor", label: "Monitor", external: true },
  ];

  window.gmAuth = { csrfToken: "", user: null };

  function renderNav(userInfo) {
    let nav = document.getElementById("gm-shared-nav");
    if (!nav) {
      nav = document.createElement("header");
      nav.id = "gm-shared-nav";
      nav.className = "gm-nav";
      document.body.insertBefore(nav, document.body.firstChild);
    }
    const left = document.createElement("div");
    left.className = "gm-nav-links";

    const brand = document.createElement("a");
    brand.href = "/";
    brand.className = "gm-nav-brand";
    brand.textContent = "Cà phê Gỗ Mộc";
    left.appendChild(brand);

    const path = location.pathname;
    for (const item of NAV_ITEMS) {
      const a = document.createElement("a");
      a.href = item.href;
      a.textContent = item.label;
      if (item.admin) a.classList.add("admin-link");
      if (!item.external && path === item.href) a.classList.add("active");
      if (item.external) {
        a.target = "_blank";
        a.rel = "noopener noreferrer";
      }
      left.appendChild(a);
    }

    const right = document.createElement("div");
    right.className = "gm-nav-user";

    const badge = document.createElement("span");
    badge.className = "gm-badge";
    if (userInfo && userInfo.identity) {
      const id = userInfo.identity;
      badge.textContent =
        id.user_id + " · " + id.department + "/" + id.role + " · " + id.branch + " · " + (userInfo.mode || "demo");
    } else {
      badge.textContent = "Chưa đăng nhập";
    }
    right.appendChild(badge);

    const select = document.createElement("select");
    select.className = "gm-nav-select";
    select.setAttribute("aria-label", "Chọn tài khoản demo");
    for (const acc of DEMO_ACCOUNTS) {
      const opt = document.createElement("option");
      opt.value = acc.code;
      opt.textContent = acc.label;
      select.appendChild(opt);
    }
    right.appendChild(select);

    const btnLogin = document.createElement("button");
    btnLogin.type = "button";
    btnLogin.className = "gm-nav-btn";
    btnLogin.textContent = "Đăng nhập nhanh";
    btnLogin.onclick = async () => {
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
    };
    right.appendChild(btnLogin);

    nav.replaceChildren(left, right);
  }

  async function initSharedNav() {
    try {
      const res = await fetch("/api/me");
      if (res.ok) {
        const data = await res.json();
        window.gmAuth = { csrfToken: data.csrf_token || "", user: data };
        renderNav(data);
        window.dispatchEvent(new CustomEvent("gm-auth-ready", { detail: data }));
        return;
      }
    } catch (_e) {
      /* ignore */
    }
    renderNav(null);
    window.dispatchEvent(new CustomEvent("gm-auth-ready", { detail: null }));
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initSharedNav);
  } else {
    initSharedNav();
  }
})();
