"""Application configuration, IST helpers, environment overrides, and INR formatting."""

from __future__ import annotations

import os
from datetime import date, datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("EXPENSE_BOT_DATA_DIR", str(BASE_DIR / "data")))
EXPORTS_DIR = Path(os.environ.get("EXPENSE_BOT_EXPORTS_DIR", str(BASE_DIR / "exports")))
STATIC_DIR = BASE_DIR / "static"
DB_PATH = DATA_DIR / "expense_bot.db"
DATABASE_URL = os.environ.get("DATABASE_URL", "").strip()
ENV_DEFAULT_PIN = os.environ.get("EXPENSE_BOT_PIN", "").strip()
ENV_GEMINI_API_KEY = os.environ.get("EXPENSE_BOT_GEMINI_API_KEY", "").strip()

DEFAULT_CATEGORIES: list[dict[str, object]] = [
    {"name": "Rent", "exclude_from_avg": False, "is_fixed": True},
    {"name": "Food", "exclude_from_avg": False, "is_fixed": False},
    {"name": "Coffee", "exclude_from_avg": False, "is_fixed": False},
    {"name": "Electricity", "exclude_from_avg": False, "is_fixed": False},
    {"name": "Protein / Supplements", "exclude_from_avg": False, "is_fixed": False},
    {"name": "Cleaning / Household", "exclude_from_avg": False, "is_fixed": False},
    {"name": "Instamart / Groceries", "exclude_from_avg": False, "is_fixed": False},
    {"name": "Clothes / Ironing", "exclude_from_avg": False, "is_fixed": False},
    {"name": "Transport", "exclude_from_avg": False, "is_fixed": False},
    {"name": "Entertainment / Movies", "exclude_from_avg": False, "is_fixed": False},
    {"name": "Bank Charges", "exclude_from_avg": True, "is_fixed": False},
    {"name": "Miscellaneous", "exclude_from_avg": False, "is_fixed": False},
]

ENTRY_TYPES = (
    "actual_expense",
    "income",
    "cashback",
    "transfer_investment",
    "reimbursement",
    "balance_adjustment",
    "prepaid",
    "cash_withdrawal",
    "cash_deposit",
)

ENTRY_TYPE_LABELS: dict[str, str] = {
    "actual_expense": "Expense",
    "income": "Income",
    "cashback": "Cashback",
    "transfer_investment": "Transfer / Investment",
    "reimbursement": "Reimbursement",
    "balance_adjustment": "Balance Adjustment",
    "prepaid": "Prepaid / Advance",
    "cash_withdrawal": "Cash Withdrawal",
    "cash_deposit": "Cash Deposit",
}


def ensure_directories() -> None:
    """Ensure runtime data and export directories exist."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    EXPORTS_DIR.mkdir(parents=True, exist_ok=True)


def now_ist() -> datetime:
    """Return current datetime in Indian Standard Time (IST)."""
    return datetime.now(IST)


def today_ist() -> date:
    """Return current calendar date in IST."""
    return now_ist().date()


def yesterday_ist() -> date:
    """Return yesterday's calendar date in IST."""
    return today_ist() - timedelta(days=1)


def month_key_from_date(d: date) -> str:
    """Return YYYY-MM month key for a date."""
    return d.strftime("%Y-%m")


def to_decimal(value: float | int | str | Decimal) -> Decimal:
    """Convert numeric input to a 2-decimal-place Decimal."""
    return Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def format_inr(amount: float | int | Decimal, signed: bool = False) -> str:
    """Format a number in Indian Rupee notation with two decimal places."""
    dec = to_decimal(amount)
    negative = dec < 0
    abs_val = abs(dec)
    integer_part, frac_part = f"{abs_val:.2f}".split(".")

    if len(integer_part) > 3:
        last_three = integer_part[-3:]
        rest = integer_part[:-3]
        groups: list[str] = []
        while len(rest) > 2:
            groups.insert(0, rest[-2:])
            rest = rest[:-2]
        if rest:
            groups.insert(0, rest)
        formatted_int = ",".join(groups) + "," + last_three
    else:
        formatted_int = integer_part

    prefix = "-" if negative else ("+" if signed and dec > 0 else "")
    return f"{prefix}₹{formatted_int}.{frac_part}"
