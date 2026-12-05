"""End-to-end tests for ledger rules, 7-section report, parser, API, and Excel export."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import openpyxl
from fastapi.testclient import TestClient

from app.config import format_inr, month_key_from_date, today_ist
from app.database import _translate_qmarks_to_pct_s, get_conn, init_db
from app.excel_export import build_monthly_excel
from app.ledger import (
    add_transaction,
    confirm_actual_bank_balance,
    generate_monthly_report_data,
    set_opening_balances,
    update_transaction,
)
from app.main import create_app
from app.report_formatter import format_report_markdown


def test_inr_formatting():
    assert format_inr(123456.7) == "₹1,23,456.70"
    assert format_inr(60) == "₹60.00"
    assert format_inr(-250.5) == "-₹250.50"
    assert format_inr(45, signed=True) == "+₹45.00"


def test_ledger_rules_and_7_sections(tmp_path: Path):
    db_file = tmp_path / "test.db"
    init_db(db_file)
    today = today_ist()
    yesterday = today - timedelta(days=1)
    mk = month_key_from_date(today)

    with get_conn(db_file) as conn:
        set_opening_balances(conn, mk, opening_bank_balance=50000.0, opening_cash_held=500.0, opening_investments=10000.0)
        # Actual expenses: Food & Coffee kept separate, Rent, Bank Charges excluded from daily averages
        add_transaction(conn, txn_date=yesterday, entry_type="actual_expense", amount=60.0, category="Food", description="60 food yesterday")
        add_transaction(conn, txn_date=yesterday, entry_type="actual_expense", amount=150.0, category="Coffee", description="150 coffee yesterday")
        add_transaction(conn, txn_date=today, entry_type="actual_expense", amount=10000.0, category="Rent", description="Rent")
        add_transaction(conn, txn_date=today, entry_type="actual_expense", amount=25.0, category="Bank Charges", description="SMS charge")
        # Income, Cashback, ATM withdrawal, Stock investment, Prepaid
        add_transaction(conn, txn_date=today, entry_type="income", amount=20000.0, category="Income", description="Stipend")
        add_transaction(conn, txn_date=today, entry_type="cashback", amount=100.0, category="Cashback", description="GPay cashback")
        add_transaction(conn, txn_date=today, entry_type="cash_withdrawal", amount=2000.0, category="Cash Withdrawal", description="ATM")
        add_transaction(conn, txn_date=today, entry_type="transfer_investment", amount=5000.0, category="Stock / Investments", description="Zerodha SIP")
        add_transaction(conn, txn_date=today, entry_type="prepaid", amount=3000.0, category="Prepaid / Advance", description="Gym 3 months", validity_usage="3 months")
        # Cash expense (should deduct from Cash Held, NOT Bank Balance)
        add_transaction(conn, txn_date=today, entry_type="actual_expense", amount=200.0, category="Food", description="Cash snacks", payment_mode="cash")

        report = generate_monthly_report_data(conn, month_key=mk)
        snap = report["section_a"]["snapshot"]
        # Total actual expenses = 60 + 150 + 10000 + 25 + 200 = 10435.00
        assert snap["total_monthly_expenses"] == 10435.00
        assert snap["food_spending"] == 260.00
        assert snap["coffee_spending"] == 150.00
        assert snap["cashback_received"] == 100.00
        assert snap["expense_txn_count"] == 5

        # Bank balance = 50000 + 20000 (inc) + 100 (cb) - 10235 (bank exp) - 3000 (prepaid) - 5000 (inv) - 2000 (atm) = 49865.00
        assert snap["estimated_bank_balance"] == 49865.00
        sh = report["section_e"]["separate_holdings"]
        # Cash held = 500 + 2000 (atm) - 200 (cash food) = 2300.00
        assert sh["cash_held"] == 2300.00
        # Investments = 10000 + 5000 = 15000.00
        assert sh["stock_investments"] == 15000.00

        # Daily averages exclude bank charges (25.00) -> avg base total = 10410.00, excl rent = 410.00
        elapsed = today.day
        expected_total_avg = round(10410.00 / elapsed, 2)
        expected_var_avg = round(410.00 / elapsed, 2)
        avgs = {a["label"]: a["amount"] for a in report["section_d"]["averages"]}
        assert avgs["Total spending per day"] == expected_total_avg
        assert avgs["Variable spending excluding Rent per day"] == expected_var_avg
        assert report["section_d"]["bank_charges_excluded"] == 25.00

        # Prepaid tracker present
        assert len(report["section_f"]["items"]) == 1
        assert report["section_f"]["items"][0]["item"] == "Gym 3 months"

        # Markdown contains all 7 sections in order
        md = format_report_markdown(report)
        positions = [
            md.index("## A. Monthly Expense Summary"),
            md.index("## B. Daily Expense Entries"),
            md.index("## C. Category-wise Breakdown"),
            md.index("## D. Daily Averages"),
            md.index("## E. Cash Flow and Estimated Balance"),
            md.index("## F. Prepaid / Advance Tracker"),
            md.index("## G. Balance-only Adjustments"),
        ]
        assert positions == sorted(positions)

        # Excel generation creates 5 sheets with expected content
        xlsx_path = build_monthly_excel(conn, mk, output_path=tmp_path / f"test_{mk}.xlsx")
        assert xlsx_path.exists()
        wb = openpyxl.load_workbook(xlsx_path)
        assert wb.sheetnames == [
            "Summary & Cash Flow",
            "Category Breakdown",
            "Daily Breakdown",
            "Transactions",
            "Prepaid & Adjustments",
        ]


def test_correction_in_place_and_reconciliation(tmp_path: Path):
    db_file = tmp_path / "corr.db"
    init_db(db_file)
    today = today_ist()
    mk = month_key_from_date(today)

    with get_conn(db_file) as conn:
        set_opening_balances(conn, mk, opening_bank_balance=1000.0)
        tid = add_transaction(conn, txn_date=today, entry_type="actual_expense", amount=100.0, category="Coffee", description="Latte")
        update_transaction(conn, tid, amount=180.0, reason="Fix latte price")
        rows = conn.execute("SELECT * FROM transactions WHERE is_deleted = 0").fetchall()
        assert len(rows) == 1
        assert rows[0]["amount"] == 180.0

        # Confirm actual balance 800.0 (estimated is 820.0 -> -20.0 balance adjustment)
        rec = confirm_actual_bank_balance(conn, mk, actual_balance=800.0, reconcile_as_adjustment=True)
        assert rec["difference"] == -20.0
        report = generate_monthly_report_data(conn, month_key=mk)
        assert report["section_a"]["snapshot"]["estimated_bank_balance"] == 800.0
        assert len(report["section_g"]["adjustments"]) == 1
        assert report["section_g"]["net_adjustment"] == -20.0


def test_api_chat_and_excel_download(tmp_path: Path):
    db_file = tmp_path / "api.db"
    app = create_app(db_path=db_file, enable_scheduler=False)
    with TestClient(app) as client:
        # Send batch chat message
        r1 = client.post("/api/chat", json={"message": "60 food yesterday, 140 coffee today"})
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["status"] == "ok"
        assert d1["report"]["section_a"]["snapshot"]["food_spending"] == 60.0
        assert d1["report"]["section_a"]["snapshot"]["coffee_spending"] == 140.0
        assert "## G. Balance-only Adjustments" in d1["markdown"]

        # Correction via chat
        r2 = client.post("/api/chat", json={"message": "change yesterday food to 90"})
        assert r2.status_code == 200
        d2 = r2.json()
        assert d2["report"]["section_a"]["snapshot"]["food_spending"] == 90.0
        assert d2["report"]["section_a"]["snapshot"]["expense_txn_count"] == 2

        # Download Excel
        mk = d2["month_key"]
        r3 = client.get(f"/api/export/{mk}")
        assert r3.status_code == 200
        assert "spreadsheetml" in r3.headers["content-type"]
        assert len(r3.content) > 2000

        # PWA HTML loads cleanly & health endpoint works
        assert client.get("/health").json() == {"status": "ok"}
        home = client.get("/")
        assert home.status_code == 200
        assert "Expense Bot" in home.text

        # PIN lock enforcement
        client.post("/api/settings", json={"pin": "4321"})
        assert client.get(f"/api/report/{mk}").status_code == 401
        assert client.get(f"/api/report/{mk}", headers={"X-App-Pin": "4321"}).status_code == 200


def test_month_rollover_and_adjustment_isolation(tmp_path: Path):
    db_file = tmp_path / "rollover.db"
    init_db(db_file)
    with get_conn(db_file) as conn:
        set_opening_balances(conn, "2026-11", opening_bank_balance=20000.0, opening_cash_held=500.0)
        add_transaction(conn, txn_date=date(2026, 11, 10), entry_type="actual_expense", amount=5000.0, category="Food", description="Nov food")
        add_transaction(conn, txn_date=date(2026, 11, 15), entry_type="prepaid", amount=2000.0, category="Prepaid / Advance", description="WiFi Advance", validity_usage="Nov-Jan")
        add_transaction(conn, txn_date=date(2026, 11, 30), entry_type="balance_adjustment", amount=-100.0, category="Balance Reconciliation", description="Nov diff")

        # December should inherit Nov closing bank = 20000 - 5000 - 2000 - 100 = 12900.00
        # Carry forward prepaid item, and NOT carry forward Nov balance_adjustment
        dec_report = generate_monthly_report_data(conn, month_key="2026-12", reference_date=date(2026, 12, 5))
        assert dec_report["section_a"]["snapshot"]["estimated_bank_balance"] == 12900.00
        assert len(dec_report["section_f"]["items"]) == 1
        assert dec_report["section_f"]["items"][0]["item"] == "WiFi Advance"
        assert len(dec_report["section_g"]["adjustments"]) == 0


def test_postgres_placeholder_translation():
    sql = "SELECT * FROM transactions WHERE month_key = ? AND description != 'what?' AND id = ?"
    assert _translate_qmarks_to_pct_s(sql) == (
        "SELECT * FROM transactions WHERE month_key = %s AND description != 'what?' AND id = %s"
    )

