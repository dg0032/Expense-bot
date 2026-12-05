"""APScheduler month-end Excel archive and rollover automation in IST."""

from __future__ import annotations

import calendar
from pathlib import Path

from apscheduler.schedulers.background import BackgroundScheduler

from app.config import IST, month_key_from_date, now_ist, today_ist
from app.database import get_conn
from app.excel_export import build_monthly_excel
from app.ledger import ensure_month_account


def run_month_end_job(db_path: Path | None = None, force: bool = False) -> str | None:
    """Export and archive monthly Excel on the last day of the month (or if forced)."""
    today = today_ist()
    last_day = calendar.monthrange(today.year, today.month)[1]
    if not force and today.day != last_day:
        return None

    mk = month_key_from_date(today)
    with get_conn(db_path) as conn:
        path = build_monthly_excel(conn, mk)
        conn.execute("UPDATE monthly_accounts SET is_closed = 1 WHERE month_key = ?", (mk,))
    return str(path)


def catch_up_unarchived_prior_month(db_path: Path | None = None) -> None:
    """Archive any prior month that has data and no monthly_archives row yet, and roll over."""
    current_mk = month_key_from_date(today_ist())
    with get_conn(db_path) as conn:
        prior_rows = conn.execute(
            """
            SELECT DISTINCT month_key FROM transactions
            WHERE month_key < ? AND is_deleted = 0
            ORDER BY month_key ASC
            """,
            (current_mk,),
        ).fetchall()

        for row in prior_rows:
            mk = row["month_key"]
            archived = conn.execute(
                "SELECT month_key FROM monthly_archives WHERE month_key = ?", (mk,)
            ).fetchone()
            if not archived:
                build_monthly_excel(conn, mk)
                conn.execute("UPDATE monthly_accounts SET is_closed = 1 WHERE month_key = ?", (mk,))

        # Ensure current month exists with carried-forward opening balances
        ensure_month_account(conn, current_mk)


def start_scheduler(db_path: Path | None = None) -> BackgroundScheduler:
    """Start the background IST scheduler for month-end Excel generation."""
    catch_up_unarchived_prior_month(db_path)
    scheduler = BackgroundScheduler(timezone=IST)
    scheduler.add_job(
        run_month_end_job,
        trigger="cron",
        hour=23,
        minute=55,
        kwargs={"db_path": db_path},
        id="month_end_excel_job",
        replace_existing=True,
    )
    scheduler.start()
    return scheduler
