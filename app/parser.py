"""Two-speed transaction & command parser (instant IST regex + optional Gemini fallback)."""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import date, timedelta
from typing import Any

import httpx

from app.config import now_ist, today_ist, yesterday_ist
from app.database import get_setting

MONTH_NAMES = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}

CATEGORY_KEYWORDS: list[tuple[str, list[str]]] = [
    ("Coffee", ["coffee", "cappuccino", "latte", "espresso", "americano", "cold brew", "starbucks", "blue tokai", "third wave"]),
    ("Food", ["food", "lunch", "dinner", "breakfast", "snack", "snacks", "meal", "thali", "tiffin", "biryani", "pizza", "burger", "swiggy", "zomato", "restaurant", "dhaba", "canteen", "chai", "tea"]),
    ("Rent", ["rent", "pg rent", "house rent", "room rent"]),
    ("Electricity", ["electricity", "power bill", "electric bill", "bescom", "eb bill"]),
    ("Protein / Supplements", ["protein", "whey", "creatine", "supplement", "supplements", "vitamin", "vitamins", "omega", "multivitamin"]),
    ("Cleaning / Household", ["cleaning", "household", "detergent", "surf", "harpic", "maid", "broom", "mop", "utensil", "soap", "tissue"]),
    ("Instamart / Groceries", ["instamart", "groceries", "grocery", "blinkit", "zepto", "bigbasket", "dmart", "milk", "bread", "eggs", "vegetables", "veggies", "fruits", "paneer"]),
    ("Clothes / Ironing", ["clothes", "clothing", "ironing", "iron", "laundry", "dhobi", "dry clean", "shirt", "tshirt", "jeans", "shoes", "myntra", "ajio"]),
    ("Transport", ["transport", "uber", "ola", "rapido", "auto", "rickshaw", "cab", "taxi", "metro", "bus", "petrol", "diesel", "fuel", "train", "irctc", "flight", "parking", "toll"]),
    ("Entertainment / Movies", ["entertainment", "movie", "movies", "cinema", "pvr", "inox", "bookmyshow", "netflix", "prime", "spotify", "concert", "game"]),
    ("Bank Charges", ["bank charge", "bank charges", "sms charge", "sms fee", "debit card fee", "atm fee", "bank fee"]),
]


def extract_date_from_text(text: str, default_date: date | None = None) -> tuple[date, str]:
    """Extract an IST date from text and return (resolved_date, text_without_date_phrase)."""
    ref_today = default_date or today_ist()
    ref_yesterday = ref_today - timedelta(days=1)
    cleaned = text

    # ISO YYYY-MM-DD
    iso_m = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", cleaned)
    if iso_m:
        parsed = date.fromisoformat(iso_m.group(1))
        cleaned = (cleaned[: iso_m.start()] + " " + cleaned[iso_m.end() :]).strip()
        return parsed, cleaned

    # DD/MM/YYYY or DD-MM-YYYY
    dmy_m = re.search(r"\b(\d{1,2})[/-](\d{1,2})(?:[/-](20\d{2}))?\b", cleaned)
    if dmy_m:
        day_val = int(dmy_m.group(1))
        mon_val = int(dmy_m.group(2))
        yr_val = int(dmy_m.group(3)) if dmy_m.group(3) else ref_today.year
        if 1 <= mon_val <= 12 and 1 <= day_val <= 31:
            try:
                parsed = date(yr_val, mon_val, day_val)
                cleaned = (cleaned[: dmy_m.start()] + " " + cleaned[dmy_m.end() :]).strip()
                return parsed, cleaned
            except ValueError:
                pass

    # "5 dec", "dec 5", "1st dec"
    mon_pat = "|".join(MONTH_NAMES.keys())
    m1 = re.search(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+({mon_pat})\b", cleaned, re.IGNORECASE)
    if m1:
        day_val = int(m1.group(1))
        mon_val = MONTH_NAMES[m1.group(2).lower()]
        try:
            parsed = date(ref_today.year, mon_val, day_val)
            cleaned = (cleaned[: m1.start()] + " " + cleaned[m1.end() :]).strip()
            return parsed, cleaned
        except ValueError:
            pass

    m2 = re.search(rf"\b({mon_pat})\s+(\d{{1,2}})(?:st|nd|rd|th)?\b", cleaned, re.IGNORECASE)
    if m2:
        mon_val = MONTH_NAMES[m2.group(1).lower()]
        day_val = int(m2.group(2))
        try:
            parsed = date(ref_today.year, mon_val, day_val)
            cleaned = (cleaned[: m2.start()] + " " + cleaned[m2.end() :]).strip()
            return parsed, cleaned
        except ValueError:
            pass

    if re.search(r"\byesterday\b", cleaned, re.IGNORECASE):
        cleaned = re.sub(r"\byesterday\b", " ", cleaned, flags=re.IGNORECASE).strip()
        return ref_yesterday, cleaned

    if re.search(r"\bday before yesterday\b", cleaned, re.IGNORECASE):
        cleaned = re.sub(r"\bday before yesterday\b", " ", cleaned, flags=re.IGNORECASE).strip()
        return ref_today - timedelta(days=2), cleaned

    if re.search(r"\btoday\b", cleaned, re.IGNORECASE):
        cleaned = re.sub(r"\btoday\b", " ", cleaned, flags=re.IGNORECASE).strip()
        return ref_today, cleaned

    return ref_today, cleaned


def _detect_payment_mode(text: str) -> tuple[str, str]:
    """Detect whether the transaction used cash or bank/UPI."""
    lower = text.lower()
    if re.search(r"\b(via\s+cash|by\s+cash|in\s+cash|cash)\b", lower) and not re.search(
        r"\b(cashback|cash\s*withdrawal|atm|upi\s*to\s*cash|cash\s*deposit)\b", lower
    ):
        cleaned = re.sub(r"\b(via\s+cash|by\s+cash|in\s+cash|cash)\b", " ", text, flags=re.IGNORECASE).strip()
        return "cash", re.sub(r"\s+", " ", cleaned)
    cleaned = re.sub(r"\b(via\s+upi|by\s+upi|via\s+bank|via\s+card)\b", " ", text, flags=re.IGNORECASE).strip()
    return "bank", re.sub(r"\s+", " ", cleaned)


def _match_category(text: str, custom_categories: list[str] | None = None) -> str:
    """Match category while strictly keeping Food and Coffee separate."""
    lower = text.lower()
    for cat_name, keywords in CATEGORY_KEYWORDS:
        for kw in keywords:
            if re.search(rf"\b{re.escape(kw)}\b", lower):
                return cat_name

    if custom_categories:
        for cat in custom_categories:
            if cat.lower() in lower:
                return cat

    return "Miscellaneous"


def _extract_amount(text: str) -> tuple[float | None, str]:
    """Extract first numeric amount (supporting ₹ and commas) and return remaining text."""
    m = re.search(r"(?:₹|rs\.?|inr)?\s*(\d[\d,]*(?:\.\d{1,2})?)\b", text, re.IGNORECASE)
    if not m:
        return None, text
    val = float(m.group(1).replace(",", ""))
    rem = (text[: m.start()] + " " + text[m.end() :]).strip()
    rem = re.sub(r"\s+", " ", rem)
    return val, rem


def _parse_single_clause(
    clause: str,
    default_date: date,
    custom_categories: list[str],
) -> dict[str, Any] | None:
    """Parse one transaction clause into a structured ledger action."""
    raw = clause.strip()
    if not raw:
        return None

    txn_date, after_date = extract_date_from_text(raw, default_date)
    amount, after_amt = _extract_amount(after_date)
    if amount is None or amount <= 0:
        return None

    lower = raw.lower()
    payment_mode, clean_desc = _detect_payment_mode(after_amt)
    clean_desc = re.sub(r"^(?:on|for|at|spent|paid|got|received)\s+", "", clean_desc, flags=re.IGNORECASE).strip()
    clean_desc = re.sub(r"\s+(?:on|for|at)$", "", clean_desc, flags=re.IGNORECASE).strip()

    # Check special non-expense classifications first
    if re.search(r"\b(cashback|cash back)\b", lower):
        return {
            "action": "add_transaction",
            "entry_type": "cashback",
            "payment_mode": payment_mode,
            "category": "Cashback",
            "amount": amount,
            "txn_date": txn_date,
            "description": clean_desc or "Cashback received",
        }

    if re.search(r"\b(salary|stipend|income|dividend|bonus|freelance)\b", lower):
        return {
            "action": "add_transaction",
            "entry_type": "income",
            "payment_mode": payment_mode,
            "category": "Income",
            "amount": amount,
            "txn_date": txn_date,
            "description": clean_desc or "Income",
        }

    if re.search(r"\b(reimburse|reimbursement|reimbursed)\b", lower):
        return {
            "action": "add_transaction",
            "entry_type": "reimbursement",
            "payment_mode": payment_mode,
            "category": "Reimbursement",
            "amount": amount,
            "txn_date": txn_date,
            "description": clean_desc or "Reimbursement",
        }

    if re.search(r"\b(atm|withdraw|withdrawal|upi\s*to\s*cash|cash\s*withdraw)\b", lower):
        return {
            "action": "add_transaction",
            "entry_type": "cash_withdrawal",
            "payment_mode": "bank",
            "category": "Cash Withdrawal",
            "amount": amount,
            "txn_date": txn_date,
            "description": clean_desc or "Cash withdrawal",
        }

    if re.search(r"\b(cash\s*deposit|deposited\s*cash)\b", lower):
        return {
            "action": "add_transaction",
            "entry_type": "cash_deposit",
            "payment_mode": "bank",
            "category": "Cash Deposit",
            "amount": amount,
            "txn_date": txn_date,
            "description": clean_desc or "Cash deposit to bank",
        }

    if re.search(r"\b(prepaid|advance|recharge|membership|pass|subscription\s*pack)\b", lower):
        val_match = re.search(r"(\d+\s*(?:day|days|month|months|year|years|week|weeks))", lower)
        validity = val_match.group(1) if val_match else "Advance / Earmarked"
        return {
            "action": "add_transaction",
            "entry_type": "prepaid",
            "payment_mode": payment_mode,
            "category": "Prepaid / Advance",
            "amount": amount,
            "txn_date": txn_date,
            "description": clean_desc or "Prepaid item",
            "validity_usage": validity,
        }

    if re.search(r"\b(invest|investment|stock|stocks|sip|mutual\s*fund|zerodha|groww|etf|transfer)\b", lower):
        is_inv = any(k in lower for k in ("invest", "stock", "sip", "mutual", "zerodha", "groww", "etf"))
        return {
            "action": "add_transaction",
            "entry_type": "transfer_investment",
            "payment_mode": "bank",
            "category": "Stock / Investments" if is_inv else "Transfer",
            "amount": amount,
            "txn_date": txn_date,
            "description": clean_desc or ("Stock / Investment" if is_inv else "Transfer"),
        }

    category = _match_category(raw, custom_categories)
    return {
        "action": "add_transaction",
        "entry_type": "actual_expense",
        "payment_mode": payment_mode,
        "category": category,
        "amount": amount,
        "txn_date": txn_date,
        "description": clean_desc or category,
    }


def _try_gemini_parse(api_key: str, text: str, custom_categories: list[str]) -> dict[str, Any] | None:
    """Optional Gemini REST API fallback for complex natural language messages."""
    if not api_key.strip():
        return None

    ref_today = today_ist().isoformat()
    ref_yesterday = yesterday_ist().isoformat()
    prompt = (
        f"You are a parser for an Indian personal expense tracker (IST timezone). "
        f"Today is {ref_today}, yesterday is {ref_yesterday}. "
        f"Known categories: {custom_categories}. Keep Food and Coffee strictly separate.\n"
        f"Classify each transaction in the user message into one of: "
        f"actual_expense, income, cashback, transfer_investment, reimbursement, "
        f"balance_adjustment, prepaid, cash_withdrawal, cash_deposit.\n"
        f"Return STRICT JSON only:\n"
        f'{{"intent":"add_batch","items":[{{"entry_type":"...","payment_mode":"bank|cash","category":"...","amount":0.0,"txn_date":"YYYY-MM-DD","description":"...","validity_usage":""}}]}}\n'
        f"User message: {text}"
    )

    url = f"https://generativelanguage.googleapis.com/v1beta/models/gemini-2.0-flash:generateContent?key={api_key.strip()}"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.1},
    }
    try:
        with httpx.Client(timeout=12.0) as client:
            resp = client.post(url, json=payload)
            if resp.status_code != 200:
                return None
            data = resp.json()
            raw_txt = data["candidates"][0]["content"]["parts"][0]["text"]
            parsed = json.loads(raw_txt)
            items = parsed.get("items", [])
            if not items:
                return None
            normalized = []
            for item in items:
                amt = float(item.get("amount", 0))
                if amt <= 0:
                    continue
                normalized.append(
                    {
                        "action": "add_transaction",
                        "entry_type": item.get("entry_type", "actual_expense"),
                        "payment_mode": item.get("payment_mode", "bank"),
                        "category": item.get("category", "Miscellaneous"),
                        "amount": amt,
                        "txn_date": date.fromisoformat(item.get("txn_date", ref_today)),
                        "description": item.get("description", "Expense"),
                        "validity_usage": item.get("validity_usage", ""),
                    }
                )
            if normalized:
                return {"intent": "add_batch", "items": normalized}
    except Exception:
        return None
    return None


def parse_user_message(conn: sqlite3.Connection, message: str) -> dict[str, Any]:
    """Parse user chat message into a structured command for the ledger engine."""
    text = message.strip()
    if not text:
        return {"intent": "show_report"}

    lower = text.lower()
    custom_categories = [
        r["name"] for r in conn.execute("SELECT name FROM categories").fetchall()
    ]

    # 1. Explicit commands: report / summary / export / undo
    if re.fullmatch(r"(?:show\s+)?(?:report|summary|ledger|status)", lower):
        return {"intent": "show_report"}

    if re.fullmatch(r"(?:/?export|download\s+excel|excel)", lower):
        return {"intent": "export_excel"}

    if re.fullmatch(r"(?:undo|undo\s+last|delete\s+last|remove\s+last)", lower):
        return {"intent": "undo_last"}

    # 2. Prepaid consumption reminder (do not deduct again)
    if re.search(r"\b(used\s+prepaid|consumed\s+prepaid|used\s+advance)\b", lower):
        return {"intent": "prepaid_consumed_note", "text": text}

    # 3. Opening balance updates
    open_bank_m = re.search(
        r"\bopening\s+(?:bank\s+)?balance\s+(?:is\s+|to\s+|=)?\s*(?:₹|rs\.?)?\s*(\d[\d,]*(?:\.\d{1,2})?)",
        lower,
    )
    if open_bank_m:
        return {
            "intent": "set_opening_balance",
            "field": "bank",
            "amount": float(open_bank_m.group(1).replace(",", "")),
        }

    open_cash_m = re.search(
        r"\bopening\s+cash(?:\s+held)?\s+(?:is\s+|to\s+|=)?\s*(?:₹|rs\.?)?\s*(\d[\d,]*(?:\.\d{1,2})?)",
        lower,
    )
    if open_cash_m:
        return {
            "intent": "set_opening_balance",
            "field": "cash",
            "amount": float(open_cash_m.group(1).replace(",", "")),
        }

    open_inv_m = re.search(
        r"\bopening\s+investments?\s+(?:is\s+|to\s+|=)?\s*(?:₹|rs\.?)?\s*(\d[\d,]*(?:\.\d{1,2})?)",
        lower,
    )
    if open_inv_m:
        return {
            "intent": "set_opening_balance",
            "field": "investments",
            "amount": float(open_inv_m.group(1).replace(",", "")),
        }

    # 4. Actual bank balance confirmation / reconciliation
    actual_m = re.search(
        r"\b(?:actual|current|confirmed|real)\s+(?:bank\s+)?balance\s+(?:is\s+|=)?\s*(?:₹|rs\.?)?\s*(-?\d[\d,]*(?:\.\d{1,2})?)",
        lower,
    )
    if actual_m:
        return {
            "intent": "confirm_actual_balance",
            "amount": float(actual_m.group(1).replace(",", "")),
        }

    # 5. Balance-only adjustment direct entry
    if re.search(r"\bbalance[\s-]+only\s+adjustment\b", lower) or re.search(r"\breconciliation\s+adjustment\b", lower):
        txn_date, rem = extract_date_from_text(text)
        amt_m = re.search(r"([+-]?\s*(?:₹|rs\.?)?\s*\d[\d,]*(?:\.\d{1,2})?)", rem, re.IGNORECASE)
        if amt_m:
            amt_str = re.sub(r"[₹rs.\s,]", "", amt_m.group(1), flags=re.IGNORECASE)
            return {
                "intent": "add_batch",
                "items": [
                    {
                        "action": "add_transaction",
                        "entry_type": "balance_adjustment",
                        "payment_mode": "bank",
                        "category": "Balance Reconciliation",
                        "amount": float(amt_str),
                        "txn_date": txn_date,
                        "description": text,
                    }
                ],
            }

    # 6. Corrections / Edits (in-place update, never duplicate)
    edit_id_m = re.search(
        r"(?:correct|correction|edit|update|change|fix)\s+#?(\d+)\s+(?:to\s+)?(?:₹|rs\.?)?\s*(\d[\d,]*(?:\.\d{1,2})?)",
        lower,
    )
    if edit_id_m:
        return {
            "intent": "update_by_id",
            "txn_id": int(edit_id_m.group(1)),
            "amount": float(edit_id_m.group(2).replace(",", "")),
            "reason": text,
        }

    edit_kw_m = re.match(
        r"^(?:correct|correction|edit|update|change|fix)\b[:\s]*(.+)$",
        text,
        re.IGNORECASE,
    )
    if edit_kw_m:
        body = edit_kw_m.group(1)
        target_date, after_date = extract_date_from_text(body)
        has_explicit_date = target_date != today_ist() or bool(
            re.search(r"\b(today|yesterday|\d{4}-\d{2}-\d{2})\b", body, re.IGNORECASE)
        )
        new_amt, rem_text = _extract_amount(after_date)
        if new_amt is not None:
            rem_clean = re.sub(r"\b(?:to|for|amount|was|is)\b", " ", rem_text, flags=re.IGNORECASE).strip()
            rem_clean = re.sub(r"\s+", " ", rem_clean)
            return {
                "intent": "update_matching",
                "target_date": target_date if has_explicit_date else None,
                "keyword": rem_clean,
                "amount": new_amt,
                "reason": text,
            }

    # 7. Batch or single transaction parsing
    # If text starts with a date header like "yesterday: 60 coffee, 120 food"
    header_date = today_ist()
    clauses_source = text
    date_header_m = re.match(r"^(today|yesterday)\s*[:\-]\s*(.+)$", text, re.IGNORECASE)
    if date_header_m:
        header_date, _ = extract_date_from_text(date_header_m.group(1))
        clauses_source = date_header_m.group(2)

    raw_clauses = [c.strip() for c in re.split(r"[,\n;]+", clauses_source) if c.strip()]
    parsed_items: list[dict[str, Any]] = []
    # Check if the trailing clause specifies a shared date ("60 coffee, 120 food yesterday")
    trailing_date, _ = extract_date_from_text(raw_clauses[-1], header_date) if raw_clauses else (header_date, "")
    if len(raw_clauses) > 1 and trailing_date != header_date:
        # If earlier clauses had no explicit date, use trailing_date as default_date
        header_date = trailing_date

    for clause in raw_clauses:
        item = _parse_single_clause(clause, header_date, custom_categories)
        if item:
            parsed_items.append(item)

    if parsed_items:
        return {"intent": "add_batch", "items": parsed_items}

    # 8. Optional Gemini fallback if configured
    gemini_key = get_setting(conn, "gemini_api_key", "")
    if gemini_key:
        gem_res = _try_gemini_parse(gemini_key, text, custom_categories)
        if gem_res:
            return gem_res

    return {"intent": "unrecognized", "text": text}
