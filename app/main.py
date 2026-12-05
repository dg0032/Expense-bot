"""FastAPI application serving the mobile PWA UI, chatbot, ledger API, and Excel downloads."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import asynccontextmanager
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app.config import (
    DB_PATH,
    ENTRY_TYPES,
    STATIC_DIR,
    format_inr,
    month_key_from_date,
    now_ist,
    to_decimal,
    today_ist,
)
from app.database import get_conn, get_setting, init_db, insert_returning_id, record_audit, set_setting
from app.excel_export import build_monthly_excel
from app.ledger import (
    _compute_raw_balances_for_month,
    add_transaction,
    confirm_actual_bank_balance,
    ensure_month_account,
    generate_monthly_report_data,
    set_opening_balances,
    soft_delete_transaction,
    update_transaction,
)
from app.parser import parse_user_message
from app.report_formatter import format_report_markdown
from app.scheduler import start_scheduler


def _hash_pin(pin: str) -> str:
    return hashlib.sha256(pin.strip().encode("utf-8")).hexdigest()


# ------------------------------------------------------------------
# Pydantic Models
# ------------------------------------------------------------------
class ChatRequest(BaseModel):
    message: str
    month_key: str | None = None


class ReconcileRequest(BaseModel):
    month_key: str
    actual_balance: float
    mode: str = Field(pattern="^(adjustment|confirm_only)$")
    note: str = "Bank balance reconciliation"


class TransactionCreate(BaseModel):
    txn_date: date
    entry_type: str
    payment_mode: str = "bank"
    category: str
    amount: float
    description: str
    validity_usage: str = ""
    source: str = "manual"


class TransactionUpdate(BaseModel):
    txn_date: date | None = None
    entry_type: str | None = None
    payment_mode: str | None = None
    category: str | None = None
    amount: float | None = None
    description: str | None = None
    reason: str = "Edited in UI"


class BalanceUpdate(BaseModel):
    opening_bank_balance: float | None = None
    opening_cash_held: float | None = None
    opening_investments: float | None = None


class PrepaidCreate(BaseModel):
    item: str
    amount: float
    payment_date: date
    validity_usage: str
    payment_mode: str = "bank"


class PrepaidPatch(BaseModel):
    status: str = Field(pattern="^(Active|Used|Expired|Cancelled)$")
    validity_usage: str | None = None


class CategoryCreate(BaseModel):
    name: str
    exclude_from_avg: bool = False
    is_fixed: bool = False


class RecurringCreate(BaseModel):
    title: str
    amount: float
    category: str
    entry_type: str = "actual_expense"
    payment_mode: str = "bank"
    day_of_month: int = 1


class SettingsUpdate(BaseModel):
    pin: str | None = None
    clear_pin: bool = False
    gemini_api_key: str | None = None
    auto_export_enabled: bool | None = None


class PinVerifyRequest(BaseModel):
    pin: str


class WebhookIngest(BaseModel):
    text: str
    source: str = "webhook"


def create_app(db_path: Path | None = None, enable_scheduler: bool = True) -> FastAPI:
    """Create and configure the FastAPI application."""
    target_db = db_path

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        init_db(target_db)
        sched = start_scheduler(target_db) if enable_scheduler else None
        try:
            yield
        finally:
            if sched:
                sched.shutdown(wait=False)

    app = FastAPI(title="Personal Expense Tracker & Excel Bot", lifespan=lifespan)

    def get_db():
        with get_conn(target_db) as conn:
            yield conn

    def require_pin(
        x_app_pin: str = Header(default=""),
        conn: sqlite3.Connection = Depends(get_db),
    ) -> None:
        stored_hash = get_setting(conn, "pin_hash", "")
        if stored_hash and _hash_pin(x_app_pin) != stored_hash:
            raise HTTPException(status_code=401, detail="PIN required or incorrect.")

    # ------------------------------------------------------------------
    # Auth & Settings
    # ------------------------------------------------------------------
    @app.get("/health")
    def health_check() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/auth/status")
    def auth_status(conn: sqlite3.Connection = Depends(get_db)) -> dict[str, Any]:
        return {"pin_enabled": bool(get_setting(conn, "pin_hash", ""))}

    @app.post("/api/auth/verify")
    def auth_verify(body: PinVerifyRequest, conn: sqlite3.Connection = Depends(get_db)) -> dict[str, Any]:
        stored_hash = get_setting(conn, "pin_hash", "")
        if not stored_hash:
            return {"ok": True}
        if _hash_pin(body.pin) != stored_hash:
            raise HTTPException(status_code=401, detail="Incorrect PIN.")
        return {"ok": True}

    @app.get("/api/settings", dependencies=[Depends(require_pin)])
    def get_settings_api(conn: sqlite3.Connection = Depends(get_db)) -> dict[str, Any]:
        gem = get_setting(conn, "gemini_api_key", "")
        return {
            "pin_enabled": bool(get_setting(conn, "pin_hash", "")),
            "gemini_configured": bool(gem),
            "auto_export_enabled": get_setting(conn, "auto_export_enabled", "true") == "true",
        }

    @app.post("/api/settings", dependencies=[Depends(require_pin)])
    def update_settings_api(body: SettingsUpdate, conn: sqlite3.Connection = Depends(get_db)) -> dict[str, Any]:
        if body.clear_pin:
            set_setting(conn, "pin_hash", "")
        elif body.pin is not None and body.pin.strip():
            set_setting(conn, "pin_hash", _hash_pin(body.pin))
        if body.gemini_api_key is not None:
            set_setting(conn, "gemini_api_key", body.gemini_api_key.strip())
        if body.auto_export_enabled is not None:
            set_setting(conn, "auto_export_enabled", "true" if body.auto_export_enabled else "false")
        return {"ok": True}

    # ------------------------------------------------------------------
    # Chat Bot & Webhook Endpoints
    # ------------------------------------------------------------------
    def _save_chat_pair(
        conn: sqlite3.Connection,
        user_text: str,
        assistant_text: str,
        meta: dict[str, Any],
    ) -> None:
        ts = now_ist().isoformat()
        conn.execute(
            "INSERT INTO chat_messages (role, content, meta_json, created_at) VALUES (?, ?, ?, ?)",
            ("user", user_text, "{}", ts),
        )
        conn.execute(
            "INSERT INTO chat_messages (role, content, meta_json, created_at) VALUES (?, ?, ?, ?)",
            ("assistant", assistant_text, json.dumps(meta, default=str), ts),
        )

    @app.get("/api/chat/history", dependencies=[Depends(require_pin)])
    def chat_history(limit: int = 30, conn: sqlite3.Connection = Depends(get_db)) -> list[dict[str, Any]]:
        rows = conn.execute(
            "SELECT id, role, content, meta_json, created_at FROM chat_messages ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        items = []
        for r in reversed(rows):
            items.append(
                {
                    "id": r["id"],
                    "role": r["role"],
                    "content": r["content"],
                    "meta": json.loads(r["meta_json"] or "{}"),
                    "created_at": r["created_at"],
                }
            )
        return items

    @app.delete("/api/chat/history", dependencies=[Depends(require_pin)])
    def clear_chat_history(conn: sqlite3.Connection = Depends(get_db)) -> dict[str, Any]:
        conn.execute("DELETE FROM chat_messages")
        return {"ok": True}

    def _process_chat_command(
        conn: sqlite3.Connection,
        message_text: str,
        month_key: str | None = None,
        source: str = "chat",
    ) -> dict[str, Any]:
        mk = month_key or month_key_from_date(today_ist())
        parsed = parse_user_message(conn, message_text)
        intent = parsed["intent"]
        highlight_ids: list[int] = []
        target_mk = mk

        if intent == "add_batch":
            for item in parsed["items"]:
                tid = add_transaction(
                    conn,
                    txn_date=item["txn_date"],
                    entry_type=item["entry_type"],
                    amount=item["amount"],
                    category=item["category"],
                    description=item["description"],
                    payment_mode=item.get("payment_mode", "bank"),
                    source=source,
                    validity_usage=item.get("validity_usage", ""),
                )
                highlight_ids.append(tid)
                target_mk = month_key_from_date(item["txn_date"])

            report = generate_monthly_report_data(conn, month_key=target_mk, highlight_txn_ids=highlight_ids)
            md = format_report_markdown(report)
            meta = {"type": "full_report", "month_key": target_mk, "highlight_txn_ids": highlight_ids, "report": report}
            _save_chat_pair(conn, message_text, md, meta)
            return {"status": "ok", "notice": f"Recorded {len(highlight_ids)} entry(ies).", **meta, "markdown": md}

        if intent == "show_report":
            report = generate_monthly_report_data(conn, month_key=target_mk)
            md = format_report_markdown(report)
            meta = {"type": "full_report", "month_key": target_mk, "highlight_txn_ids": [], "report": report}
            _save_chat_pair(conn, message_text, md, meta)
            return {"status": "ok", "notice": "Current monthly report.", **meta, "markdown": md}

        if intent == "export_excel":
            path = build_monthly_excel(conn, target_mk)
            report = generate_monthly_report_data(conn, month_key=target_mk)
            md = format_report_markdown(report)
            meta = {
                "type": "full_report",
                "month_key": target_mk,
                "export_url": f"/api/export/{target_mk}",
                "export_filename": path.name,
                "report": report,
            }
            _save_chat_pair(conn, message_text, md, meta)
            return {"status": "ok", "notice": f"Excel ready: {path.name}", **meta, "markdown": md}

        if intent == "undo_last":
            last = conn.execute(
                "SELECT id, month_key FROM transactions WHERE is_deleted = 0 ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if not last:
                reply = "There are no active transactions to undo."
                _save_chat_pair(conn, message_text, reply, {"type": "info"})
                return {"status": "info", "notice": reply, "markdown": reply}
            soft_delete_transaction(conn, last["id"], reason="Chat undo")
            report = generate_monthly_report_data(conn, month_key=last["month_key"])
            md = format_report_markdown(report)
            meta = {"type": "full_report", "month_key": last["month_key"], "report": report}
            _save_chat_pair(conn, message_text, md, meta)
            return {"status": "ok", "notice": f"Undid transaction #{last['id']}.", **meta, "markdown": md}

        if intent == "set_opening_balance":
            field = parsed["field"]
            amt = parsed["amount"]
            if field == "bank":
                set_opening_balances(conn, target_mk, opening_bank_balance=amt)
            elif field == "cash":
                set_opening_balances(conn, target_mk, opening_cash_held=amt)
            else:
                set_opening_balances(conn, target_mk, opening_investments=amt)
            report = generate_monthly_report_data(conn, month_key=target_mk)
            md = format_report_markdown(report)
            meta = {"type": "full_report", "month_key": target_mk, "report": report}
            _save_chat_pair(conn, message_text, md, meta)
            return {"status": "ok", "notice": f"Updated opening {field} balance to {format_inr(amt)}.", **meta, "markdown": md}

        if intent == "confirm_actual_balance":
            actual_val = to_decimal(parsed["amount"])
            acct = ensure_month_account(conn, target_mk)
            flows = _compute_raw_balances_for_month(
                conn,
                target_mk,
                to_decimal(acct["opening_bank_balance"]),
                to_decimal(acct["opening_cash_held"]),
                to_decimal(acct["opening_investments"]),
            )
            diff = actual_val - flows["estimated_bank"]
            if diff == Decimal("0.00"):
                confirm_actual_bank_balance(conn, target_mk, float(actual_val), reconcile_as_adjustment=False)
                report = generate_monthly_report_data(conn, month_key=target_mk)
                md = format_report_markdown(report)
                meta = {"type": "full_report", "month_key": target_mk, "report": report}
                _save_chat_pair(conn, message_text, md, meta)
                return {"status": "ok", "notice": "Actual bank balance matches estimated balance!", **meta, "markdown": md}

            msg = (
                f"Estimated balance is **{format_inr(flows['estimated_bank'])}**, while your actual balance is "
                f"**{format_inr(actual_val)}** (difference: **{format_inr(diff, signed=True)}**).\n\n"
                f"Choose how to handle the difference:"
            )
            meta = {
                "type": "reconcile_prompt",
                "month_key": target_mk,
                "estimated": float(flows["estimated_bank"]),
                "actual": float(actual_val),
                "difference": float(diff),
            }
            _save_chat_pair(conn, message_text, msg, meta)
            return {"status": "needs_action", "notice": "Balance difference detected.", **meta, "markdown": msg}

        if intent == "update_by_id":
            updated = update_transaction(
                conn,
                parsed["txn_id"],
                amount=parsed["amount"],
                reason=parsed["reason"],
            )
            report = generate_monthly_report_data(
                conn, month_key=updated["month_key"], highlight_txn_ids=[updated["id"]]
            )
            md = format_report_markdown(report)
            meta = {"type": "full_report", "month_key": updated["month_key"], "highlight_txn_ids": [updated["id"]], "report": report}
            _save_chat_pair(conn, message_text, md, meta)
            return {"status": "ok", "notice": f"Updated #{updated['id']} in place.", **meta, "markdown": md}

        if intent == "update_matching":
            query = "SELECT * FROM transactions WHERE is_deleted = 0 AND month_key = ?"
            params: list[Any] = [target_mk]
            if parsed.get("target_date"):
                query += " AND txn_date = ?"
                params.append(parsed["target_date"].isoformat())
            rows = [dict(r) for r in conn.execute(query + " ORDER BY id DESC", params).fetchall()]
            kw = (parsed.get("keyword") or "").lower()
            matches = [
                r for r in rows
                if not kw or any(tok in (r["category"] + " " + r["description"]).lower() for tok in kw.split())
            ]
            if len(matches) >= 1 and (len(matches) == 1 or kw):
                target_row = matches[0]
                updated = update_transaction(
                    conn,
                    target_row["id"],
                    amount=parsed["amount"],
                    reason=parsed["reason"],
                )
                report = generate_monthly_report_data(
                    conn, month_key=updated["month_key"], highlight_txn_ids=[updated["id"]]
                )
                md = format_report_markdown(report)
                meta = {"type": "full_report", "month_key": updated["month_key"], "highlight_txn_ids": [updated["id"]], "report": report}
                _save_chat_pair(conn, message_text, md, meta)
                return {"status": "ok", "notice": f"Corrected #{updated['id']} ({updated['description']}) to {format_inr(parsed['amount'])}.", **meta, "markdown": md}

            reply = "Could not find a matching transaction to correct. Try specifying `#ID` (e.g. `edit #12 to 180`) or edit it directly in the Daily Entries table."
            _save_chat_pair(conn, message_text, reply, {"type": "info"})
            return {"status": "info", "notice": reply, "markdown": reply}

        if intent == "prepaid_consumed_note":
            report = generate_monthly_report_data(conn, month_key=target_mk)
            md = format_report_markdown(report)
            meta = {"type": "full_report", "month_key": target_mk, "report": report}
            _save_chat_pair(conn, message_text, md, meta)
            return {
                "status": "ok",
                "notice": "Noted — prepaid usage is NOT deducted again.",
                **meta,
                "markdown": md,
            }

        help_msg = (
            "I couldn't parse an amount or command from that. Try examples like:\n"
            "- `60 food yesterday`\n"
            "- `150 coffee, 240 groceries instamart`\n"
            "- `50000 salary` / `45 cashback gpay` / `2000 atm`\n"
            "- `prepaid 4500 gym 3 months`\n"
            "- `actual balance 24500` or `change yesterday coffee to 180`"
        )
        _save_chat_pair(conn, message_text, help_msg, {"type": "info"})
        return {"status": "info", "notice": "Unrecognized format.", "markdown": help_msg}

    @app.post("/api/chat", dependencies=[Depends(require_pin)])
    def chat_endpoint(body: ChatRequest, conn: sqlite3.Connection = Depends(get_db)) -> dict[str, Any]:
        return _process_chat_command(conn, body.message, body.month_key, source="chat")

    @app.post("/api/chat/reconcile", dependencies=[Depends(require_pin)])
    def reconcile_endpoint(body: ReconcileRequest, conn: sqlite3.Connection = Depends(get_db)) -> dict[str, Any]:
        reconcile_adj = body.mode == "adjustment"
        res = confirm_actual_bank_balance(
            conn,
            body.month_key,
            body.actual_balance,
            reconcile_as_adjustment=reconcile_adj,
            note=body.note,
        )
        hl = [res["adjustment_txn_id"]] if res.get("adjustment_txn_id") else []
        report = generate_monthly_report_data(conn, month_key=body.month_key, highlight_txn_ids=hl)
        md = format_report_markdown(report)
        meta = {"type": "full_report", "month_key": body.month_key, "highlight_txn_ids": hl, "report": report}
        _save_chat_pair(conn, f"[Reconcile actual balance -> {format_inr(body.actual_balance)}]", md, meta)
        return {"status": "ok", "notice": "Bank balance reconciled.", **meta, "markdown": md}

    @app.post("/api/webhook/ingest", dependencies=[Depends(require_pin)])
    def webhook_ingest(body: WebhookIngest, conn: sqlite3.Connection = Depends(get_db)) -> dict[str, Any]:
        return _process_chat_command(conn, body.text, source=body.source)

    # ------------------------------------------------------------------
    # Report & Excel Endpoints
    # ------------------------------------------------------------------
    @app.get("/api/report/{month_key}", dependencies=[Depends(require_pin)])
    def get_report(month_key: str, conn: sqlite3.Connection = Depends(get_db)) -> dict[str, Any]:
        report = generate_monthly_report_data(conn, month_key=month_key)
        return {"report": report, "markdown": format_report_markdown(report)}

    @app.get("/api/months", dependencies=[Depends(require_pin)])
    def list_months(conn: sqlite3.Connection = Depends(get_db)) -> dict[str, Any]:
        current_mk = month_key_from_date(today_ist())
        ensure_month_account(conn, current_mk)
        rows = conn.execute(
            """
            SELECT m.month_key, m.is_closed, a.file_path, a.generated_at
            FROM monthly_accounts m
            LEFT JOIN monthly_archives a ON m.month_key = a.month_key
            ORDER BY m.month_key DESC
            """
        ).fetchall()
        return {
            "current_month": current_mk,
            "months": [dict(r) for r in rows],
        }

    @app.get("/api/export/{month_key}", dependencies=[Depends(require_pin)])
    def export_excel_endpoint(month_key: str, conn: sqlite3.Connection = Depends(get_db)):
        path = build_monthly_excel(conn, month_key)
        return FileResponse(
            path=path,
            filename=path.name,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )

    @app.get("/api/backup", dependencies=[Depends(require_pin)])
    def backup_json(conn: sqlite3.Connection = Depends(get_db)) -> JSONResponse:
        tables = ["monthly_accounts", "transactions", "prepaid_items", "categories", "recurring_templates", "audit_log"]
        dump = {
            "exported_at": now_ist().isoformat(),
            "data": {t: [dict(r) for r in conn.execute(f"SELECT * FROM {t}").fetchall()] for t in tables},
        }
        return JSONResponse(
            content=dump,
            headers={"Content-Disposition": f'attachment; filename="expense_backup_{today_ist().isoformat()}.json"'},
        )

    # ------------------------------------------------------------------
    # Full-Control CRUD Endpoints
    # ------------------------------------------------------------------
    @app.post("/api/transactions", dependencies=[Depends(require_pin)])
    def create_txn_api(body: TransactionCreate, conn: sqlite3.Connection = Depends(get_db)) -> dict[str, Any]:
        if body.entry_type not in ENTRY_TYPES:
            raise HTTPException(status_code=400, detail="Invalid entry_type")
        tid = add_transaction(
            conn,
            txn_date=body.txn_date,
            entry_type=body.entry_type,
            amount=body.amount,
            category=body.category,
            description=body.description,
            payment_mode=body.payment_mode,
            source=body.source,
            validity_usage=body.validity_usage,
        )
        mk = month_key_from_date(body.txn_date)
        report = generate_monthly_report_data(conn, month_key=mk, highlight_txn_ids=[tid])
        return {"id": tid, "report": report, "markdown": format_report_markdown(report)}

    @app.put("/api/transactions/{txn_id}", dependencies=[Depends(require_pin)])
    def update_txn_api(
        txn_id: int, body: TransactionUpdate, conn: sqlite3.Connection = Depends(get_db)
    ) -> dict[str, Any]:
        try:
            updated = update_transaction(
                conn,
                txn_id,
                txn_date=body.txn_date,
                entry_type=body.entry_type,
                payment_mode=body.payment_mode,
                category=body.category,
                amount=body.amount,
                description=body.description,
                reason=body.reason,
            )
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        report = generate_monthly_report_data(
            conn, month_key=updated["month_key"], highlight_txn_ids=[txn_id]
        )
        return {"transaction": updated, "report": report, "markdown": format_report_markdown(report)}

    @app.delete("/api/transactions/{txn_id}", dependencies=[Depends(require_pin)])
    def delete_txn_api(txn_id: int, conn: sqlite3.Connection = Depends(get_db)) -> dict[str, Any]:
        try:
            deleted = soft_delete_transaction(conn, txn_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc))
        report = generate_monthly_report_data(conn, month_key=deleted["month_key"])
        return {"ok": True, "report": report, "markdown": format_report_markdown(report)}

    @app.post("/api/balances/{month_key}", dependencies=[Depends(require_pin)])
    def update_balances_api(
        month_key: str, body: BalanceUpdate, conn: sqlite3.Connection = Depends(get_db)
    ) -> dict[str, Any]:
        acct = set_opening_balances(
            conn,
            month_key,
            opening_bank_balance=body.opening_bank_balance,
            opening_cash_held=body.opening_cash_held,
            opening_investments=body.opening_investments,
        )
        report = generate_monthly_report_data(conn, month_key=month_key)
        return {"account": acct, "report": report, "markdown": format_report_markdown(report)}

    @app.get("/api/prepaid", dependencies=[Depends(require_pin)])
    def list_prepaid(conn: sqlite3.Connection = Depends(get_db)) -> list[dict[str, Any]]:
        rows = conn.execute("SELECT * FROM prepaid_items ORDER BY payment_date DESC, id DESC").fetchall()
        return [dict(r) for r in rows]

    @app.post("/api/prepaid", dependencies=[Depends(require_pin)])
    def create_prepaid(body: PrepaidCreate, conn: sqlite3.Connection = Depends(get_db)) -> dict[str, Any]:
        tid = add_transaction(
            conn,
            txn_date=body.payment_date,
            entry_type="prepaid",
            amount=body.amount,
            category="Prepaid / Advance",
            description=body.item,
            payment_mode=body.payment_mode,
            source="manual",
            validity_usage=body.validity_usage,
        )
        mk = month_key_from_date(body.payment_date)
        return {"txn_id": tid, "report": generate_monthly_report_data(conn, month_key=mk)}

    @app.patch("/api/prepaid/{item_id}", dependencies=[Depends(require_pin)])
    def patch_prepaid(
        item_id: int, body: PrepaidPatch, conn: sqlite3.Connection = Depends(get_db)
    ) -> dict[str, Any]:
        row = conn.execute("SELECT * FROM prepaid_items WHERE id = ?", (item_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Prepaid item not found")
        before = dict(row)
        conn.execute(
            """
            UPDATE prepaid_items
            SET status = ?, validity_usage = COALESCE(?, validity_usage), updated_at = ?
            WHERE id = ?
            """,
            (body.status, body.validity_usage, now_ist().isoformat(), item_id),
        )
        after = dict(conn.execute("SELECT * FROM prepaid_items WHERE id = ?", (item_id,)).fetchone())
        record_audit(conn, "prepaid_items", item_id, "UPDATE", before, after, "Status updated")
        return after

    @app.get("/api/categories", dependencies=[Depends(require_pin)])
    def list_categories(conn: sqlite3.Connection = Depends(get_db)) -> list[dict[str, Any]]:
        rows = conn.execute("SELECT * FROM categories ORDER BY sort_order ASC, name ASC").fetchall()
        return [dict(r) for r in rows]

    @app.post("/api/categories", dependencies=[Depends(require_pin)])
    def create_category(body: CategoryCreate, conn: sqlite3.Connection = Depends(get_db)) -> dict[str, Any]:
        name = body.name.strip()
        if not name:
            raise HTTPException(status_code=400, detail="Category name required")
        conn.execute(
            """
            INSERT INTO categories (name, exclude_from_avg, is_fixed, is_default, sort_order)
            VALUES (?, ?, ?, 0, 150)
            ON CONFLICT (name) DO NOTHING
            """,
            (name, 1 if body.exclude_from_avg else 0, 1 if body.is_fixed else 0),
        )
        row = conn.execute("SELECT * FROM categories WHERE LOWER(name) = LOWER(?)", (name,)).fetchone()
        return dict(row)

    @app.get("/api/recurring", dependencies=[Depends(require_pin)])
    def list_recurring(conn: sqlite3.Connection = Depends(get_db)) -> list[dict[str, Any]]:
        rows = conn.execute("SELECT * FROM recurring_templates WHERE active = 1 ORDER BY day_of_month ASC").fetchall()
        return [dict(r) for r in rows]

    @app.post("/api/recurring", dependencies=[Depends(require_pin)])
    def create_recurring(body: RecurringCreate, conn: sqlite3.Connection = Depends(get_db)) -> dict[str, Any]:
        rec_id = insert_returning_id(
            conn,
            """
            INSERT INTO recurring_templates (title, amount, category, entry_type, payment_mode, day_of_month)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (body.title.strip(), float(to_decimal(body.amount)), body.category, body.entry_type, body.payment_mode, body.day_of_month),
        )
        row = conn.execute("SELECT * FROM recurring_templates WHERE id = ?", (rec_id,)).fetchone()
        return dict(row)

    @app.post("/api/recurring/{rec_id}/log", dependencies=[Depends(require_pin)])
    def log_recurring(rec_id: int, conn: sqlite3.Connection = Depends(get_db)) -> dict[str, Any]:
        row = conn.execute("SELECT * FROM recurring_templates WHERE id = ?", (rec_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Template not found")
        t_date = today_ist()
        mk = month_key_from_date(t_date)
        tid = add_transaction(
            conn,
            txn_date=t_date,
            entry_type=row["entry_type"],
            amount=row["amount"],
            category=row["category"],
            description=row["title"],
            payment_mode=row["payment_mode"],
            source="recurring_confirm",
        )
        conn.execute("UPDATE recurring_templates SET last_logged_month = ? WHERE id = ?", (mk, rec_id))
        report = generate_monthly_report_data(conn, month_key=mk, highlight_txn_ids=[tid])
        return {"txn_id": tid, "report": report, "markdown": format_report_markdown(report)}

    @app.delete("/api/recurring/{rec_id}", dependencies=[Depends(require_pin)])
    def delete_recurring(rec_id: int, conn: sqlite3.Connection = Depends(get_db)) -> dict[str, Any]:
        conn.execute("UPDATE recurring_templates SET active = 0 WHERE id = ?", (rec_id,))
        return {"ok": True}

    @app.get("/api/audit", dependencies=[Depends(require_pin)])
    def list_audit(limit: int = Query(default=50, le=200), conn: sqlite3.Connection = Depends(get_db)) -> list[dict[str, Any]]:
        rows = conn.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------
    # Static PWA Hosting
    # ------------------------------------------------------------------
    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/", response_class=HTMLResponse)
    def serve_index() -> HTMLResponse:
        index_file = STATIC_DIR / "index.html"
        if not index_file.exists():
            return HTMLResponse("<h1>Expense Bot API Running</h1>")
        return HTMLResponse(index_file.read_text(encoding="utf-8"))

    @app.get("/manifest.json")
    def serve_manifest():
        return FileResponse(STATIC_DIR / "manifest.json", media_type="application/manifest+json")

    @app.get("/sw.js")
    def serve_sw():
        return FileResponse(STATIC_DIR / "sw.js", media_type="application/javascript")

    return app


app = create_app()
