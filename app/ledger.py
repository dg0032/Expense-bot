"""Deterministic accounting engine and 7-section monthly ledger computation."""

from __future__ import annotations

import calendar
import sqlite3
from datetime import date
from decimal import Decimal
from typing import Any

from app.config import (
    ENTRY_TYPE_LABELS,
    format_inr,
    month_key_from_date,
    now_ist,
    to_decimal,
    today_ist,
    yesterday_ist,
)
from app.database import insert_returning_id, record_audit


def _prev_month_key(month_key: str) -> str:
    year, month = map(int, month_key.split("-"))
    if month == 1:
        return f"{year - 1:04d}-12"
    return f"{year:04d}-{month - 1:02d}"


def _elapsed_days_for_month(month_key: str, reference_date: date | None = None) -> tuple[int, date, date]:
    """Return (elapsed_calendar_days, period_start, period_end) in IST."""
    ref = reference_date or today_ist()
    year, month = map(int, month_key.split("-"))
    last_dom = calendar.monthrange(year, month)[1]
    period_start = date(year, month, 1)
    current_mk = month_key_from_date(ref)

    if month_key == current_mk:
        elapsed = ref.day
        period_end = ref
    elif month_key < current_mk:
        elapsed = last_dom
        period_end = date(year, month, last_dom)
    else:
        elapsed = 1
        period_end = period_start
    return elapsed, period_start, period_end


def _compute_raw_balances_for_month(
    conn: sqlite3.Connection,
    month_key: str,
    opening_bank: Decimal,
    opening_cash: Decimal,
    opening_inv: Decimal,
) -> dict[str, Decimal]:
    """Compute cash flow totals and closing balances for a month."""
    rows = conn.execute(
        """
        SELECT entry_type, payment_mode, category, amount, exclude_from_avg
        FROM transactions
        WHERE month_key = ? AND is_deleted = 0
        """,
        (month_key,),
    ).fetchall()

    bank_income = Decimal("0.00")
    cash_income = Decimal("0.00")
    bank_cashback = Decimal("0.00")
    cash_cashback = Decimal("0.00")
    bank_reimburse = Decimal("0.00")
    cash_reimburse = Decimal("0.00")
    bank_expenses = Decimal("0.00")
    cash_expenses = Decimal("0.00")
    bank_prepaid = Decimal("0.00")
    cash_prepaid = Decimal("0.00")
    bank_transfers = Decimal("0.00")
    investments_added = Decimal("0.00")
    cash_withdrawals = Decimal("0.00")
    cash_deposits = Decimal("0.00")
    balance_adjustments = Decimal("0.00")

    for r in rows:
        amt = to_decimal(r["amount"])
        etype = r["entry_type"]
        pmode = r["payment_mode"]
        cat_lower = (r["category"] or "").lower()

        if etype == "actual_expense":
            if pmode == "cash":
                cash_expenses += amt
            else:
                bank_expenses += amt
        elif etype == "income":
            if pmode == "cash":
                cash_income += amt
            else:
                bank_income += amt
        elif etype == "cashback":
            if pmode == "cash":
                cash_cashback += amt
            else:
                bank_cashback += amt
        elif etype == "reimbursement":
            if pmode == "cash":
                cash_reimburse += amt
            else:
                bank_reimburse += amt
        elif etype == "prepaid":
            if pmode == "cash":
                cash_prepaid += amt
            else:
                bank_prepaid += amt
        elif etype == "transfer_investment":
            bank_transfers += amt
            if any(k in cat_lower for k in ("invest", "stock", "mutual", "sip", "equity", "mf")):
                investments_added += amt
        elif etype == "cash_withdrawal":
            cash_withdrawals += amt
        elif etype == "cash_deposit":
            cash_deposits += amt
        elif etype == "balance_adjustment":
            balance_adjustments += amt

    estimated_bank = (
        opening_bank
        + bank_income
        + bank_cashback
        + bank_reimburse
        + cash_deposits
        - bank_expenses
        - bank_prepaid
        - bank_transfers
        - cash_withdrawals
        + balance_adjustments
    )

    cash_held = (
        opening_cash
        + cash_withdrawals
        + cash_income
        + cash_cashback
        + cash_reimburse
        - cash_expenses
        - cash_prepaid
        - cash_deposits
    )

    investments_total = opening_inv + investments_added

    return {
        "bank_income": bank_income,
        "cash_income": cash_income,
        "total_income": bank_income + cash_income,
        "bank_cashback": bank_cashback,
        "cash_cashback": cash_cashback,
        "total_cashback": bank_cashback + cash_cashback,
        "bank_reimburse": bank_reimburse,
        "cash_reimburse": cash_reimburse,
        "total_reimburse": bank_reimburse + cash_reimburse,
        "bank_expenses": bank_expenses,
        "cash_expenses": cash_expenses,
        "total_expenses": bank_expenses + cash_expenses,
        "bank_prepaid": bank_prepaid,
        "cash_prepaid": cash_prepaid,
        "total_prepaid": bank_prepaid + cash_prepaid,
        "bank_transfers": bank_transfers,
        "investments_added": investments_added,
        "cash_withdrawals": cash_withdrawals,
        "cash_deposits": cash_deposits,
        "balance_adjustments": balance_adjustments,
        "estimated_bank": estimated_bank,
        "cash_held": cash_held,
        "investments_total": investments_total,
    }


def ensure_month_account(conn: sqlite3.Connection, month_key: str) -> dict[str, Any]:
    """Ensure a monthly_accounts row exists, carrying forward prior closing balances if needed."""
    existing = conn.execute(
        "SELECT * FROM monthly_accounts WHERE month_key = ?", (month_key,)
    ).fetchone()
    if existing:
        return dict(existing)

    prior = conn.execute(
        """
        SELECT * FROM monthly_accounts
        WHERE month_key < ?
        ORDER BY month_key DESC
        LIMIT 1
        """,
        (month_key,),
    ).fetchone()

    opening_bank = Decimal("0.00")
    opening_cash = Decimal("0.00")
    opening_inv = Decimal("0.00")
    configured = 0

    if prior:
        prior_mk = prior["month_key"]
        prior_flows = _compute_raw_balances_for_month(
            conn,
            prior_mk,
            to_decimal(prior["opening_bank_balance"]),
            to_decimal(prior["opening_cash_held"]),
            to_decimal(prior["opening_investments"]),
        )
        opening_bank = prior_flows["estimated_bank"]
        opening_cash = prior_flows["cash_held"]
        opening_inv = prior_flows["investments_total"]
        configured = 1 if prior["opening_configured"] else 0

    conn.execute(
        """
        INSERT INTO monthly_accounts (
            month_key, opening_bank_balance, opening_cash_held,
            opening_investments, opening_configured
        ) VALUES (?, ?, ?, ?, ?)
        """,
        (
            month_key,
            float(opening_bank),
            float(opening_cash),
            float(opening_inv),
            configured,
        ),
    )
    row = conn.execute(
        "SELECT * FROM monthly_accounts WHERE month_key = ?", (month_key,)
    ).fetchone()
    return dict(row)


def set_opening_balances(
    conn: sqlite3.Connection,
    month_key: str,
    opening_bank_balance: float | None = None,
    opening_cash_held: float | None = None,
    opening_investments: float | None = None,
) -> dict[str, Any]:
    """Update opening balances for a specific month."""
    acct = ensure_month_account(conn, month_key)
    new_bank = (
        float(to_decimal(opening_bank_balance))
        if opening_bank_balance is not None
        else acct["opening_bank_balance"]
    )
    new_cash = (
        float(to_decimal(opening_cash_held))
        if opening_cash_held is not None
        else acct["opening_cash_held"]
    )
    new_inv = (
        float(to_decimal(opening_investments))
        if opening_investments is not None
        else acct["opening_investments"]
    )

    conn.execute(
        """
        UPDATE monthly_accounts
        SET opening_bank_balance = ?, opening_cash_held = ?,
            opening_investments = ?, opening_configured = 1
        WHERE month_key = ?
        """,
        (new_bank, new_cash, new_inv, month_key),
    )
    updated = dict(
        conn.execute(
            "SELECT * FROM monthly_accounts WHERE month_key = ?", (month_key,)
        ).fetchone()
    )
    record_audit(conn, "monthly_accounts", 0, "UPDATE", acct, updated, f"Opening balance update for {month_key}")
    return updated


def _resolve_category(conn: sqlite3.Connection, category: str) -> tuple[str, int]:
    """Ensure category exists (preserving exact case if known) and return (name, exclude_from_avg)."""
    clean = category.strip() or "Miscellaneous"
    row = conn.execute(
        "SELECT name, exclude_from_avg FROM categories WHERE LOWER(name) = LOWER(?)",
        (clean,),
    ).fetchone()
    if row:
        return str(row["name"]), int(row["exclude_from_avg"])

    exclude = 1 if "bank charge" in clean.lower() else 0
    conn.execute(
        """
        INSERT INTO categories (name, exclude_from_avg, is_fixed, is_default, sort_order)
        VALUES (?, ?, 0, 0, 200)
        """,
        (clean, exclude),
    )
    return clean, exclude


def add_transaction(
    conn: sqlite3.Connection,
    *,
    txn_date: date,
    entry_type: str,
    amount: float,
    category: str,
    description: str,
    payment_mode: str = "bank",
    source: str = "chat",
    validity_usage: str = "",
) -> int:
    """Insert a single transaction (and prepaid tracker item if entry_type == 'prepaid')."""
    amt = float(to_decimal(amount))
    mk = month_key_from_date(txn_date)
    ensure_month_account(conn, mk)

    resolved_cat, exclude_avg = _resolve_category(conn, category)
    if entry_type != "actual_expense":
        exclude_avg = 1 if "bank charge" in resolved_cat.lower() else 0

    now_iso = now_ist().isoformat()
    txn_id = insert_returning_id(
        conn,
        """
        INSERT INTO transactions (
            month_key, txn_date, entry_type, payment_mode, category,
            amount, description, source, exclude_from_avg, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            mk,
            txn_date.isoformat(),
            entry_type,
            payment_mode,
            resolved_cat,
            amt,
            description.strip() or resolved_cat,
            source,
            exclude_avg,
            now_iso,
            now_iso,
        ),
    )

    if entry_type == "prepaid":
        prepaid_id = insert_returning_id(
            conn,
            """
            INSERT INTO prepaid_items (
                item, amount, payment_date, validity_usage, status,
                source_txn_id, created_at, updated_at
            ) VALUES (?, ?, ?, ?, 'Active', ?, ?, ?)
            """,
            (
                description.strip() or resolved_cat,
                amt,
                txn_date.isoformat(),
                validity_usage.strip() or "Advance / Earmarked",
                txn_id,
                now_iso,
                now_iso,
            ),
        )
        conn.execute(
            "UPDATE transactions SET prepaid_item_id = ? WHERE id = ?",
            (prepaid_id, txn_id),
        )

    after_row = dict(
        conn.execute("SELECT * FROM transactions WHERE id = ?", (txn_id,)).fetchone()
    )
    record_audit(conn, "transactions", txn_id, "CREATE", None, after_row, f"Added via {source}")
    return txn_id


def update_transaction(
    conn: sqlite3.Connection,
    txn_id: int,
    *,
    txn_date: date | None = None,
    entry_type: str | None = None,
    payment_mode: str | None = None,
    category: str | None = None,
    amount: float | None = None,
    description: str | None = None,
    reason: str = "User correction",
) -> dict[str, Any]:
    """Modify an existing transaction in place without creating duplicates."""
    row = conn.execute(
        "SELECT * FROM transactions WHERE id = ? AND is_deleted = 0", (txn_id,)
    ).fetchone()
    if not row:
        raise ValueError(f"Transaction #{txn_id} not found.")

    before = dict(row)
    new_date = txn_date.isoformat() if txn_date else before["txn_date"]
    new_mk = new_date[:7]
    ensure_month_account(conn, new_mk)

    new_type = entry_type or before["entry_type"]
    new_mode = payment_mode or before["payment_mode"]
    if category is not None:
        new_cat, exclude_avg = _resolve_category(conn, category)
    else:
        new_cat = before["category"]
        exclude_avg = before["exclude_from_avg"]

    new_amt = float(to_decimal(amount)) if amount is not None else before["amount"]
    new_desc = description.strip() if description is not None else before["description"]
    now_iso = now_ist().isoformat()

    conn.execute(
        """
        UPDATE transactions
        SET month_key = ?, txn_date = ?, entry_type = ?, payment_mode = ?,
            category = ?, amount = ?, description = ?, exclude_from_avg = ?, updated_at = ?
        WHERE id = ?
        """,
        (
            new_mk,
            new_date,
            new_type,
            new_mode,
            new_cat,
            new_amt,
            new_desc,
            exclude_avg,
            now_iso,
            txn_id,
        ),
    )

    if before.get("prepaid_item_id"):
        conn.execute(
            """
            UPDATE prepaid_items
            SET item = ?, amount = ?, payment_date = ?, updated_at = ?
            WHERE id = ?
            """,
            (new_desc, new_amt, new_date, now_iso, before["prepaid_item_id"]),
        )

    after = dict(conn.execute("SELECT * FROM transactions WHERE id = ?", (txn_id,)).fetchone())
    record_audit(conn, "transactions", txn_id, "UPDATE", before, after, reason)
    return after


def soft_delete_transaction(
    conn: sqlite3.Connection, txn_id: int, reason: str = "User deleted"
) -> dict[str, Any]:
    """Soft-delete a transaction and log it in the audit trail."""
    row = conn.execute(
        "SELECT * FROM transactions WHERE id = ? AND is_deleted = 0", (txn_id,)
    ).fetchone()
    if not row:
        raise ValueError(f"Transaction #{txn_id} not found.")

    before = dict(row)
    now_iso = now_ist().isoformat()
    conn.execute(
        "UPDATE transactions SET is_deleted = 1, updated_at = ? WHERE id = ?",
        (now_iso, txn_id),
    )
    if before.get("prepaid_item_id"):
        conn.execute(
            "UPDATE prepaid_items SET status = 'Cancelled', updated_at = ? WHERE id = ?",
            (now_iso, before["prepaid_item_id"]),
        )

    after = dict(conn.execute("SELECT * FROM transactions WHERE id = ?", (txn_id,)).fetchone())
    record_audit(conn, "transactions", txn_id, "DELETE", before, after, reason)
    return after


def confirm_actual_bank_balance(
    conn: sqlite3.Connection,
    month_key: str,
    actual_balance: float,
    reconcile_as_adjustment: bool = True,
    note: str = "Bank balance reconciliation",
) -> dict[str, Any]:
    """Compare actual bank balance against estimated and optionally record Section G adjustment."""
    acct = ensure_month_account(conn, month_key)
    flows = _compute_raw_balances_for_month(
        conn,
        month_key,
        to_decimal(acct["opening_bank_balance"]),
        to_decimal(acct["opening_cash_held"]),
        to_decimal(acct["opening_investments"]),
    )
    estimated = flows["estimated_bank"]
    actual = to_decimal(actual_balance)
    diff = actual - estimated
    now_iso = now_ist().isoformat()

    adj_txn_id: int | None = None
    if reconcile_as_adjustment and diff != Decimal("0.00"):
        adj_date = min(today_ist(), _elapsed_days_for_month(month_key)[2])
        adj_txn_id = add_transaction(
            conn,
            txn_date=adj_date,
            entry_type="balance_adjustment",
            amount=float(diff),
            category="Balance Reconciliation",
            description=f"{note} (Estimated {format_inr(estimated)} -> Confirmed {format_inr(actual)})",
            payment_mode="bank",
            source="reconciliation",
        )

    conn.execute(
        """
        UPDATE monthly_accounts
        SET confirmed_actual_balance = ?, confirmed_at = ?
        WHERE month_key = ?
        """,
        (float(actual), now_iso, month_key),
    )

    return {
        "month_key": month_key,
        "previous_estimated": float(estimated),
        "actual_balance": float(actual),
        "difference": float(diff),
        "adjustment_txn_id": adj_txn_id,
    }


def generate_monthly_report_data(
    conn: sqlite3.Connection,
    month_key: str | None = None,
    reference_date: date | None = None,
    highlight_txn_ids: list[int] | None = None,
) -> dict[str, Any]:
    """Compute the complete, deterministic 7-section report payload (Sections A through G)."""
    ref_today = reference_date or today_ist()
    ref_yesterday = yesterday_ist() if reference_date is None else date.fromordinal(ref_today.toordinal() - 1)
    mk = month_key or month_key_from_date(ref_today)

    acct = ensure_month_account(conn, mk)
    opening_bank = to_decimal(acct["opening_bank_balance"])
    opening_cash = to_decimal(acct["opening_cash_held"])
    opening_inv = to_decimal(acct["opening_investments"])

    elapsed_days, period_start, period_end = _elapsed_days_for_month(mk, ref_today)
    flows = _compute_raw_balances_for_month(conn, mk, opening_bank, opening_cash, opening_inv)

    txns = [
        dict(r)
        for r in conn.execute(
            """
            SELECT * FROM transactions
            WHERE month_key = ? AND is_deleted = 0
            ORDER BY txn_date ASC, id ASC
            """,
            (mk,),
        ).fetchall()
    ]

    established_categories = [
        dict(r)
        for r in conn.execute(
            "SELECT name, exclude_from_avg, sort_order FROM categories ORDER BY sort_order ASC, name ASC"
        ).fetchall()
    ]

    # Category totals for actual_expense
    cat_totals: dict[str, Decimal] = {c["name"]: Decimal("0.00") for c in established_categories}
    cat_counts: dict[str, int] = {c["name"]: 0 for c in established_categories}
    bank_charges_total = Decimal("0.00")
    expense_txn_count = 0

    for t in txns:
        if t["entry_type"] == "actual_expense":
            amt = to_decimal(t["amount"])
            cat = t["category"]
            cat_totals[cat] = cat_totals.get(cat, Decimal("0.00")) + amt
            cat_counts[cat] = cat_counts.get(cat, 0) + 1
            expense_txn_count += 1
            if t["exclude_from_avg"] or "bank charge" in cat.lower():
                bank_charges_total += amt

    total_expenses = flows["total_expenses"]
    food_spending = cat_totals.get("Food", Decimal("0.00"))
    coffee_spending = cat_totals.get("Coffee", Decimal("0.00"))
    rent_spending = cat_totals.get("Rent", Decimal("0.00"))

    # Daily averages (excluding bank charges per rule 2)
    avg_base_total = total_expenses - bank_charges_total
    avg_base_variable = avg_base_total - rent_spending
    days_dec = Decimal(elapsed_days)

    food_per_day = (food_spending / days_dec).quantize(Decimal("0.01"))
    coffee_per_day = (coffee_spending / days_dec).quantize(Decimal("0.01"))
    food_coffee_per_day = ((food_spending + coffee_spending) / days_dec).quantize(Decimal("0.01"))
    variable_excl_rent_per_day = (avg_base_variable / days_dec).quantize(Decimal("0.01"))
    total_per_day = (avg_base_total / days_dec).quantize(Decimal("0.01"))

    # Confirmed vs Estimated balance check
    confirmed_actual = acct.get("confirmed_actual_balance")
    confirmed_at = acct.get("confirmed_at")
    is_confirmed_current = False
    if confirmed_actual is not None and confirmed_at:
        later_bank_txns = [
            t for t in txns
            if t["created_at"] > confirmed_at and t["payment_mode"] == "bank"
        ]
        if not later_bank_txns and to_decimal(confirmed_actual) == flows["estimated_bank"]:
            is_confirmed_current = True

    # Section B: Group chronologically by date
    highlight_set = set(highlight_txn_ids or [])
    daily_groups_map: dict[str, dict[str, Any]] = {}
    for t in txns:
        d_str = t["txn_date"]
        if d_str not in daily_groups_map:
            d_obj = date.fromisoformat(d_str)
            tag = ""
            if d_obj == ref_today:
                tag = "Today"
            elif d_obj == ref_yesterday:
                tag = "Yesterday"
            daily_groups_map[d_str] = {
                "date": d_str,
                "display_date": d_obj.strftime("%d %b %Y (%a)"),
                "tag": tag,
                "transactions": [],
                "expense_subtotal": Decimal("0.00"),
                "other_movements_count": 0,
            }
        amt = to_decimal(t["amount"])
        is_exp = t["entry_type"] == "actual_expense"
        if is_exp:
            daily_groups_map[d_str]["expense_subtotal"] += amt
        else:
            daily_groups_map[d_str]["other_movements_count"] += 1

        daily_groups_map[d_str]["transactions"].append(
            {
                "id": t["id"],
                "txn_date": d_str,
                "entry_type": t["entry_type"],
                "entry_type_label": ENTRY_TYPE_LABELS.get(t["entry_type"], t["entry_type"]),
                "payment_mode": t["payment_mode"],
                "category": t["category"],
                "amount": float(amt),
                "amount_formatted": format_inr(amt),
                "description": t["description"],
                "source": t["source"],
                "exclude_from_avg": bool(t["exclude_from_avg"]),
                "is_highlighted": t["id"] in highlight_set,
            }
        )

    daily_entries = []
    for d_str in sorted(daily_groups_map.keys()):
        grp = daily_groups_map[d_str]
        daily_entries.append(
            {
                "date": grp["date"],
                "display_date": grp["display_date"],
                "tag": grp["tag"],
                "transactions": grp["transactions"],
                "expense_subtotal": float(grp["expense_subtotal"]),
                "expense_subtotal_formatted": format_inr(grp["expense_subtotal"]),
                "other_movements_count": grp["other_movements_count"],
            }
        )

    # Section C: Category breakdown table
    category_rows = []
    for cat_name, cat_amt in cat_totals.items():
        pct = (
            float((cat_amt / total_expenses * Decimal("100")).quantize(Decimal("0.01")))
            if total_expenses > 0
            else 0.0
        )
        category_rows.append(
            {
                "category": cat_name,
                "amount": float(cat_amt),
                "amount_formatted": format_inr(cat_amt),
                "count": cat_counts.get(cat_name, 0),
                "percent": pct,
            }
        )

    # Section F: Prepaid / Advance Tracker (all items paid on or before end of this month, excluding cancelled)
    prepaid_rows = [
        dict(r)
        for r in conn.execute(
            """
            SELECT * FROM prepaid_items
            WHERE payment_date <= ? AND status != 'Cancelled'
            ORDER BY payment_date ASC, id ASC
            """,
            (f"{mk}-31",),
        ).fetchall()
    ]
    prepaid_tracker = [
        {
            "id": p["id"],
            "item": p["item"],
            "amount": float(to_decimal(p["amount"])),
            "amount_formatted": format_inr(p["amount"]),
            "payment_date": p["payment_date"],
            "validity_usage": p["validity_usage"],
            "status": p["status"],
        }
        for p in prepaid_rows
    ]

    # Section G: Balance-only adjustments (current month only)
    adj_rows = [
        {
            "id": t["id"],
            "date": t["txn_date"],
            "amount": float(to_decimal(t["amount"])),
            "amount_formatted": format_inr(t["amount"], signed=True),
            "description": t["description"],
        }
        for t in txns
        if t["entry_type"] == "balance_adjustment"
    ]

    # Net cash/bank reduction = total outflow from bank + cash expenses (or bank+cash net change)
    net_cash_reduction = (
        flows["total_expenses"]
        + flows["total_prepaid"]
        + flows["bank_transfers"]
        - flows["total_cashback"]
        - flows["total_reimburse"]
    )

    unknown_notes: list[str] = []
    if not acct["opening_configured"] and opening_bank == Decimal("0.00"):
        unknown_notes.append(
            "Opening bank balance for this month has not been configured yet (using ₹0.00 until you provide an opening or actual bank balance)."
        )

    period_label = f"{period_start.strftime('%d %b %Y')} – {period_end.strftime('%d %b %Y')}"
    month_label = period_start.strftime("%B %Y")

    return {
        "month_key": mk,
        "month_label": month_label,
        "reporting_period": period_label,
        "elapsed_days": elapsed_days,
        "generated_at_ist": now_ist().strftime("%d %b %Y, %I:%M %p IST"),
        "opening_configured": bool(acct["opening_configured"]),
        "unknown_notes": unknown_notes,
        "section_a": {
            "snapshot": {
                "total_monthly_expenses": float(total_expenses),
                "total_monthly_expenses_formatted": format_inr(total_expenses),
                "estimated_bank_balance": float(flows["estimated_bank"]),
                "estimated_bank_balance_formatted": format_inr(flows["estimated_bank"]),
                "balance_status": "Confirmed Actual" if is_confirmed_current else "Estimated",
                "food_spending": float(food_spending),
                "food_spending_formatted": format_inr(food_spending),
                "coffee_spending": float(coffee_spending),
                "coffee_spending_formatted": format_inr(coffee_spending),
                "cashback_received": float(flows["total_cashback"]),
                "cashback_received_formatted": format_inr(flows["total_cashback"]),
                "reporting_period": period_label,
                "expense_txn_count": expense_txn_count,
            },
            "summary_table": {
                "total_expenses": float(total_expenses),
                "total_expenses_formatted": format_inr(total_expenses),
                "total_income": float(flows["total_income"]),
                "total_income_formatted": format_inr(flows["total_income"]),
                "cashback_received": float(flows["total_cashback"]),
                "cashback_received_formatted": format_inr(flows["total_cashback"]),
                "reimbursements": float(flows["total_reimburse"]),
                "reimbursements_formatted": format_inr(flows["total_reimburse"]),
                "prepaid_paid": float(flows["total_prepaid"]),
                "prepaid_paid_formatted": format_inr(flows["total_prepaid"]),
                "transfers_investments": float(flows["bank_transfers"]),
                "transfers_investments_formatted": format_inr(flows["bank_transfers"]),
                "net_cash_reduction": float(net_cash_reduction),
                "net_cash_reduction_formatted": format_inr(net_cash_reduction),
            },
        },
        "section_b": {
            "days": daily_entries,
            "total_transactions": len(txns),
        },
        "section_c": {
            "categories": category_rows,
            "total_expenses": float(total_expenses),
            "total_expenses_formatted": format_inr(total_expenses),
        },
        "section_d": {
            "elapsed_days": elapsed_days,
            "calendar_period": period_label,
            "bank_charges_excluded": float(bank_charges_total),
            "bank_charges_excluded_formatted": format_inr(bank_charges_total),
            "averages": [
                {
                    "label": "Food per day",
                    "amount": float(food_per_day),
                    "amount_formatted": format_inr(food_per_day),
                },
                {
                    "label": "Coffee per day",
                    "amount": float(coffee_per_day),
                    "amount_formatted": format_inr(coffee_per_day),
                },
                {
                    "label": "Food + Coffee per day",
                    "amount": float(food_coffee_per_day),
                    "amount_formatted": format_inr(food_coffee_per_day),
                },
                {
                    "label": "Variable spending excluding Rent per day",
                    "amount": float(variable_excl_rent_per_day),
                    "amount_formatted": format_inr(variable_excl_rent_per_day),
                },
                {
                    "label": "Total spending per day",
                    "amount": float(total_per_day),
                    "amount_formatted": format_inr(total_per_day),
                },
            ],
        },
        "section_e": {
            "is_confirmed_current": is_confirmed_current,
            "balance_label": "Confirmed Bank Balance" if is_confirmed_current else "Estimated Current Bank Balance",
            "reconciliation_rows": [
                {
                    "item": "Previous month's closing / opening bank balance",
                    "amount": float(opening_bank),
                    "amount_formatted": format_inr(opening_bank),
                },
                {
                    "item": "Current month's income (Bank)",
                    "amount": float(flows["bank_income"]),
                    "amount_formatted": format_inr(flows["bank_income"], signed=True),
                },
                {
                    "item": "Cashback (Bank)",
                    "amount": float(flows["bank_cashback"]),
                    "amount_formatted": format_inr(flows["bank_cashback"], signed=True),
                },
                {
                    "item": "Reimbursements & cash deposits (Bank credits)",
                    "amount": float(flows["bank_reimburse"] + flows["cash_deposits"]),
                    "amount_formatted": format_inr(flows["bank_reimburse"] + flows["cash_deposits"], signed=True),
                },
                {
                    "item": "Current month's actual expenses (Bank/UPI)",
                    "amount": float(-flows["bank_expenses"]),
                    "amount_formatted": format_inr(-flows["bank_expenses"]),
                },
                {
                    "item": "Prepaid / advance payments (Bank/UPI)",
                    "amount": float(-flows["bank_prepaid"]),
                    "amount_formatted": format_inr(-flows["bank_prepaid"]),
                },
                {
                    "item": "Transfers & investments (from Bank)",
                    "amount": float(-flows["bank_transfers"]),
                    "amount_formatted": format_inr(-flows["bank_transfers"]),
                },
                {
                    "item": "Cash withdrawals (Bank -> Cash Held)",
                    "amount": float(-flows["cash_withdrawals"]),
                    "amount_formatted": format_inr(-flows["cash_withdrawals"]),
                },
                {
                    "item": "Balance-only adjustments (net)",
                    "amount": float(flows["balance_adjustments"]),
                    "amount_formatted": format_inr(flows["balance_adjustments"], signed=True),
                },
                {
                    "item": "Estimated current bank balance" if not is_confirmed_current else "Confirmed current bank balance",
                    "amount": float(flows["estimated_bank"]),
                    "amount_formatted": format_inr(flows["estimated_bank"]),
                    "is_total": True,
                },
            ],
            "separate_holdings": {
                "cash_held": float(flows["cash_held"]),
                "cash_held_formatted": format_inr(flows["cash_held"]),
                "cash_expenses": float(flows["cash_expenses"]),
                "cash_expenses_formatted": format_inr(flows["cash_expenses"]),
                "stock_investments": float(flows["investments_total"]),
                "stock_investments_formatted": format_inr(flows["investments_total"]),
                "investments_added_this_month": float(flows["investments_added"]),
                "investments_added_this_month_formatted": format_inr(flows["investments_added"]),
            },
        },
        "section_f": {
            "items": prepaid_tracker,
        },
        "section_g": {
            "adjustments": adj_rows,
            "net_adjustment": float(flows["balance_adjustments"]),
            "net_adjustment_formatted": format_inr(flows["balance_adjustments"], signed=True),
            "notes": unknown_notes,
        },
    }
