(function () {
  let DEMO_ACCOUNTS = [
    { code: "nhanvien-012", userId: "emp_012", label: "Quỳnh Mộc · Nhân viên Vận hành · Quán Quận 1" },
    { code: "quanly-q1", userId: "emp_011", label: "Phúc Mộc · Quản lý Vận hành · Quán Quận 1" },
    { code: "quanly-kho", userId: "emp_009", label: "Minh Mộc · Quản lý Vận hành · Kho Gò Vấp" },
    { code: "nhansu", userId: "emp_002", label: "Bình Mộc · Quản lý Nhân sự · Trụ sở" },
    { code: "ketoan", userId: "emp_005", label: "Giang Mộc · Nhân viên Kế toán · Trụ sở" },
    { code: "ketoantruong", userId: "emp_004", label: "Dung Mộc · Kế toán trưởng · Trụ sở" },
    { code: "giamdoc", userId: "emp_001", label: "An Mộc · Giám đốc · Trụ sở" },
    { code: "quantri", userId: "emp_admin", label: "Quản trị hệ thống · Admin · Trụ sở" },
  ];

  const ROLE_LABELS = {
    staff: "Nhân viên",
    manager: "Quản lý",
    director: "Giám đốc",
    admin: "Quản trị",
  };
  const DEPT_LABELS = {
    ops: "Vận hành",
    hr: "Nhân sự",
    finance: "Kế toán",
    sales: "Kinh doanh",
    marketing: "Marketing",
    cs: "CSKH",
  };
  const BRANCH_LABELS = {
    hq: "Trụ sở",
    kho_go_vap: "Kho Gò Vấp",
    q1: "Quán Quận 1",
    q3: "Quán Quận 3",
    binh_thanh: "Quán Bình Thạnh",
    phu_nhuan: "Quán Phú Nhuận",
    thu_duc: "Quán Thủ Đức",
  };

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
    const topRow = document.createElement("div");
    topRow.className = "gm-nav-top";

    const brand = document.createElement("a");
    brand.href = "/";
    brand.className = "gm-nav-brand";

    const icon = document.createElement("span");
    icon.className = "gm-brand-icon";
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("width", "22");
    svg.setAttribute("height", "22");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("fill", "none");
    svg.setAttribute("aria-hidden", "true");
    const bean = document.createElementNS("http://www.w3.org/2000/svg", "ellipse");
    bean.setAttribute("cx", "12");
    bean.setAttribute("cy", "12");
    bean.setAttribute("rx", "7");
    bean.setAttribute("ry", "10");
    bean.setAttribute("transform", "rotate(-25 12 12)");
    bean.setAttribute("fill", "#fff7ed");
    const crease = document.createElementNS("http://www.w3.org/2000/svg", "path");
    crease.setAttribute("d", "M9 5c2.5 4 2.5 10 5 14");
    crease.setAttribute("stroke", "#8a5a36");
    crease.setAttribute("stroke-width", "1.8");
    crease.setAttribute("stroke-linecap", "round");
    svg.append(bean, crease);
    icon.appendChild(svg);

    const brandText = document.createElement("span");
    brandText.className = "gm-brand-text";
    const brandSub = document.createElement("span");
    brandSub.className = "gm-brand-sub";
    brandSub.textContent = "CÀ PHÊ";
    const brandTitle = document.createElement("span");
    brandTitle.className = "gm-brand-title";
    brandTitle.textContent = "Gỗ Mộc";
    brandText.append(brandSub, brandTitle);
    brand.append(icon, brandText);

    const left = document.createElement("div");
    left.className = "gm-nav-links";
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
    const dot = document.createElement("span");
    dot.className = userInfo && userInfo.identity ? "gm-dot" : "gm-dot offline";
    const badgeLabel = document.createElement("span");
    if (userInfo && userInfo.identity) {
      const id = userInfo.identity;
      const roleText = ROLE_LABELS[id.role] || id.role;
      const deptText = DEPT_LABELS[id.department] || id.department;
      const branchText = BRANCH_LABELS[id.branch] || id.branch;
      const displayName = (userInfo.name || id.user_id).replace(/^Nhân vật\s+/, "");
      badgeLabel.textContent = `${displayName} · ${roleText} ${deptText} · ${branchText}`;
    } else {
      badgeLabel.textContent = "Chưa đăng nhập";
    }
    badge.append(dot, badgeLabel);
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
    if (userInfo && userInfo.identity) {
      const matched = DEMO_ACCOUNTS.find((a) => a.userId === userInfo.identity.user_id);
      if (matched) select.value = matched.code;
    }
    right.appendChild(select);

    async function switchAccount(code) {
      const res = await fetch("/api/login", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ code }),
      });
      if (res.ok) {
        location.reload();
      } else {
        alert("Đăng nhập thất bại: " + (await res.text()));
      }
    }

    select.onchange = () => switchAccount(select.value);

    const btnLogin = document.createElement("button");
    btnLogin.type = "button";
    btnLogin.className = "gm-nav-btn";
    btnLogin.textContent = userInfo && userInfo.identity ? "Đổi tài khoản" : "Đăng nhập nhanh";
    btnLogin.onclick = () => switchAccount(select.value);
    right.appendChild(btnLogin);

    nav.replaceChildren(left, right);
  }

  async function loadAllDemoAccounts() {
    try {
      const res = await fetch("/api/demo-accounts");
      if (!res.ok) return;
      const data = await res.json();
      if (Array.isArray(data.accounts) && data.accounts.length) {
        DEMO_ACCOUNTS = data.accounts.map((a) => {
          const cleanName = (a.name || a.user_id).replace(/^Nhân vật\s+/, "");
          const roleText = ROLE_LABELS[a.role] || a.role;
          const deptText = DEPT_LABELS[a.department] || a.department;
          const branchText = BRANCH_LABELS[a.branch] || a.branch;
          return {
            code: a.code,
            userId: a.user_id,
            label: `${cleanName} (${a.user_id}) · ${roleText} ${deptText} · ${branchText}`,
          };
        });
      }
    } catch (_e) {
      /* ignore */
    }
  }

  async function initSharedNav() {
    await loadAllDemoAccounts();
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
