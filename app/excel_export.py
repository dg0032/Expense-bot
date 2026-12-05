"""Detailed multi-sheet monthly Excel (.xlsx) generator with formulas and charts."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.chart import BarChart, LineChart, Reference
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from app.config import ENTRY_TYPE_LABELS, EXPORTS_DIR, ensure_directories, now_ist
from app.ledger import generate_monthly_report_data

INR_FMT = '"₹"#,##0.00'
PCT_FMT = "0.00%"

HEADER_FILL = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
SUBHEADER_FILL = PatternFill(start_color="334155", end_color="334155", fill_type="solid")
ACCENT_FILL = PatternFill(start_color="EFF6FF", end_color="EFF6FF", fill_type="solid")
TOTAL_FILL = PatternFill(start_color="E2E8F0", end_color="E2E8F0", fill_type="solid")
ZEBRA_FILL = PatternFill(start_color="F8FAFC", end_color="F8FAFC", fill_type="solid")

TITLE_FONT = Font(name="Calibri", size=16, bold=True, color="0F172A")
SUBTITLE_FONT = Font(name="Calibri", size=10, italic=True, color="475569")
SEC_FONT = Font(name="Calibri", size=12, bold=True, color="1E3A8A")
HEADER_FONT = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
BOLD_FONT = Font(name="Calibri", size=10, bold=True, color="0F172A")
REGULAR_FONT = Font(name="Calibri", size=10, color="1E293B")

THIN_BORDER = Border(
    left=Side(style="thin", color="CBD5E1"),
    right=Side(style="thin", color="CBD5E1"),
    top=Side(style="thin", color="CBD5E1"),
    bottom=Side(style="thin", color="CBD5E1"),
)


def _style_header_row(ws, row_idx: int, col_count: int) -> None:
    for col in range(1, col_count + 1):
        cell = ws.cell(row=row_idx, column=col)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(horizontal="center" if col > 1 else "left", vertical="center")
        cell.border = THIN_BORDER
    ws.row_dimensions[row_idx].height = 22


def _auto_fit_columns(ws, min_width: int = 12, max_width: int = 44) -> None:
    for col in ws.columns:
        max_len = 0
        col_letter = get_column_letter(col[0].column)
        for cell in col:
            val = str(cell.value or "")
            if val.startswith("="):
                val = "₹1,00,000.00"
            if len(val) > max_len:
                max_len = len(val)
        ws.column_dimensions[col_letter].width = max(min_width, min(max_len + 4, max_width))


def build_monthly_excel(
    conn: sqlite3.Connection,
    month_key: str,
    output_path: Path | None = None,
) -> Path:
    """Generate a formatted multi-sheet .xlsx workbook for the specified YYYY-MM month."""
    ensure_directories()
    report = generate_monthly_report_data(conn, month_key=month_key)
    target = output_path or (EXPORTS_DIR / f"Expense_Report_{month_key}.xlsx")
    target.parent.mkdir(parents=True, exist_ok=True)

    wb = Workbook()

    # Fetch raw transactions for Sheet 4 (Transactions) first so we know exact row range for SUMIFS
    txns = [
        dict(r)
        for r in conn.execute(
            """
            SELECT * FROM transactions
            WHERE month_key = ? AND is_deleted = 0
            ORDER BY txn_date ASC, id ASC
            """,
            (month_key,),
        ).fetchall()
    ]
    txn_last_row = max(2, len(txns) + 1)

    # ------------------------------------------------------------------
    # Sheet 1: Summary & Cash Flow (Sections A, D, E)
    # ------------------------------------------------------------------
    ws_sum = wb.active
    ws_sum.title = "Summary & Cash Flow"
    ws_sum.views.sheetView[0].showGridLines = True

    ws_sum["A1"] = f"Personal Expense Report — {report['month_label']}"
    ws_sum["A1"].font = TITLE_FONT
    ws_sum["A2"] = f"Reporting Period: {report['reporting_period']} | Generated: {report['generated_at_ist']}"
    ws_sum["A2"].font = SUBTITLE_FONT

    # Section A: Snapshot KPIs
    ws_sum["A4"] = "A. Monthly Expense Summary"
    ws_sum["A4"].font = SEC_FONT

    ws_sum["A5"], ws_sum["B5"] = "Key Metric", "Value"
    _style_header_row(ws_sum, 5, 2)

    snap = report["section_a"]["snapshot"]
    stbl = report["section_a"]["summary_table"]
    kpi_rows = [
        ("Total Monthly Expenses", snap["total_monthly_expenses"], True, INR_FMT),
        (f"Bank Balance ({snap['balance_status']})", snap["estimated_bank_balance"], True, INR_FMT),
        ("Food Spending", snap["food_spending"], False, INR_FMT),
        ("Coffee Spending", snap["coffee_spending"], False, INR_FMT),
        ("Cashback Received", snap["cashback_received"], False, INR_FMT),
        ("Reporting Period", snap["reporting_period"], False, "@"),
        ("Number of Expense Transactions", snap["expense_txn_count"], False, "0"),
        ("Total Income", stbl["total_income"], False, INR_FMT),
        ("Prepaid / Advances Paid", stbl["prepaid_paid"], False, INR_FMT),
        ("Transfers & Investments", stbl["transfers_investments"], False, INR_FMT),
        ("Net Cash / Bank Reduction", stbl["net_cash_reduction"], True, INR_FMT),
    ]
    r_idx = 6
    for label, val, is_bold, num_fmt in kpi_rows:
        c1 = ws_sum.cell(row=r_idx, column=1, value=label)
        c2 = ws_sum.cell(row=r_idx, column=2, value=val)
        c1.font = BOLD_FONT if is_bold else REGULAR_FONT
        c2.font = BOLD_FONT if is_bold else REGULAR_FONT
        c2.number_format = num_fmt
        c2.alignment = Alignment(horizontal="right")
        fill = TOTAL_FILL if is_bold else (ZEBRA_FILL if r_idx % 2 == 0 else PatternFill(fill_type=None))
        if fill.fill_type:
            c1.fill = fill
            c2.fill = fill
        c1.border = THIN_BORDER
        c2.border = THIN_BORDER
        r_idx += 1

    # Section D: Daily Averages
    r_idx += 1
    ws_sum.cell(row=r_idx, column=1, value=f"D. Daily Averages ({report['section_d']['elapsed_days']} Calendar Days)").font = SEC_FONT
    r_idx += 1
    ws_sum.cell(row=r_idx, column=1, value="Average Metric")
    ws_sum.cell(row=r_idx, column=2, value="Amount / Day")
    _style_header_row(ws_sum, r_idx, 2)
    r_idx += 1
    for avg in report["section_d"]["averages"]:
        c1 = ws_sum.cell(row=r_idx, column=1, value=avg["label"])
        c2 = ws_sum.cell(row=r_idx, column=2, value=avg["amount"])
        c1.font = REGULAR_FONT
        c2.font = BOLD_FONT
        c2.number_format = INR_FMT
        c2.alignment = Alignment(horizontal="right")
        c1.border = THIN_BORDER
        c2.border = THIN_BORDER
        r_idx += 1

    # Section E: Cash Flow & Estimated Balance
    r_idx += 1
    ws_sum.cell(row=r_idx, column=1, value="E. Cash Flow and Estimated Balance").font = SEC_FONT
    r_idx += 1
    ws_sum.cell(row=r_idx, column=1, value="Cash Flow Line Item")
    ws_sum.cell(row=r_idx, column=2, value="Amount")
    _style_header_row(ws_sum, r_idx, 2)
    r_idx += 1
    for item in report["section_e"]["reconciliation_rows"]:
        is_tot = bool(item.get("is_total"))
        c1 = ws_sum.cell(row=r_idx, column=1, value=item["item"])
        c2 = ws_sum.cell(row=r_idx, column=2, value=item["amount"])
        c1.font = BOLD_FONT if is_tot else REGULAR_FONT
        c2.font = BOLD_FONT if is_tot else REGULAR_FONT
        c2.number_format = INR_FMT
        c2.alignment = Alignment(horizontal="right")
        if is_tot:
            c1.fill = TOTAL_FILL
            c2.fill = TOTAL_FILL
        c1.border = THIN_BORDER
        c2.border = THIN_BORDER
        r_idx += 1

    sh = report["section_e"]["separate_holdings"]
    r_idx += 1
    for lbl, val in [
        ("Separate Holding: Cash Held", sh["cash_held"]),
        ("Cash Expenses Paid via Cash", sh["cash_expenses"]),
        ("Separate Holding: Stock / Investments", sh["stock_investments"]),
    ]:
        c1 = ws_sum.cell(row=r_idx, column=1, value=lbl)
        c2 = ws_sum.cell(row=r_idx, column=2, value=val)
        c1.font = BOLD_FONT
        c2.font = BOLD_FONT
        c2.number_format = INR_FMT
        c2.alignment = Alignment(horizontal="right")
        c1.fill = ACCENT_FILL
        c2.fill = ACCENT_FILL
        c1.border = THIN_BORDER
        c2.border = THIN_BORDER
        r_idx += 1

    _auto_fit_columns(ws_sum, min_width=18, max_width=52)

    # ------------------------------------------------------------------
    # Sheet 2: Category Breakdown (Section C with live SUMIFS + Chart)
    # ------------------------------------------------------------------
    ws_cat = wb.create_sheet(title="Category Breakdown")
    ws_cat["A1"] = f"C. Category-wise Breakdown — {report['month_label']}"
    ws_cat["A1"].font = TITLE_FONT

    headers_cat = ["Category", "Transactions", "Amount (₹)", "Share %"]
    for idx, h in enumerate(headers_cat, start=1):
        ws_cat.cell(row=3, column=idx, value=h)
    _style_header_row(ws_cat, 3, len(headers_cat))

    cats = report["section_c"]["categories"]
    cat_start_row = 4
    cat_end_row = cat_start_row + len(cats) - 1
    total_row = cat_end_row + 1

    for i, cat in enumerate(cats):
        r = cat_start_row + i
        c_name = ws_cat.cell(row=r, column=1, value=cat["category"])
        c_cnt = ws_cat.cell(
            row=r,
            column=2,
            value=f'=COUNTIFS(Transactions!$D$2:$D${txn_last_row},"Expense",Transactions!$E$2:$E${txn_last_row},A{r})',
        )
        c_amt = ws_cat.cell(
            row=r,
            column=3,
            value=f'=SUMIFS(Transactions!$G$2:$G${txn_last_row},Transactions!$D$2:$D${txn_last_row},"Expense",Transactions!$E$2:$E${txn_last_row},A{r})',
        )
        c_pct = ws_cat.cell(
            row=r,
            column=4,
            value=f"=IF($C${total_row}>0,C{r}/$C${total_row},0)",
        )
        c_name.font = REGULAR_FONT
        c_cnt.font = REGULAR_FONT
        c_amt.font = REGULAR_FONT
        c_pct.font = REGULAR_FONT
        c_cnt.number_format = "0"
        c_amt.number_format = INR_FMT
        c_pct.number_format = PCT_FMT
        for c in (c_name, c_cnt, c_amt, c_pct):
            c.border = THIN_BORDER
            if i % 2 == 1:
                c.fill = ZEBRA_FILL

    ws_cat.cell(row=total_row, column=1, value="Total Expenses").font = BOLD_FONT
    ws_cat.cell(row=total_row, column=2, value=f"=SUM(B{cat_start_row}:B{cat_end_row})").font = BOLD_FONT
    ws_cat.cell(row=total_row, column=2).number_format = "0"
    ws_cat.cell(row=total_row, column=3, value=f"=SUM(C{cat_start_row}:C{cat_end_row})").font = BOLD_FONT
    ws_cat.cell(row=total_row, column=3).number_format = INR_FMT
    ws_cat.cell(row=total_row, column=4, value=f"=SUM(D{cat_start_row}:D{cat_end_row})").font = BOLD_FONT
    ws_cat.cell(row=total_row, column=4).number_format = PCT_FMT
    for col in range(1, 5):
        cell = ws_cat.cell(row=total_row, column=col)
        cell.fill = TOTAL_FILL
        cell.border = THIN_BORDER

    if len(cats) > 0:
        chart = BarChart()
        chart.type = "col"
        chart.style = 10
        chart.title = "Expenses by Category"
        chart.y_axis.title = "Amount (₹)"
        data_ref = Reference(ws_cat, min_col=3, min_row=3, max_row=cat_end_row)
        cats_ref = Reference(ws_cat, min_col=1, min_row=cat_start_row, max_row=cat_end_row)
        chart.add_data(data_ref, titles_from_data=True)
        chart.set_categories(cats_ref)
        chart.legend = None
        chart.width = 18
        chart.height = 10
        ws_cat.add_chart(chart, "F3")

    _auto_fit_columns(ws_cat)

    # ------------------------------------------------------------------
    # Sheet 3: Daily Breakdown (Section B Summary + Trend Chart)
    # ------------------------------------------------------------------
    ws_day = wb.create_sheet(title="Daily Breakdown")
    ws_day["A1"] = f"B. Daily Expense Summary — {report['month_label']}"
    ws_day["A1"].font = TITLE_FONT

    day_headers = ["Date", "Day Label", "Expense Subtotal (₹)", "All Entries"]
    for idx, h in enumerate(day_headers, start=1):
        ws_day.cell(row=3, column=idx, value=h)
    _style_header_row(ws_day, 3, len(day_headers))

    days = report["section_b"]["days"]
    d_row = 4
    for i, d_grp in enumerate(days):
        ws_day.cell(row=d_row, column=1, value=d_grp["date"]).border = THIN_BORDER
        ws_day.cell(row=d_row, column=2, value=d_grp["display_date"] + (f" ({d_grp['tag']})" if d_grp["tag"] else "")).border = THIN_BORDER
        c_sub = ws_day.cell(
            row=d_row,
            column=3,
            value=f'=SUMIFS(Transactions!$G$2:$G${txn_last_row},Transactions!$B$2:$B${txn_last_row},A{d_row},Transactions!$D$2:$D${txn_last_row},"Expense")',
        )
        c_sub.number_format = INR_FMT
        c_sub.border = THIN_BORDER
        c_cnt = ws_day.cell(
            row=d_row,
            column=4,
            value=f'=COUNTIF(Transactions!$B$2:$B${txn_last_row},A{d_row})',
        )
        c_cnt.number_format = "0"
        c_cnt.border = THIN_BORDER
        d_row += 1

    if days:
        line = LineChart()
        line.title = "Daily Expense Trend"
        line.style = 10
        line.y_axis.title = "Amount (₹)"
        data_ref = Reference(ws_day, min_col=3, min_row=3, max_row=d_row - 1)
        cats_ref = Reference(ws_day, min_col=1, min_row=4, max_row=d_row - 1)
        line.add_data(data_ref, titles_from_data=True)
        line.set_categories(cats_ref)
        line.legend = None
        line.width = 18
        line.height = 10
        ws_day.add_chart(line, "F3")

    _auto_fit_columns(ws_day)

    # ------------------------------------------------------------------
    # Sheet 4: Transactions (Full Ledger Table)
    # ------------------------------------------------------------------
    ws_txn = wb.create_sheet(title="Transactions")
    txn_headers = [
        "ID",
        "Date",
        "Month",
        "Classification",
        "Category",
        "Payment Mode",
        "Amount (₹)",
        "Description",
        "Excl. Daily Avg",
        "Source",
        "Recorded At (IST)",
    ]
    for idx, h in enumerate(txn_headers, start=1):
        ws_txn.cell(row=1, column=idx, value=h)
    _style_header_row(ws_txn, 1, len(txn_headers))
    ws_txn.freeze_panes = "A2"

    for r_i, t in enumerate(txns, start=2):
        vals = [
            t["id"],
            t["txn_date"],
            t["month_key"],
            ENTRY_TYPE_LABELS.get(t["entry_type"], t["entry_type"]),
            t["category"],
            "Cash" if t["payment_mode"] == "cash" else "Bank/UPI",
            float(t["amount"]),
            t["description"],
            "Yes" if t["exclude_from_avg"] else "No",
            t["source"],
            t["created_at"],
        ]
        for c_i, val in enumerate(vals, start=1):
            cell = ws_txn.cell(row=r_i, column=c_i, value=val)
            cell.font = REGULAR_FONT
            cell.border = THIN_BORDER
            if c_i == 7:
                cell.number_format = INR_FMT
            if r_i % 2 == 1:
                cell.fill = ZEBRA_FILL

    ws_txn.auto_filter.ref = f"A1:K{max(1, len(txns) + 1)}"
    _auto_fit_columns(ws_txn, min_width=10, max_width=40)

    # ------------------------------------------------------------------
    # Sheet 5: Prepaid & Adjustments (Sections F & G)
    # ------------------------------------------------------------------
    ws_pa = wb.create_sheet(title="Prepaid & Adjustments")
    ws_pa["A1"] = "F. Prepaid / Advance Tracker"
    ws_pa["A1"].font = SEC_FONT
    p_headers = ["Item", "Amount (₹)", "Payment Date", "Validity / Intended Usage", "Current Status"]
    for idx, h in enumerate(p_headers, start=1):
        ws_pa.cell(row=2, column=idx, value=h)
    _style_header_row(ws_pa, 2, len(p_headers))

    p_row = 3
    for item in report["section_f"]["items"]:
        vals = [item["item"], item["amount"], item["payment_date"], item["validity_usage"], item["status"]]
        for c_i, val in enumerate(vals, start=1):
            cell = ws_pa.cell(row=p_row, column=c_i, value=val)
            cell.border = THIN_BORDER
            if c_i == 2:
                cell.number_format = INR_FMT
        p_row += 1

    p_row += 2
    ws_pa.cell(row=p_row, column=1, value="G. Balance-only Adjustments (Current Month Only)").font = SEC_FONT
    p_row += 1
    g_headers = ["Date", "Description", "Adjustment Amount (₹)"]
    for idx, h in enumerate(g_headers, start=1):
        ws_pa.cell(row=p_row, column=idx, value=h)
    _style_header_row(ws_pa, p_row, len(g_headers))
    p_row += 1

    for adj in report["section_g"]["adjustments"]:
        c1 = ws_pa.cell(row=p_row, column=1, value=adj["date"])
        c2 = ws_pa.cell(row=p_row, column=2, value=adj["description"])
        c3 = ws_pa.cell(row=p_row, column=3, value=adj["amount"])
        c3.number_format = INR_FMT
        for c in (c1, c2, c3):
            c.border = THIN_BORDER
        p_row += 1

    _auto_fit_columns(ws_pa, min_width=14, max_width=48)

    wb.save(target)

    # Record archive entry
    conn.execute(
        """
        INSERT INTO monthly_archives (month_key, file_path, generated_at)
        VALUES (?, ?, ?)
        ON CONFLICT(month_key) DO UPDATE SET file_path = excluded.file_path, generated_at = excluded.generated_at
        """,
        (month_key, str(target), now_ist().isoformat()),
    )
    return target
