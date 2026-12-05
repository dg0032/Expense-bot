const state = {
  pin: sessionStorage.getItem("expense_bot_pin") || "",
  currentMonth: "",
  latestMarkdown: "",
  categories: [],
  collapseOlderDays: false,
  txnById: {},
};

if ("serviceWorker" in navigator) {
  navigator.serviceWorker.register("/sw.js").catch(() => {});
}

async function apiFetch(url, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (state.pin) headers["X-App-Pin"] = state.pin;
  if (options.body && typeof options.body === "string" && !headers["Content-Type"]) {
    headers["Content-Type"] = "application/json";
  }
  const resp = await fetch(url, { ...options, headers });
  if (resp.status === 401) {
    document.getElementById("pinOverlay").classList.remove("hidden");
    throw new Error("PIN required");
  }
  if (!resp.ok) {
    const err = await resp.json().catch(() => ({ detail: "Request failed" }));
    throw new Error(err.detail || "Request failed");
  }
  return resp;
}

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function renderReportHTML(report) {
  const a = report.section_a;
  const snap = a.snapshot;
  const stbl = a.summary_table;
  const b = report.section_b;
  const c = report.section_c;
  const d = report.section_d;
  const e = report.section_e;
  const f = report.section_f;
  const g = report.section_g;

  const daysHtml =
    b.days.length === 0
      ? `<p class="muted">No transactions recorded for this month yet.</p>`
      : b.days
          .map((day, idx) => {
            const isRecent = day.tag === "Today" || day.tag === "Yesterday" || idx >= b.days.length - 2;
            const collapsed = state.collapseOlderDays && !isRecent;
            const tagBadge = day.tag
              ? `<span class="badge ${day.tag === "Today" ? "badge-today" : "badge-yesterday"}">${day.tag}</span>`
              : "";
            const rowsHtml = day.transactions
              .map((t) => {
                state.txnById[t.id] = t;
                const hl = t.is_highlighted ? "txn-highlighted" : "";
                const newBadge = t.is_highlighted ? `<span class="badge badge-new">NEW</span>` : "";
                const modeBadge =
                  t.payment_mode === "cash"
                    ? `<span class="badge badge-cash">Cash</span>`
                    : `<span class="badge badge-type">Bank/UPI</span>`;
                const typeBadge =
                  t.entry_type !== "actual_expense"
                    ? `<span class="badge badge-type">${escapeHtml(t.entry_type_label)}</span>`
                    : "";
                return `
                  <tr class="${hl}">
                    <td>
                      <strong>${escapeHtml(t.description)}</strong>${newBadge}
                      <div>${typeBadge}${modeBadge}</div>
                    </td>
                    <td>${escapeHtml(t.category)}</td>
                    <td class="num"><strong>${escapeHtml(t.amount_formatted)}</strong></td>
                    <td class="num">
                      <button class="btn-small" onclick="openEditModalById(${t.id})">Edit</button>
                    </td>
                  </tr>`;
              })
              .join("");

            return `
              <div class="day-card">
                <div class="day-card-header" onclick="this.nextElementSibling.classList.toggle('hidden')">
                  <span>${escapeHtml(day.display_date)}${tagBadge}</span>
                  <span>Subtotal: ${escapeHtml(day.expense_subtotal_formatted)} ▾</span>
                </div>
                <div class="${collapsed ? "hidden" : ""}">
                  <div class="table-scroll">
                    <table class="report-table">
                      <thead><tr><th>Entry</th><th>Category</th><th class="num">Amount</th><th class="num">Action</th></tr></thead>
                      <tbody>${rowsHtml}</tbody>
                    </table>
                  </div>
                  <div class="day-subtotal">Daily Expense Subtotal: ${escapeHtml(day.expense_subtotal_formatted)}</div>
                </div>
              </div>`;
          })
          .join("");

  const catRows = c.categories
    .map(
      (cat) => `
      <tr>
        <td>${escapeHtml(cat.category)}</td>
        <td class="num">${cat.count}</td>
        <td class="num">${cat.percent.toFixed(2)}%</td>
        <td class="num">${escapeHtml(cat.amount_formatted)}</td>
      </tr>`
    )
    .join("");

  const avgRows = d.averages
    .map(
      (avg) => `
      <tr>
        <td>${escapeHtml(avg.label)}</td>
        <td class="num"><strong>${escapeHtml(avg.amount_formatted)}</strong></td>
      </tr>`
    )
    .join("");

  const cashFlowRows = e.reconciliation_rows
    .map(
      (r) => `
      <tr class="${r.is_total ? "total-row" : ""}">
        <td>${escapeHtml(r.item)}</td>
        <td class="num">${escapeHtml(r.amount_formatted)}</td>
      </tr>`
    )
    .join("");

  const prepaidRows =
    f.items.length === 0
      ? `<tr><td colspan="5" class="muted">No prepaid/advance items recorded.</td></tr>`
      : f.items
          .map(
            (p) => `
            <tr>
              <td>${escapeHtml(p.item)}</td>
              <td class="num">${escapeHtml(p.amount_formatted)}</td>
              <td>${escapeHtml(p.payment_date)}</td>
              <td>${escapeHtml(p.validity_usage)}</td>
              <td>${escapeHtml(p.status)}</td>
            </tr>`
          )
          .join("");

  const adjRows =
    g.adjustments.length === 0
      ? `<tr><td colspan="3" class="muted">No balance-only reconciliation adjustments this month.</td></tr>`
      : g.adjustments
          .map(
            (adj) => `
            <tr>
              <td>${escapeHtml(adj.date)}</td>
              <td>${escapeHtml(adj.description)}</td>
              <td class="num">${escapeHtml(adj.amount_formatted)}</td>
            </tr>`
          )
          .join("");

  const notesHtml = g.notes.map((n) => `<p class="muted mt-sm">ℹ️ ${escapeHtml(n)}</p>`).join("");
  const sh = e.separate_holdings;

  return `
    <div class="report-wrap">
      <div class="report-header">
        <h2>Personal Expense Report — ${escapeHtml(report.month_label)}</h2>
        <span class="muted">${escapeHtml(report.generated_at_ist)}</span>
      </div>

      <div class="section-block">
        <h3>A. Monthly Expense Summary</h3>
        <div class="kpi-grid">
          <div class="kpi-card highlight"><div class="kpi-label">Total Monthly Expenses</div><div class="kpi-value">${escapeHtml(snap.total_monthly_expenses_formatted)}</div></div>
          <div class="kpi-card highlight"><div class="kpi-label">Bank Balance (${escapeHtml(snap.balance_status)})</div><div class="kpi-value">${escapeHtml(snap.estimated_bank_balance_formatted)}</div></div>
          <div class="kpi-card"><div class="kpi-label">Food Spending</div><div class="kpi-value">${escapeHtml(snap.food_spending_formatted)}</div></div>
          <div class="kpi-card"><div class="kpi-label">Coffee Spending</div><div class="kpi-value">${escapeHtml(snap.coffee_spending_formatted)}</div></div>
          <div class="kpi-card"><div class="kpi-label">Cashback Received</div><div class="kpi-value">${escapeHtml(snap.cashback_received_formatted)}</div></div>
          <div class="kpi-card"><div class="kpi-label">Period (${snap.expense_txn_count} txns)</div><div class="kpi-value" style="font-size:13px">${escapeHtml(snap.reporting_period)}</div></div>
        </div>
        <div class="table-scroll">
          <table class="report-table">
            <thead><tr><th>Financial Summary</th><th class="num">Amount</th></tr></thead>
            <tbody>
              <tr><td>Total Actual Expenses</td><td class="num">${escapeHtml(stbl.total_expenses_formatted)}</td></tr>
              <tr><td>Total Income</td><td class="num">${escapeHtml(stbl.total_income_formatted)}</td></tr>
              <tr><td>Cashback Received</td><td class="num">${escapeHtml(stbl.cashback_received_formatted)}</td></tr>
              <tr><td>Reimbursements</td><td class="num">${escapeHtml(stbl.reimbursements_formatted)}</td></tr>
              <tr><td>Prepaid / Advances Paid</td><td class="num">${escapeHtml(stbl.prepaid_paid_formatted)}</td></tr>
              <tr><td>Transfers & Investments</td><td class="num">${escapeHtml(stbl.transfers_investments_formatted)}</td></tr>
              <tr class="total-row"><td>Net Cash / Bank Reduction</td><td class="num">${escapeHtml(stbl.net_cash_reduction_formatted)}</td></tr>
            </tbody>
          </table>
        </div>
      </div>

      <div class="section-block">
        <div class="card-head-row">
          <h3>B. Daily Expense Entries</h3>
          <button class="btn-small" onclick="toggleOlderDays()">${state.collapseOlderDays ? "Expand All Days" : "Compact Older Days"}</button>
        </div>
        ${daysHtml}
      </div>

      <div class="section-block">
        <h3>C. Category-wise Breakdown</h3>
        <div class="table-scroll">
          <table class="report-table">
            <thead><tr><th>Category</th><th class="num">Txns</th><th class="num">Share</th><th class="num">Amount</th></tr></thead>
            <tbody>
              ${catRows}
              <tr class="total-row">
                <td>Total Expenses</td>
                <td class="num">${snap.expense_txn_count}</td>
                <td class="num">100.00%</td>
                <td class="num">${escapeHtml(c.total_expenses_formatted)}</td>
              </tr>
            </tbody>
          </table>
        </div>
      </div>

      <div class="section-block">
        <h3>D. Daily Averages</h3>
        <p class="muted" style="margin-bottom:8px">Calculated over <strong>${d.elapsed_days} elapsed calendar day(s)</strong> (${escapeHtml(d.calendar_period)}).${d.bank_charges_excluded > 0 ? ` Bank charges excluded: ${escapeHtml(d.bank_charges_excluded_formatted)}.` : ""}</p>
        <div class="table-scroll">
          <table class="report-table">
            <thead><tr><th>Metric</th><th class="num">Amount / Day</th></tr></thead>
            <tbody>${avgRows}</tbody>
          </table>
        </div>
      </div>

      <div class="section-block">
        <h3>E. Cash Flow and Estimated Balance</h3>
        <div class="table-scroll">
          <table class="report-table">
            <thead><tr><th>Line Item</th><th class="num">Amount</th></tr></thead>
            <tbody>${cashFlowRows}</tbody>
          </table>
        </div>
        <div class="holdings-row">
          <div class="holding-pill">💵 Cash Held: <strong>${escapeHtml(sh.cash_held_formatted)}</strong> <span class="muted">(Cash spent: ${escapeHtml(sh.cash_expenses_formatted)})</span></div>
          <div class="holding-pill">📈 Stock / Investments: <strong>${escapeHtml(sh.stock_investments_formatted)}</strong> <span class="muted">(Added this month: ${escapeHtml(sh.investments_added_this_month_formatted)})</span></div>
        </div>
      </div>

      <div class="section-block">
        <h3>F. Prepaid / Advance Tracker</h3>
        <div class="table-scroll">
          <table class="report-table">
            <thead><tr><th>Item</th><th class="num">Amount</th><th>Paid</th><th>Validity / Usage</th><th>Status</th></tr></thead>
            <tbody>${prepaidRows}</tbody>
          </table>
        </div>
      </div>

      <div class="section-block">
        <h3>G. Balance-only Adjustments</h3>
        <div class="table-scroll">
          <table class="report-table">
            <thead><tr><th>Date</th><th>Description</th><th class="num">Amount</th></tr></thead>
            <tbody>
              ${adjRows}
              <tr class="total-row"><td colspan="2">Net Balance-only Adjustment</td><td class="num">${escapeHtml(g.net_adjustment_formatted)}</td></tr>
            </tbody>
          </table>
        </div>
        ${notesHtml}
      </div>
    </div>`;
}

function appendUserBubble(text) {
  const feed = document.getElementById("chatFeed");
  const div = document.createElement("div");
  div.className = "msg-user";
  div.textContent = text;
  feed.appendChild(div);
  div.scrollIntoView({ behavior: "smooth", block: "end" });
}

function appendBotPayload(payload) {
  const feed = document.getElementById("chatFeed");
  const wrap = document.createElement("div");
  wrap.className = "msg-bot";

  if (payload.markdown) state.latestMarkdown = payload.markdown;

  let html = "";
  if (payload.notice) {
    html += `<div class="bot-notice"><span>✓ ${escapeHtml(payload.notice)}</span>`;
    if (payload.export_url) {
      html += `<button class="btn-small inline-btn" onclick="downloadExcel('${escapeHtml(payload.month_key)}')">Download ${escapeHtml(payload.export_filename)}</button>`;
    }
    html += `</div>`;
  }

  if (payload.type === "reconcile_prompt") {
    html += `
      <div class="reconcile-box">
        <div>${escapeHtml(payload.markdown)}</div>
        <div class="reconcile-actions">
          <button class="btn-primary" onclick="submitReconcile('${payload.month_key}', ${payload.actual}, 'adjustment')">Record Balance-Only Adjustment (Section G)</button>
          <button class="btn-secondary" onclick="submitReconcile('${payload.month_key}', ${payload.actual}, 'confirm_only')">Confirm Balance Without Adjustment</button>
        </div>
      </div>`;
  } else if (payload.report) {
    html += renderReportHTML(payload.report);
  } else if (payload.markdown) {
    html += `<pre style="white-space:pre-wrap;font-family:inherit;font-size:13px">${escapeHtml(payload.markdown)}</pre>`;
  }

  wrap.innerHTML = html;
  feed.appendChild(wrap);
  wrap.scrollIntoView({ behavior: "smooth", block: "start" });
}

window.toggleOlderDays = () => {
  state.collapseOlderDays = !state.collapseOlderDays;
  loadCurrentReportIntoFeed(false);
};

window.submitReconcile = async (monthKey, actualBalance, mode) => {
  try {
    const resp = await apiFetch("/api/chat/reconcile", {
      method: "POST",
      body: JSON.stringify({ month_key: monthKey, actual_balance: actualBalance, mode }),
    });
    const data = await resp.json();
    appendBotPayload(data);
    await refreshAuxiliaryViews();
  } catch (err) {
    alert(err.message);
  }
};

window.openEditModalById = (id) => {
  const txn = state.txnById[id];
  if (!txn) return;
  document.getElementById("editTxnId").value = txn.id;
  document.getElementById("editTxnIdLabel").textContent = `#${txn.id}`;
  document.getElementById("editDate").value = txn.txn_date;
  document.getElementById("editType").value = txn.entry_type;
  document.getElementById("editCategory").value = txn.category;
  document.getElementById("editMode").value = txn.payment_mode;
  document.getElementById("editAmount").value = txn.amount;
  document.getElementById("editDescription").value = txn.description;
  document.getElementById("editModal").classList.remove("hidden");
};

async function loadMonths() {
  const resp = await apiFetch("/api/months");
  const data = await resp.json();
  if (!state.currentMonth) state.currentMonth = data.current_month;

  const sel = document.getElementById("monthSelector");
  sel.innerHTML = data.months
    .map((m) => `<option value="${m.month_key}" ${m.month_key === state.currentMonth ? "selected" : ""}>${m.month_key}</option>`)
    .join("");

  const archList = document.getElementById("monthsArchiveList");
  archList.innerHTML = data.months
    .map(
      (m) => `
      <div class="list-item">
        <div>
          <strong>${m.month_key}</strong>
          <div class="muted">${m.generated_at ? "Archived: " + m.generated_at.slice(0, 16) : "Ready to export"}</div>
        </div>
        <button class="btn-excel" onclick="downloadExcel('${m.month_key}')">📥 .xlsx</button>
      </div>`
    )
    .join("");
}

window.downloadExcel = async (mk) => {
  const month = mk || state.currentMonth;
  try {
    const resp = await apiFetch(`/api/export/${month}`);
    const blob = await resp.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `Expense_Report_${month}.xlsx`;
    a.click();
    URL.revokeObjectURL(url);
  } catch (err) {
    alert(err.message);
  }
};

async function loadCategories() {
  const resp = await apiFetch("/api/categories");
  state.categories = await resp.json();
  const options = state.categories.map((c) => `<option value="${escapeHtml(c.name)}">${escapeHtml(c.name)}</option>`).join("");
  document.getElementById("manCategory").innerHTML = options;
  document.getElementById("editCategory").innerHTML = options;
  document.getElementById("recCategory").innerHTML = options;
  document.getElementById("catTags").innerHTML = state.categories
    .map((c) => `<span class="tag-pill">${escapeHtml(c.name)}${c.exclude_from_avg ? " (excl. avg)" : ""}</span>`)
    .join("");
}

async function loadCurrentReportIntoFeed(clearFeed = false) {
  const resp = await apiFetch(`/api/report/${state.currentMonth}`);
  const data = await resp.json();
  if (clearFeed) document.getElementById("chatFeed").innerHTML = "";
  appendBotPayload({ notice: `Report for ${state.currentMonth}`, report: data.report, markdown: data.markdown });
}

async function loadChatHistory() {
  const resp = await apiFetch("/api/chat/history?limit=12");
  const history = await resp.json();
  const feed = document.getElementById("chatFeed");
  feed.innerHTML = "";
  if (history.length === 0) {
    await loadCurrentReportIntoFeed(false);
    return;
  }
  for (const msg of history) {
    if (msg.role === "user") {
      appendUserBubble(msg.content);
    } else {
      appendBotPayload({ ...msg.meta, markdown: msg.content });
    }
  }
}

async function refreshAuxiliaryViews() {
  await loadMonths();
  const [prepaidResp, recResp, auditResp] = await Promise.all([
    apiFetch("/api/prepaid"),
    apiFetch("/api/recurring"),
    apiFetch("/api/audit?limit=30"),
  ]);
  const prepaids = await prepaidResp.json();
  const recs = await recResp.json();
  const audits = await auditResp.json();

  document.getElementById("prepaidControlList").innerHTML =
    prepaids.length === 0
      ? `<p class="muted">No prepaid items yet.</p>`
      : prepaids
          .map(
            (p) => `
          <div class="list-item">
            <div>
              <strong>${escapeHtml(p.item)}</strong> (₹${Number(p.amount).toFixed(2)})
              <div class="muted">${p.payment_date} • ${escapeHtml(p.validity_usage)} • ${p.status}</div>
            </div>
            <select onchange="updatePrepaidStatus(${p.id}, this.value)">
              <option value="Active" ${p.status === "Active" ? "selected" : ""}>Active</option>
              <option value="Used" ${p.status === "Used" ? "selected" : ""}>Used</option>
              <option value="Expired" ${p.status === "Expired" ? "selected" : ""}>Expired</option>
            </select>
          </div>`
          )
          .join("");

  document.getElementById("recurringList").innerHTML =
    recs.length === 0
      ? `<p class="muted">No templates yet.</p>`
      : recs
          .map(
            (r) => `
          <div class="list-item">
            <div><strong>${escapeHtml(r.title)}</strong> — ₹${Number(r.amount).toFixed(2)} (${escapeHtml(r.category)})</div>
            <div style="display:flex;gap:6px">
              <button class="btn-small" onclick="logRecurring(${r.id})">Log Today</button>
              <button class="btn-small" onclick="deleteRecurring(${r.id})">✕</button>
            </div>
          </div>`
          )
          .join("");

  document.getElementById("auditList").innerHTML = audits
    .map(
      (a) => `
      <div class="list-item">
        <div><strong>${a.action}</strong> ${a.table_name} #${a.record_id} — ${escapeHtml(a.reason)}</div>
        <span class="muted">${a.created_at.slice(0, 19).replace("T", " ")}</span>
      </div>`
    )
    .join("");
}

window.updatePrepaidStatus = async (id, status) => {
  await apiFetch(`/api/prepaid/${id}`, { method: "PATCH", body: JSON.stringify({ status }) });
  await refreshAuxiliaryViews();
  await loadCurrentReportIntoFeed(false);
};

window.logRecurring = async (id) => {
  const resp = await apiFetch(`/api/recurring/${id}/log`, { method: "POST" });
  const data = await resp.json();
  appendBotPayload({ notice: "Logged recurring item.", report: data.report, markdown: data.markdown });
  await refreshAuxiliaryViews();
};

window.deleteRecurring = async (id) => {
  await apiFetch(`/api/recurring/${id}`, { method: "DELETE" });
  await refreshAuxiliaryViews();
};

async function initApp() {
  try {
    const authResp = await fetch("/api/auth/status");
    const auth = await authResp.json();
    if (auth.pin_enabled && !state.pin) {
      document.getElementById("pinOverlay").classList.remove("hidden");
      return;
    }
    const todayIso = new Date(Date.now() + 5.5 * 3600 * 1000).toISOString().slice(0, 10);
    document.getElementById("manDate").value = todayIso;

    await loadMonths();
    await loadCategories();
    await loadChatHistory();
    await refreshAuxiliaryViews();
    const setResp = await apiFetch("/api/settings");
    const setData = await setResp.json();
    document.getElementById("settingsStatus").textContent = `PIN: ${setData.pin_enabled ? "Enabled" : "Off"} | Gemini AI Fallback: ${setData.gemini_configured ? "Configured" : "Off (using local parser)"}`;
  } catch (err) {
    console.error(err);
  }
}

// Event Listeners
document.getElementById("pinSubmitBtn").addEventListener("click", async () => {
  const pin = document.getElementById("pinInput").value.trim();
  const resp = await fetch("/api/auth/verify", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ pin }),
  });
  if (!resp.ok) {
    document.getElementById("pinError").textContent = "Incorrect PIN.";
    return;
  }
  state.pin = pin;
  sessionStorage.setItem("expense_bot_pin", pin);
  document.getElementById("pinOverlay").classList.add("hidden");
  initApp();
});

document.querySelectorAll(".nav-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".nav-btn").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
    btn.classList.add("active");
    document.getElementById(`tab-${btn.dataset.tab}`).classList.add("active");
  });
});

document.getElementById("monthSelector").addEventListener("change", async (e) => {
  state.currentMonth = e.target.value;
  await loadCurrentReportIntoFeed(false);
});

document.getElementById("topDownloadExcelBtn").addEventListener("click", () => downloadExcel(state.currentMonth));

document.getElementById("chatForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const input = document.getElementById("chatInput");
  const text = input.value.trim();
  if (!text) return;
  input.value = "";
  appendUserBubble(text);
  try {
    const resp = await apiFetch("/api/chat", {
      method: "POST",
      body: JSON.stringify({ message: text, month_key: state.currentMonth }),
    });
    const data = await resp.json();
    if (data.month_key) state.currentMonth = data.month_key;
    appendBotPayload(data);
    await refreshAuxiliaryViews();
  } catch (err) {
    appendBotPayload({ markdown: `Error: ${err.message}` });
  }
});

document.querySelectorAll(".chip[data-template]").forEach((btn) => {
  btn.addEventListener("click", () => {
    const input = document.getElementById("chatInput");
    if (!input.value.trim()) {
      input.value = btn.dataset.template.trimStart();
    } else {
      input.value = input.value.trim() + btn.dataset.template;
    }
    input.focus();
  });
});

document.querySelectorAll(".chip[data-cmd]").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.getElementById("chatInput").value = btn.dataset.cmd;
    document.getElementById("chatForm").dispatchEvent(new Event("submit"));
  });
});

document.getElementById("copyReportBtn").addEventListener("click", async () => {
  if (!state.latestMarkdown) return;
  await navigator.clipboard.writeText(state.latestMarkdown);
  alert("Full 7-section Markdown report copied!");
});

document.getElementById("voiceBtn").addEventListener("click", () => {
  const SR = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SR) {
    alert("Voice input is not supported in this browser.");
    return;
  }
  const recog = new SR();
  recog.lang = "en-IN";
  recog.onresult = (evt) => {
    document.getElementById("chatInput").value = evt.results[0][0].transcript;
    document.getElementById("chatInput").focus();
  };
  recog.start();
});

document.getElementById("manType").addEventListener("change", (e) => {
  document.getElementById("manValidityWrap").classList.toggle("hidden", e.target.value !== "prepaid");
});

document.getElementById("manualForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const payload = {
    txn_date: document.getElementById("manDate").value,
    amount: parseFloat(document.getElementById("manAmount").value),
    entry_type: document.getElementById("manType").value,
    payment_mode: document.getElementById("manMode").value,
    category: document.getElementById("manCategory").value,
    description: document.getElementById("manDesc").value,
    validity_usage: document.getElementById("manValidity").value,
  };
  const resp = await apiFetch("/api/transactions", { method: "POST", body: JSON.stringify(payload) });
  const data = await resp.json();
  document.getElementById("manAmount").value = "";
  document.getElementById("manDesc").value = "";
  appendBotPayload({ notice: "Added manually.", report: data.report, markdown: data.markdown });
  await refreshAuxiliaryViews();
  alert("Transaction added & report updated!");
});

document.getElementById("balanceForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const b = document.getElementById("openBankInput").value;
  const c = document.getElementById("openCashInput").value;
  const i = document.getElementById("openInvInput").value;
  const payload = {
    opening_bank_balance: b !== "" ? parseFloat(b) : null,
    opening_cash_held: c !== "" ? parseFloat(c) : null,
    opening_investments: i !== "" ? parseFloat(i) : null,
  };
  const resp = await apiFetch(`/api/balances/${state.currentMonth}`, { method: "POST", body: JSON.stringify(payload) });
  const data = await resp.json();
  appendBotPayload({ notice: "Updated opening balances.", report: data.report, markdown: data.markdown });
  alert("Opening balances saved!");
});

document.getElementById("reconcileQuickForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const val = document.getElementById("actualBalInput").value;
  document.getElementById("chatInput").value = `actual balance ${val}`;
  document.querySelector('.nav-btn[data-tab="chat"]').click();
  document.getElementById("chatForm").dispatchEvent(new Event("submit"));
});

document.getElementById("closeEditModal").addEventListener("click", () => {
  document.getElementById("editModal").classList.add("hidden");
});

document.getElementById("editForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const id = document.getElementById("editTxnId").value;
  const payload = {
    txn_date: document.getElementById("editDate").value,
    entry_type: document.getElementById("editType").value,
    category: document.getElementById("editCategory").value,
    payment_mode: document.getElementById("editMode").value,
    amount: parseFloat(document.getElementById("editAmount").value),
    description: document.getElementById("editDescription").value,
  };
  const resp = await apiFetch(`/api/transactions/${id}`, { method: "PUT", body: JSON.stringify(payload) });
  const data = await resp.json();
  document.getElementById("editModal").classList.add("hidden");
  appendBotPayload({ notice: `Updated #${id} in place.`, report: data.report, markdown: data.markdown });
  await refreshAuxiliaryViews();
});

document.getElementById("deleteTxnBtn").addEventListener("click", async () => {
  const id = document.getElementById("editTxnId").value;
  if (!confirm(`Delete transaction #${id}?`)) return;
  const resp = await apiFetch(`/api/transactions/${id}`, { method: "DELETE" });
  const data = await resp.json();
  document.getElementById("editModal").classList.add("hidden");
  appendBotPayload({ notice: `Deleted #${id}.`, report: data.report, markdown: data.markdown });
  await refreshAuxiliaryViews();
});

document.getElementById("recurringForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  await apiFetch("/api/recurring", {
    method: "POST",
    body: JSON.stringify({
      title: document.getElementById("recTitle").value,
      amount: parseFloat(document.getElementById("recAmount").value),
      category: document.getElementById("recCategory").value,
    }),
  });
  document.getElementById("recTitle").value = "";
  document.getElementById("recAmount").value = "";
  await refreshAuxiliaryViews();
});

document.getElementById("catForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  await apiFetch("/api/categories", {
    method: "POST",
    body: JSON.stringify({ name: document.getElementById("newCatName").value }),
  });
  document.getElementById("newCatName").value = "";
  await loadCategories();
});

document.getElementById("settingsForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const pin = document.getElementById("setPinInput").value.trim();
  const gem = document.getElementById("setGeminiInput").value.trim();
  const payload = {};
  if (pin) payload.pin = pin;
  if (gem) payload.gemini_api_key = gem;
  await apiFetch("/api/settings", { method: "POST", body: JSON.stringify(payload) });
  if (pin) {
    state.pin = pin;
    sessionStorage.setItem("expense_bot_pin", pin);
  }
  document.getElementById("setPinInput").value = "";
  document.getElementById("setGeminiInput").value = "";
  alert("Settings saved!");
  initApp();
});

document.getElementById("clearPinBtn").addEventListener("click", async () => {
  await apiFetch("/api/settings", { method: "POST", body: JSON.stringify({ clear_pin: true }) });
  state.pin = "";
  sessionStorage.removeItem("expense_bot_pin");
  alert("PIN disabled.");
  initApp();
});

document.getElementById("refreshAuditBtn").addEventListener("click", refreshAuxiliaryViews);

document.getElementById("backupBtn").addEventListener("click", async (e) => {
  e.preventDefault();
  try {
    const resp = await apiFetch("/api/backup");
    const blob = await resp.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `expense_backup_${new Date().toISOString().slice(0, 10)}.json`;
    a.click();
    URL.revokeObjectURL(url);
  } catch (err) {
    alert(err.message);
  }
});

initApp();
