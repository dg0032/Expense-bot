"""Deterministic 7-section Markdown report formatter (Sections A through G)."""

from __future__ import annotations

from typing import Any


def format_report_markdown(report: dict[str, Any]) -> str:
    """Render the complete 7-section monthly expense report in exact A->G order."""
    sec_a = report["section_a"]
    snap = sec_a["snapshot"]
    stbl = sec_a["summary_table"]
    sec_b = report["section_b"]
    sec_c = report["section_c"]
    sec_d = report["section_d"]
    sec_e = report["section_e"]
    sec_f = report["section_f"]
    sec_g = report["section_g"]

    lines: list[str] = []
    lines.append(f"# Personal Expense Report — {report['month_label']}")
    lines.append(f"_Generated: {report['generated_at_ist']}_")
    lines.append("")

    # A. Monthly Expense Summary
    lines.append("## A. Monthly Expense Summary")
    lines.append("")
    lines.append("| Key Metric | Value |")
    lines.append("| :--- | ---: |")
    lines.append(f"| **Total Monthly Expenses** | **{snap['total_monthly_expenses_formatted']}** |")
    lines.append(f"| **Bank Balance ({snap['balance_status']})** | **{snap['estimated_bank_balance_formatted']}** |")
    lines.append(f"| Food Spending | {snap['food_spending_formatted']} |")
    lines.append(f"| Coffee Spending | {snap['coffee_spending_formatted']} |")
    lines.append(f"| Cashback Received | {snap['cashback_received_formatted']} |")
    lines.append(f"| Reporting Period | {snap['reporting_period']} |")
    lines.append(f"| Number of Expense Transactions | {snap['expense_txn_count']} |")
    lines.append("")
    lines.append("| Financial Summary | Amount |")
    lines.append("| :--- | ---: |")
    lines.append(f"| Total Actual Expenses | {stbl['total_expenses_formatted']} |")
    lines.append(f"| Total Income | {stbl['total_income_formatted']} |")
    lines.append(f"| Cashback Received | {stbl['cashback_received_formatted']} |")
    lines.append(f"| Reimbursements | {stbl['reimbursements_formatted']} |")
    lines.append(f"| Prepaid / Advances Paid | {stbl['prepaid_paid_formatted']} |")
    lines.append(f"| Transfers & Investments | {stbl['transfers_investments_formatted']} |")
    lines.append(f"| **Net Cash / Bank Reduction** | **{stbl['net_cash_reduction_formatted']}** |")
    lines.append("")

    # B. Daily Expense Entries
    lines.append("## B. Daily Expense Entries")
    lines.append("")
    if not sec_b["days"]:
        lines.append("_No transactions recorded for this month yet._")
        lines.append("")
    else:
        for day_grp in sec_b["days"]:
            tag_str = f" — **{day_grp['tag']}**" if day_grp["tag"] else ""
            lines.append(f"### {day_grp['display_date']}{tag_str}")
            lines.append("| # | Description | Category | Type / Mode | Amount |")
            lines.append("| :---: | :--- | :--- | :--- | ---: |")
            for t in day_grp["transactions"]:
                mode_badge = "Cash" if t["payment_mode"] == "cash" else "Bank/UPI"
                type_lbl = t["entry_type_label"]
                lines.append(
                    f"| #{t['id']} | {t['description']} | {t['category']} | {type_lbl} ({mode_badge}) | {t['amount_formatted']} |"
                )
            lines.append(f"**Daily Expense Subtotal: {day_grp['expense_subtotal_formatted']}**")
            lines.append("")

    # C. Category-wise Breakdown
    lines.append("## C. Category-wise Breakdown")
    lines.append("")
    lines.append("| Category | Txns | Share | Amount |")
    lines.append("| :--- | ---: | ---: | ---: |")
    for c in sec_c["categories"]:
        lines.append(f"| {c['category']} | {c['count']} | {c['percent']:.2f}% | {c['amount_formatted']} |")
    lines.append(f"| **Total Expenses** | **{snap['expense_txn_count']}** | **100.00%** | **{sec_c['total_expenses_formatted']}** |")
    lines.append("")

    # D. Daily Averages
    lines.append("## D. Daily Averages")
    lines.append("")
    lines.append(f"Calculated over **{sec_d['elapsed_days']} elapsed calendar day(s)** ({sec_d['calendar_period']}).")
    if sec_d["bank_charges_excluded"] > 0:
        lines.append(f"_Bank charges excluded from daily averages: {sec_d['bank_charges_excluded_formatted']}_")
    lines.append("")
    lines.append("| Average Metric | Amount / Day |")
    lines.append("| :--- | ---: |")
    for avg in sec_d["averages"]:
        lines.append(f"| {avg['label']} | **{avg['amount_formatted']}** |")
    lines.append("")

    # E. Cash Flow and Estimated Balance
    lines.append("## E. Cash Flow and Estimated Balance")
    lines.append("")
    lines.append("| Cash Flow Line Item | Amount |")
    lines.append("| :--- | ---: |")
    for r in sec_e["reconciliation_rows"]:
        if r.get("is_total"):
            lines.append(f"| **{r['item']}** | **{r['amount_formatted']}** |")
        else:
            lines.append(f"| {r['item']} | {r['amount_formatted']} |")
    lines.append("")
    sh = sec_e["separate_holdings"]
    lines.append(
        f"**Separate Tracked Holdings:** Cash Held: **{sh['cash_held_formatted']}** "
        f"(Cash Expenses: {sh['cash_expenses_formatted']}) | "
        f"Stock / Investments: **{sh['stock_investments_formatted']}** "
        f"(Added this month: {sh['investments_added_this_month_formatted']})"
    )
    lines.append("")

    # F. Prepaid / Advance Tracker
    lines.append("## F. Prepaid / Advance Tracker")
    lines.append("")
    lines.append("| Item | Amount | Payment Date | Validity / Intended Usage | Current Status |")
    lines.append("| :--- | ---: | :---: | :--- | :---: |")
    if not sec_f["items"]:
        lines.append("| _No prepaid/advance items recorded_ | ₹0.00 | — | — | — |")
    else:
        for p in sec_f["items"]:
            lines.append(
                f"| {p['item']} | {p['amount_formatted']} | {p['payment_date']} | {p['validity_usage']} | {p['status']} |"
            )
    lines.append("")

    # G. Balance-only Adjustments
    lines.append("## G. Balance-only Adjustments")
    lines.append("")
    lines.append("| Date | Description | Adjustment Amount |")
    lines.append("| :---: | :--- | ---: |")
    if not sec_g["adjustments"]:
        lines.append("| — | _No balance-only reconciliation adjustments this month_ | ₹0.00 |")
    else:
        for adj in sec_g["adjustments"]:
            lines.append(f"| {adj['date']} | {adj['description']} | {adj['amount_formatted']} |")
    lines.append(f"**Net Balance-only Adjustment: {sec_g['net_adjustment_formatted']}**")
    if sec_g["notes"]:
        lines.append("")
        for note in sec_g["notes"]:
            lines.append(f"> Note: {note}")

    return "\n".join(lines)
