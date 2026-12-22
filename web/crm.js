/* Trang CRM (UC-05): khách hàng, cơ hội, báo giá. Nạp trong web/sales.html; số liệu lấy từ /api/sales/uc05. */
(function () {
  const API = "/api/sales/uc05";
  const TIER = { standard: "Thường", silver: "Bạc", gold: "Vàng", platinum: "Bạch kim" };
  const STAGE = { lead: "Tiềm năng", qualified: "Đủ điều kiện", proposal: "Đã báo giá", won: "Thành công", lost: "Không thành" };
  const STAGE_TONE = { lead: "", qualified: "t-info", proposal: "t-warn", won: "t-ok", lost: "t-bad" };
  const QUOTE = {
    saved: ["Đã lưu", "t-ok"], waiting_approval: ["Chờ duyệt chiết khấu", "t-warn"], approved: ["Đã duyệt, chưa lưu", "t-info"],
    rejected: ["Bị từ chối", "t-bad"], expired: ["Hết hạn duyệt", ""],
  };
  const BRANCH = { q1: "Quận 1", q3: "Quận 3", binh_thanh: "Bình Thạnh", phu_nhuan: "Phú Nhuận", thu_duc: "Thủ Đức" };

  window.gmCrm = function (ws) {
    const { el, fmt } = ws;
    const pill = (text, tone) => el("span", { class: "ws-badge " + (tone || ""), text });
    const stagePill = (stage) => (stage ? pill(STAGE[stage] || stage, STAGE_TONE[stage]) : el("span", { class: "ws-sub", text: "Chưa có" }));
    const button = (text, onclick, ghost) => el("button", { class: "ws-btn" + (ghost ? " is-ghost" : ""), type: "button", text, onclick });
    const field = (id, label, control) => el("div", { class: "ws-field" }, el("label", { for: id, text: label }), control);
    const options = (map, first) => [first ? el("option", { value: "", text: first }) : null, ...Object.entries(map).map(([value, text]) => el("option", { value, text }))];
    const head = (title, sub, ...tools) =>
      el("div", { class: "ws-card-head" }, el("div", {}, el("h2", { text: title }), sub ? el("p", { class: "ws-sub", text: sub }) : null), tools.length ? el("div", { class: "ws-actions" }, ...tools) : null);
    const go = (hash) => { location.hash = hash; };
    const post = (path, body) => ws.api(API + path, { body });

    function dialog(title, body) {
      const box = el("dialog", { class: "ws-dialog", "aria-label": title }, el("h2", { text: title }), body);
      box.addEventListener("close", () => box.remove(), { once: true });
      document.body.append(box);
      box.showModal();
      return box;
    }

    /** Chạy một việc ghi: khoá nút trong lúc chờ, lỗi hiện ngay dưới biểu mẫu. */
    async function busy(btn, message, work) {
      btn.disabled = true;
      message.hidden = true;
      try {
        await work();
      } catch (e) {
        message.textContent = e.message;
        message.hidden = false;
      } finally {
        btn.disabled = false;
      }
    }
    const errorLine = () => el("p", { class: "ws-err", role: "alert", hidden: true });

    // -------------------------------------------------------------- khách hàng
    async function customers(root) {
      const state = { page: 1 };
      const q = el("input", { id: "crm-q", type: "search", placeholder: "Tên, số điện thoại hoặc email", autocomplete: "off" });
      const tier = el("select", { id: "crm-tier" }, ...options(TIER, "Tất cả"));
      const stage = el("select", { id: "crm-stage" }, ...options({ ...STAGE, none: "Chưa có cơ hội" }, "Tất cả"));
      const out = el("div", { "aria-live": "polite" });
      root.replaceChildren(el("section", { class: "ws-card" },
        head("Khách hàng", null, button("Thêm khách", () => newCustomer())),
        el("div", { class: "ws-form-row" }, field("crm-q", "Tìm khách", q), field("crm-tier", "Hạng", tier), field("crm-stage", "Giai đoạn", stage)), out));
      let seq = 0;
      async function load() {
        const mine = ++seq;
        try {
          const params = new URLSearchParams({ query: q.value.trim(), tier: tier.value, stage: stage.value, page: state.page });
          const r = await ws.api(API + "/board/customers?" + params);
          if (mine !== seq) return;
          state.page = r.page;
          if (!r.total) { out.replaceChildren(ws.empty("Không có khách nào khớp bộ lọc.")); return; }
          const table = el("table", { class: "ws-table" }, el("thead", {}, el("tr", {}, ...["Khách hàng", "Liên hệ", "Hạng", "Giai đoạn", "Đã mua"].map((x) => el("th", { scope: "col", text: x })))));
          table.append(el("tbody", {}, ...r.customers.map((c) => el("tr", {},
            el("td", { "data-label": "Khách hàng" }, el("a", { class: "crm-name", href: "#khach=" + encodeURIComponent(c.customer_id), text: c.name })),
            el("td", { "data-label": "Liên hệ" }, el("span", {}, c.phone || "—", el("span", { class: "ws-sub crm-block", text: c.email || "Chưa có email" }))),
            el("td", { "data-label": "Hạng" }, pill(TIER[c.tier] || c.tier)),
            el("td", { "data-label": "Giai đoạn" }, stagePill(c.stage)),
            el("td", { "data-label": "Đã mua" }, el("span", {}, fmt.money(c.revenue), el("span", { class: "ws-sub crm-block", text: fmt.num(c.order_count) + " đơn" })))))));
          const prev = button("Trước", () => { state.page--; load(); }, true);
          const next = button("Sau", () => { state.page++; load(); }, true);
          prev.disabled = r.page <= 1;
          next.disabled = r.page >= r.pages;
          out.replaceChildren(table, el("div", { class: "crm-pager" },
            el("span", { class: "ws-sub", text: `${r.total} khách · trang ${r.page}/${r.pages}` }), prev, next));
        } catch (e) {
          if (mine === seq) out.replaceChildren(ws.errorBox(e, load));
        }
      }
      const reset = () => { state.page = 1; load(); };
      let timer;
      q.oninput = () => { clearTimeout(timer); timer = setTimeout(reset, 250); };
      tier.onchange = stage.onchange = reset;
      await load();
    }

    function newCustomer(done) {
      const name = el("input", { id: "nc-name", maxlength: 120, required: true });
      const phone = el("input", { id: "nc-phone", type: "tel", maxlength: 24, required: true });
      const email = el("input", { id: "nc-email", type: "email", maxlength: 254 });
      const message = errorLine();
      const twins = el("div", { "aria-live": "polite" });
      const save = el("button", { class: "ws-btn", type: "submit", text: "Lưu khách" });
      let acknowledged = null;
      const form = el("form", { class: "ws-form", novalidate: true }, field("nc-name", "Tên khách hoặc cửa hàng", name), field("nc-phone", "Số điện thoại", phone),
        field("nc-email", "Email nhận báo giá", email), twins, message,
        el("div", { class: "ws-actions" }, button("Đóng", () => box.close(), true), save));
      const box = dialog("Thêm khách hàng", form);
      const clear = () => { acknowledged = null; twins.replaceChildren(); save.textContent = "Lưu khách"; save.hidden = false; };
      for (const input of [name, phone, email]) input.addEventListener("input", clear);
      form.onsubmit = (event) => {
        event.preventDefault();
        busy(save, message, async () => {
          const body = { name: name.value.trim(), phone: phone.value.trim(), email: email.value.trim(), confirm: true, acknowledged: acknowledged || [] };
          if (body.name.length < 2 || body.phone.length < 8) throw new Error("Nhập tên khách và số điện thoại.");
          const r = await post("/customers", body);
          if (r.status === "created") {
            box.close();
            ws.toast("Đã thêm " + body.name + ".");
            if (done) done({ customer_id: r.customer_id, name: body.name }); else go("khach=" + r.customer_id);
            return;
          }
          const list = el("ul", { class: "ws-bullets" }, ...r.customers.map((c) => el("li", {},
            el("a", { href: "#khach=" + encodeURIComponent(c.customer_id), text: c.name, onclick: () => box.close() }), " · " + c.phone)));
          twins.replaceChildren(el("div", { class: "ws-note t-warn" }, el("p", { text: r.phone_conflict
            ? "Số điện thoại này đã có trong CRM. Mở hồ sơ hiện có hoặc sửa số."
            : "Có khách tên gần giống. Nếu đúng là khách khác, bấm lưu lần nữa." }), list));
          save.hidden = r.phone_conflict;
          if (!r.phone_conflict) { acknowledged = r.customers.map((c) => c.customer_id); save.textContent = "Vẫn lưu khách mới"; }
        });
      };
    }

    // -------------------------------------------------------------- hồ sơ khách
    async function profile(root, id) {
      root.replaceChildren(ws.skeleton(4));
      let r;
      try { r = await ws.api(API + "/board/customers/" + encodeURIComponent(id)); } catch (e) { root.replaceChildren(ws.errorBox(e, () => profile(root, id))); return; }
      const c = r.customer;
      const kv = (rows) => el("dl", { class: "ws-kv" }, ...rows.map(([k, v]) => el("div", {}, el("dt", { text: k }), el("dd", {}, v))));
      const info = el("section", { class: "ws-card" },
        head(c.name, "Khách từ " + fmt.date(c.created_at), button("Lập báo giá", () => go("bao-gia-moi=" + c.customer_id))),
        kv([["Điện thoại", c.phone || "—"], ["Email", c.email || "Chưa có"], ["Hạng", pill(TIER[c.tier] || c.tier)], ["Điểm tích luỹ", fmt.num(c.points)],
          ["Tổng đã mua", fmt.money(r.revenue)], ["Số đơn", fmt.num(r.order_count)]]));
      const deal = el("section", { class: "ws-card" }, head("Cơ hội bán hàng", null, button(r.deal ? "Cập nhật" : "Tạo cơ hội", () => editDeal({ ...(r.deal || {}), customer_id: id, customer_name: c.name }, () => profile(root, id)), !!r.deal)),
        r.deal ? el("div", {}, kv([["Giai đoạn", stagePill(r.deal.stage)], ["Giá trị mỗi tháng", fmt.money(r.deal.value)], ["Phụ trách", r.deal.owner_name || "—"], ["Cập nhật", r.deal.updated_at ? fmt.date(r.deal.updated_at) : "—"]]), el("p", { text: r.deal.note }))
          : ws.empty("Khách này chưa có cơ hội nào."));
      const orders = el("section", { class: "ws-card" }, head("Đơn gần đây", r.order_count > r.orders.length ? `${r.orders.length} đơn mới nhất trong ${r.order_count} đơn` : null),
        r.orders.length ? el("table", { class: "ws-table" }, el("thead", {}, el("tr", {}, ...["Ngày", "Quán", "Món", "Tổng"].map((x) => el("th", { scope: "col", text: x })))),
          el("tbody", {}, ...r.orders.map((o) => el("tr", {}, el("td", { "data-label": "Ngày", text: fmt.date(o.order_date) }), el("td", { "data-label": "Quán", text: BRANCH[o.branch] || o.branch }),
            el("td", { "data-label": "Món", text: o.items.map((x) => x.qty + " " + x.item).join(", ") }), el("td", { "data-label": "Tổng", text: fmt.money(o.total_amount) }))))) : ws.empty("Chưa có đơn nào gắn với khách này."));
      const quoteCard = el("section", { class: "ws-card" }, head("Báo giá"), r.quotes.length ? el("div", {}, ...r.quotes.map((x) => quoteItem(x, () => profile(root, id)))) : ws.empty("Bạn chưa lập báo giá nào cho khách này."));
      const LINE = {
        order: (e) => "Mua " + fmt.money(e.amount), quote: (e) => "Báo giá " + fmt.money(e.amount) + " · " + (QUOTE[e.status] || [e.status])[0],
        email: (e) => "Thư: " + e.text, deal: (e) => "Cơ hội chuyển sang “" + (STAGE[e.stage] || e.stage) + "”: " + e.text, created: () => "Thêm vào CRM",
      };
      const timeline = el("section", { class: "ws-card" }, head("Dòng thời gian"), el("ol", { class: "crm-timeline" }, ...r.timeline.map((e) => el("li", { class: "is-" + e.kind },
        el("time", { class: "ws-sub", text: fmt.date(e.at) }), el("span", { text: LINE[e.kind](e) })))));
      const mail = r.emails === null ? null : el("section", { class: "ws-card" }, head("Thư CSKH"), r.emails.length
        ? el("ul", { class: "ws-bullets" }, ...r.emails.map((m) => el("li", { text: fmt.date(m.received_at) + " · " + m.subject }))) : ws.empty("Không có thư nào từ khách này."));
      root.replaceChildren(el("a", { class: "crm-back", href: "#khach-hang", text: "← Tất cả khách hàng" }), el("div", { class: "crm-profile" },
        el("div", { class: "ws-content" }, info, deal, quoteCard, orders), el("div", { class: "ws-content" }, timeline, mail)));
    }

    function editDeal(deal, done) {
      const stage = el("select", { id: "dl-stage" }, ...options(STAGE));
      stage.value = deal.stage || "lead";
      const value = el("input", { id: "dl-value", type: "number", min: 0, step: 100000, inputmode: "numeric", value: deal.value || "" });
      const note = el("textarea", { id: "dl-note", maxlength: 2000, rows: 3 });
      note.value = deal.note || "";
      const message = errorLine();
      const save = el("button", { class: "ws-btn", type: "submit", text: "Lưu cơ hội" });
      const form = el("form", { class: "ws-form", novalidate: true }, el("p", { class: "ws-sub", text: deal.customer_name || "" }), field("dl-stage", "Giai đoạn", stage), field("dl-value", "Giá trị dự kiến mỗi tháng (₫)", value),
        field("dl-note", "Ghi chú", note), message, el("div", { class: "ws-actions" }, button("Đóng", () => box.close(), true), save));
      const box = dialog(deal.stage ? "Cập nhật cơ hội" : "Tạo cơ hội", form);
      form.onsubmit = (event) => {
        event.preventDefault();
        busy(save, message, async () => {
          if (!note.value.trim()) throw new Error("Nhập ghi chú ngắn để người khác hiểu tình hình.");
          await post("/deal", { customer_id: deal.customer_id, stage: stage.value, note: note.value.trim(), value: Number(value.value || 0) });
          box.close();
          ws.toast("Đã lưu cơ hội.");
          done();
        });
      };
    }

    // -------------------------------------------------------------- bảng cơ hội
    async function deals(root) {
      root.replaceChildren(ws.skeleton(4));
      const reload = () => deals(root);
      let r;
      try { r = await ws.api(API + "/board/deals"); } catch (e) { root.replaceChildren(ws.errorBox(e, reload)); return; }
      const open = r.columns.filter((c) => !["won", "lost"].includes(c.stage));
      const sum = (list, key) => list.reduce((a, c) => a + c[key], 0);
      const card = (d) => {
        const move = el("select", { "aria-label": "Chuyển giai đoạn của " + d.customer_name }, ...options(STAGE));
        move.value = d.stage;
        move.onchange = async () => {
          move.disabled = true;
          try {
            await post("/deal", { customer_id: d.customer_id, stage: move.value, note: d.note, value: d.value });
            ws.toast(d.customer_name + ": " + STAGE[move.value] + ".");
            reload();
          } catch (e) { ws.toast(e.message); move.value = d.stage; move.disabled = false; }
        };
        return el("article", { class: "crm-deal" }, el("a", { class: "crm-name", href: "#khach=" + encodeURIComponent(d.customer_id), text: d.customer_name }),
          el("div", { class: "crm-deal-value" }, el("strong", { text: fmt.money(d.value) }), el("button", { class: "crm-link", type: "button", text: "Sửa", "aria-label": "Sửa cơ hội của " + d.customer_name, onclick: () => editDeal(d, reload) })),
          el("p", { class: "ws-sub", text: d.note }),
          el("p", { class: "ws-sub", text: [d.owner_name, d.updated_at ? fmt.date(d.updated_at) : ""].filter(Boolean).join(" · ") }),
          move);
      };
      root.replaceChildren(el("section", { class: "ws-card" },
        head("Cơ hội bán hàng", `Đang theo ${sum(open, "count")} cơ hội, tổng ${fmt.money(sum(open, "total"))} mỗi tháng`),
        el("div", { class: "crm-board" }, ...r.columns.map((c) => el("section", { class: "crm-col is-" + c.stage, "aria-label": STAGE[c.stage] },
          el("header", {}, el("h3", { text: STAGE[c.stage] + " (" + c.count + ")" }), el("span", { class: "ws-sub", text: fmt.money(c.total) })),
          ...(c.deals.length ? c.deals.map(card) : [el("p", { class: "ws-sub", text: "Chưa có." })]))))));
    }

    // -------------------------------------------------------------- báo giá
    function quoteItem(q, reload) {
      const [label, tone] = QUOTE[q.status] || [q.status, ""];
      const message = errorLine();
      const tools = el("div", { class: "ws-actions" });
      if (q.can_download) {
        tools.append(el("a", { class: "ws-btn is-ghost", href: API + "/quotes/" + q.quote_id, text: "Tải DOCX" }));
        if (q.has_draft) tools.append(el("a", { class: "ws-btn is-ghost", href: API + "/quotes/" + q.quote_id + "?draft=true", text: "Tải email nháp" }));
      }
      if (q.mine && q.status === "approved") {
        const save = button("Lưu báo giá", () => busy(save, message, async () => {
          await post("/quotes", { customer_id: q.customer_id, items: q.lines.map((l) => ({ sku: l.sku, quantity: l.quantity })), discount: q.discount });
          ws.toast("Đã lưu báo giá.");
          reload();
        }));
        tools.append(save);
      }
      return el("article", { class: "ws-item" },
        el("div", { class: "ws-item-head" }, el("div", {}, el("a", { class: "crm-name", href: "#khach=" + encodeURIComponent(q.customer_id), text: q.customer_name }),
          el("p", { class: "ws-sub", text: [fmt.when(q.created_at), q.mine ? "" : q.requested_by_name].filter(Boolean).join(" · ") })), pill(label, tone)),
        el("p", { text: q.lines.map((l) => l.quantity + " × " + l.name).join(", ") }),
        el("p", {}, el("strong", { text: fmt.money(q.total) }), el("span", { class: "ws-sub", text: " · chiết khấu " + q.discount + "%" })),
        q.decision_note ? el("p", { class: "ws-sub", text: "Ghi chú duyệt: " + q.decision_note }) : null, message, tools.childNodes.length ? tools : null);
    }

    async function quotes(root) {
      root.replaceChildren(ws.skeleton(3));
      try {
        const r = await ws.api(API + "/board/quotes");
        root.replaceChildren(el("section", { class: "ws-card" }, head("Báo giá", r.count ? r.count + " báo giá" : null, button("Lập báo giá", () => go("bao-gia-moi"))),
          r.count ? el("div", {}, ...r.quotes.map((q) => quoteItem(q, () => quotes(root)))) : ws.empty("Chưa có báo giá nào. Bấm Lập báo giá để bắt đầu.")));
      } catch (e) { root.replaceChildren(ws.errorBox(e, () => quotes(root))); }
    }

    async function newQuote(root, preset) {
      root.replaceChildren(ws.skeleton(4));
      let price;
      let buyer = null;
      try {
        price = await ws.api(API + "/catalog");
        if (preset) buyer = (await ws.api(API + "/board/customers/" + encodeURIComponent(preset))).customer;
      } catch (e) { root.replaceChildren(ws.errorBox(e, () => newQuote(root, preset))); return; }
      const byName = new Map(price.items.map((i) => [i.sku, i]));
      const chosen = el("div", { "aria-live": "polite" });
      const q = el("input", { id: "nq-q", type: "search", autocomplete: "off", placeholder: "Gõ tên hoặc số điện thoại" });
      const found = el("div", { class: "crm-picks" });
      const rows = el("div", { class: "crm-lines" });
      const discount = el("input", { id: "nq-discount", type: "number", min: 0, max: price.maximum_discount, step: 1, inputmode: "numeric" });
      const hint = el("p", { class: "ws-sub", id: "nq-hint" });
      const totals = el("div", { class: "crm-totals", "aria-live": "polite" });
      const message = errorLine();
      const save = el("button", { class: "ws-btn", type: "submit", text: "Lưu báo giá" });
      const standard = () => (buyer ? price.discounts[buyer.tier] || 0 : 0);

      function pick(c) {
        buyer = c;
        q.value = "";
        found.replaceChildren();
        discount.value = standard();
        draw();
      }
      let seq = 0;
      let timer;
      q.oninput = () => {
        clearTimeout(timer);
        timer = setTimeout(async () => {
          const mine = ++seq;
          const term = q.value.trim();
          if (!term) { found.replaceChildren(); return; }
          try {
            const r = await ws.api(API + "/board/customers?" + new URLSearchParams({ query: term }));
            if (mine !== seq) return;
            found.replaceChildren(...r.customers.slice(0, 6).map((c) => el("button", { class: "ws-chip", type: "button", onclick: () => pick(c), text: c.name + " · " + c.phone })),
              button("Thêm khách mới", () => newCustomer(async (c) => pick((await ws.api(API + "/board/customers/" + c.customer_id)).customer)), true));
          } catch (e) { found.replaceChildren(ws.errorBox(e)); }
        }, 250);
      };

      function addRow() {
        const n = rows.childElementCount + 1;
        const item = el("select", { "aria-label": "Sản phẩm dòng " + n }, el("option", { value: "", text: "Chọn sản phẩm" }), ...price.items.map((i) => el("option", { value: i.sku, text: i.name + " · " + fmt.money(i.unit_price) })));
        const qty = el("input", { type: "number", min: 1, max: 10000, step: 1, value: 1, inputmode: "numeric", "aria-label": "Số lượng dòng " + n });
        const sum = el("span", { class: "crm-line-sum" });
        const row = el("div", { class: "crm-line" }, item, qty, sum, el("button", { class: "ws-iconbtn", type: "button", "aria-label": "Bỏ dòng này", text: "×", onclick: () => { row.remove(); if (!rows.childElementCount) addRow(); draw(); } }));
        row.read = () => ({ sku: item.value, quantity: Number(qty.value) });
        row.show = () => { const p = byName.get(item.value); sum.textContent = p && qty.value > 0 ? fmt.money(p.unit_price * qty.value) : ""; };
        item.onchange = qty.oninput = draw;
        rows.append(row);
      }

      /** Tạm tính ngay trên màn hình; server luôn tính lại từ bảng giá khi lưu. */
      function draw() {
        chosen.replaceChildren(buyer ? el("div", { class: "ws-note t-info crm-buyer" }, el("span", {}, el("strong", { text: buyer.name }), " · " + buyer.phone + " · hạng " + (TIER[buyer.tier] || buyer.tier)),
          button("Đổi khách", () => { buyer = null; draw(); q.focus(); }, true)) : field("nq-q", "Khách hàng", q));
        if (!buyer) chosen.append(found);
        else if (!buyer.email) chosen.append(el("p", { class: "ws-note t-warn", text: "Khách chưa có email nên sẽ không tạo được email nháp." }));
        for (const row of rows.children) row.show();
        const items = [...rows.children].map((r) => r.read()).filter((l) => l.sku && l.quantity > 0);
        const subtotal = items.reduce((a, l) => a + byName.get(l.sku).unit_price * l.quantity, 0);
        const pct = Number(discount.value || 0);
        const off = Math.round((subtotal * pct) / 100);
        const limit = Math.max(standard(), price.sales_limit);
        hint.textContent = `Hạng này được sẵn ${standard()}%. Trên ${limit}% cần trưởng phòng duyệt, tối đa ${price.maximum_discount}%.`;
        const line = (k, v, strong) => el("div", {}, el("span", { text: k }), el(strong ? "strong" : "span", { text: v }));
        totals.replaceChildren(line("Tạm tính", fmt.money(subtotal)), line("Chiết khấu " + pct + "%", "−" + fmt.money(off)), line("Khách trả", fmt.money(subtotal - off), true));
        save.textContent = pct > limit ? "Gửi duyệt chiết khấu" : "Lưu báo giá";
        return { items, pct };
      }
      discount.oninput = draw;

      const form = el("form", { class: "ws-card ws-form", novalidate: true }, head("Lập báo giá"), chosen,
        el("fieldset", { class: "crm-fieldset" }, el("legend", { text: "Sản phẩm" }), rows, button("Thêm sản phẩm", () => { addRow(); draw(); }, true)),
        field("nq-discount", "Chiết khấu (%)", discount), hint, totals, message, el("div", { class: "ws-actions" }, el("a", { class: "ws-btn is-ghost", href: "#bao-gia", text: "Huỷ" }), save));
      form.onsubmit = (event) => {
        event.preventDefault();
        busy(save, message, async () => {
          const { items, pct } = draw();
          if (!buyer) throw new Error("Chọn khách hàng trước.");
          if (!items.length || items.some((l) => !Number.isInteger(l.quantity))) throw new Error("Chọn ít nhất một sản phẩm với số lượng nguyên.");
          const r = await post("/quotes", { customer_id: buyer.customer_id, items, discount: pct });
          const text = { saved: "Đã lưu báo giá.", waiting_approval: "Đã gửi trưởng phòng duyệt chiết khấu.", rejected: "Mức chiết khấu này đã bị từ chối trước đó. Hãy giảm chiết khấu hoặc đổi số lượng." }[r.status];
          if (r.status === "rejected") throw new Error(text);
          ws.toast(text || "Đã gửi báo giá.");
          go("bao-gia");
        });
      };
      addRow();
      if (buyer) discount.value = standard(); else discount.value = 0;
      draw();
      root.replaceChildren(form);
    }

    return { customers, profile, deals, quotes, newQuote };
  };
})();
