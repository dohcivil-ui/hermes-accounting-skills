"""Durable Telegram button controller for Lekza transaction flow.

This module owns callback identity, action routing, and state-derived rendering.
It does not own OCR and stores no Telegram session state in memory.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
import uuid
from decimal import Decimal, InvalidOperation


CALLBACK_PREFIX = "lk"
CALLBACK_LIMIT_BYTES = 64
_PAYLOAD_RE = re.compile(
    r"^lk:([0-9a-f]{32}):([0-9a-z]+):(p|np|mp|us|in|ex|ma|la|tr|co|ot|iw|ar|mc|bk|ca|cf|rt|ms|mn|rp|fp)(?::([0-9a-f]{12}))?$"
)

ACTION_CODES = {
    "new_project": "np",
    "manual_project": "mp",
    "use_sender": "us",
    "income": "in",
    "expense": "ex",
    "materials": "ma",
    "labor": "la",
    "transport": "tr",
    "contractor": "co",
    "other": "ot",
    "installment": "iw",
    "advance_refund": "ar",
    "manual_category": "mc",
    "manual_note": "mn",
    "remember_payer": "rp",
    "forget_payer": "fp",
    "back": "bk",
    "cancel": "ca",
    "confirm": "cf",
    "retry": "rt",
    "select_manual": "ms",
}
CODE_ACTIONS = {value: key for key, value in ACTION_CODES.items()}


class CallbackPayloadError(ValueError):
    """Callback data is malformed or exceeds Telegram's contract."""


def _base36(number):
    number = int(number)
    if number < 0:
        raise ValueError("version must not be negative")
    alphabet = "0123456789abcdefghijklmnopqrstuvwxyz"
    if number == 0:
        return "0"
    result = ""
    while number:
        number, remainder = divmod(number, 36)
        result = alphabet[remainder] + result
    return result


def _project_token(project):
    return hashlib.sha256(str(project).encode("utf-8")).hexdigest()[:12]


def _pending_manual_token(pending):
    identity = "\0".join(
        str(pending[field])
        for field in ("typed_value", "input_mode", "created_at")
    )
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()[:12]


@dataclass(frozen=True)
class CallbackIdentity:
    transaction_id: str
    expected_version: int
    action: str
    value_token: str | None = None


def encode_callback(transaction_id, expected_version, action, value_token=None):
    transaction_hex = uuid.UUID(str(transaction_id)).hex
    code = "p" if action == "select_project" else ACTION_CODES.get(action)
    if code is None:
        raise CallbackPayloadError("Unknown callback action")
    parts = [CALLBACK_PREFIX, transaction_hex, _base36(expected_version), code]
    if value_token is not None:
        token = str(value_token)
        if code not in {"p", "ms"} or not re.fullmatch(r"[0-9a-f]{12}", token):
            raise CallbackPayloadError("Invalid callback value token")
        parts.append(token)
    elif code == "p":
        raise CallbackPayloadError("Project callback requires a value token")
    payload = ":".join(parts)
    if len(payload.encode("utf-8")) > CALLBACK_LIMIT_BYTES:
        raise CallbackPayloadError("Callback payload exceeds Telegram limit")
    return payload


def decode_callback(payload):
    raw = str(payload or "")
    if len(raw.encode("utf-8")) > CALLBACK_LIMIT_BYTES:
        raise CallbackPayloadError("Callback payload exceeds Telegram limit")
    match = _PAYLOAD_RE.fullmatch(raw)
    if match is None:
        raise CallbackPayloadError("Malformed callback payload")
    transaction_hex, version_text, code, token = match.groups()
    try:
        transaction_id = str(uuid.UUID(hex=transaction_hex))
        version = int(version_text, 36)
    except (ValueError, OverflowError) as exc:
        raise CallbackPayloadError("Malformed callback payload") from exc
    action = "select_project" if code == "p" else CODE_ACTIONS[code]
    if action == "select_project" and token is None:
        raise CallbackPayloadError("Malformed callback payload")
    if action not in {"select_project", "select_manual"} and token is not None:
        raise CallbackPayloadError("Malformed callback payload")
    return CallbackIdentity(transaction_id, version, action, token)


class TelegramTransactionController:
    """Routes Telegram actions exclusively through durable flow methods."""

    def __init__(
        self, flow, save_pipeline, *, projects, prompt_lease_seconds=120
    ):
        self._flow = flow
        self._save_pipeline = save_pipeline
        self._prompt_lease_seconds = float(prompt_lease_seconds)
        if self._prompt_lease_seconds <= 0:
            raise ValueError("Prompt delivery lease duration must be positive")
        self._projects = tuple(str(project) for project in projects)
        self._project_tokens = {}
        for project in self._projects:
            token = _project_token(project)
            if token in self._project_tokens:
                raise ValueError("Project callback token collision")
            self._project_tokens[token] = project

    def begin_from_ocr(self, **handoff):
        handoff["platform"] = "telegram"
        return self._flow.begin_or_recover(**handoff)

    def undelivered_prompts(self, tenant_id, **actor):
        return self._flow.undelivered_prompts(tenant_id, **actor)

    def acquire_initial_prompt_delivery(
        self, transaction_id, *, platform, chat_id, telegram_user_id
    ):
        return self._flow.acquire_initial_prompt_delivery(
            transaction_id,
            platform=platform,
            chat_id=chat_id,
            telegram_user_id=telegram_user_id,
            lease_seconds=self._prompt_lease_seconds,
        )

    def release_initial_prompt_delivery(self, claim):
        self._flow.release_initial_prompt_delivery(claim)

    def complete_initial_prompt(
        self,
        claim,
        *,
        platform,
        chat_id,
        telegram_user_id,
        message_id,
    ):
        return self._flow.complete_initial_prompt(
            claim,
            platform=platform,
            chat_id=chat_id,
            telegram_user_id=telegram_user_id,
            message_id=message_id,
        )

    def handle_callback(
        self, payload, *, platform, chat_id, telegram_user_id
    ):
        try:
            identity = decode_callback(payload)
        except CallbackPayloadError:
            return self._error("malformed_callback")
        actor = self._actor(platform, chat_id, telegram_user_id)
        try:
            record = self._flow.get_transaction(identity.transaction_id, **actor)
            if identity.action == "select_manual":
                pending = self._flow.get_pending_manual_input(**actor)
                if pending is not None:
                    pending_token = _pending_manual_token(pending)
                    if identity.value_token != pending_token:
                        return self._error("stale_callback")
                    if record["version"] != identity.expected_version:
                        self._flow.clear_pending_manual_input(
                            expected=pending, **actor
                        )
                        return self._error("stale_callback")
                    result = self.handle_manual_input(
                        identity.transaction_id,
                        identity.expected_version,
                        pending["typed_value"],
                        pending_manual_input=pending,
                        **actor,
                    )
                    if result.get("error_code") in {
                        "stale_callback", "invalid_transition"
                    }:
                        self._flow.clear_pending_manual_input(
                            expected=pending, **actor
                        )
                    return result
                if identity.value_token is not None:
                    return self._error("stale_callback")
                self._flow.select_manual_pending(
                    identity.transaction_id,
                    expected_version=identity.expected_version,
                    **actor,
                )
                return self._success(identity.transaction_id, actor)
            if identity.action == "confirm":
                return self._handle_confirm(record, identity, actor)
            if identity.action == "retry":
                updated = self._flow.retry(
                    identity.transaction_id,
                    expected_version=identity.expected_version,
                    **actor,
                )
                return self._run_save(updated["transaction_id"], actor)
            if identity.action == "back":
                self._flow.back(
                    identity.transaction_id,
                    expected_version=identity.expected_version,
                    **actor,
                )
            elif identity.action == "cancel":
                pending = self._flow.get_pending_manual_input(**actor)
                self._flow.cancel(
                    identity.transaction_id,
                    expected_version=identity.expected_version,
                    pending_manual_input=pending,
                    **actor,
                )
            else:
                action, value = self._choice(identity)
                self._flow.choose(
                    identity.transaction_id,
                    expected_version=identity.expected_version,
                    action=action,
                    value=value,
                    **actor,
                )
            return self._success(identity.transaction_id, actor)
        except Exception as exc:
            return self._flow_error(exc)

    def handle_manual_input(
        self,
        transaction_id,
        expected_version,
        text,
        *,
        platform,
        chat_id,
        telegram_user_id,
        pending_manual_input=None,
    ):
        actor = self._actor(platform, chat_id, telegram_user_id)
        diagnostic_stage = "submit_manual"
        try:
            updated = self._flow.submit_manual(
                transaction_id,
                expected_version=expected_version,
                value=text,
                pending_manual_input=pending_manual_input,
                **actor,
            )
            diagnostic_stage = "clear_manual_selection"
            self._flow.clear_manual_selection(transaction_id, **actor)
            if updated["current_state"] in {
                "confirmed_intent", "drive_pending", "drive_uploaded",
                "sheets_pending",
            }:
                diagnostic_stage = "run_save"
                return self._run_save(transaction_id, actor)
            diagnostic_stage = "render_success"
            return self._success(transaction_id, actor)
        except Exception as exc:
            result = self._flow_error(exc)
            result["diagnostic_stage"] = diagnostic_stage
            result["diagnostic_reason"] = self._manual_diagnostic_reason(exc)
            result["prompt"] = self._manual_error_prompt(result)
            return result

    def handle_manual_message(
        self, text, *, platform, chat_id, telegram_user_id
    ):
        actor = self._actor(platform, chat_id, telegram_user_id)
        try:
            record = self._flow.get_manual_pending(**actor)
        except Exception as exc:
            if exc.__class__.__name__ == "MultipleManualPendingError":
                staged = self._flow.stage_pending_manual_input(text, **actor)
                if staged:
                    pending = self._flow.get_pending_manual_input(**actor)
                    return self._manual_selection_required(
                        staged, pending=pending
                    )
                return self._manual_selection_required(exc.records)
            return self._flow_error(exc)
        if record is None:
            return None
        if record.get("entry_mode") in {"amount", "date"}:
            try:
                self._flow.validate_manual_input(
                    text, input_mode=record["entry_mode"]
                )
            except ValueError:
                return None
        return self.handle_manual_input(
            record["transaction_id"],
            record["version"],
            text,
            **actor,
        )

    def _manual_selection_required(self, records, pending=None):
        buttons = []
        for record in records:
            reference = str(record.get("reference_no") or "").strip()
            label = reference or f"รายการ {record['transaction_id'][:8]}"
            buttons.append({
                "label": label,
                "callback_data": encode_callback(
                    record["transaction_id"], record["version"], "select_manual",
                    _pending_manual_token(pending) if pending is not None else None,
                ),
            })
        return {
            "ok": False,
            "error_code": "manual_selection_required",
            "prompt": {
                "text": "มีหลายรายการที่รอข้อมูล กรุณาเลือกรายการก่อน",
                "buttons": buttons,
                "manual_input_required": False,
            },
        }

    @staticmethod
    def _manual_error_prompt(result):
        messages = {
            "validation_error": "ข้อมูลไม่ถูกต้อง กรุณากรอกใหม่",
            "stale_callback": "รายการนี้เปลี่ยนแปลงแล้ว กรุณาเลือกรายการใหม่",
            "unauthorized": "คุณไม่มีสิทธิ์แก้ไขรายการนี้",
            "invalid_transition": "รายการนี้ไม่รอรับข้อมูลแล้ว",
        }
        return {
            "text": messages.get(result.get("error_code"))
            or result.get("message")
            or "ไม่สามารถรับข้อมูลนี้ได้ กรุณาลองใหม่",
            "buttons": [],
            "manual_input_required": True,
        }

    def render(self, transaction_id, *, platform, chat_id, telegram_user_id):
        actor = self._actor(platform, chat_id, telegram_user_id)
        record = self._flow.get_transaction(transaction_id, **actor)
        state = record["current_state"]
        version = record["version"]
        buttons = []

        def button(label, action, value_token=None):
            buttons.append({
                "label": label,
                "callback_data": encode_callback(
                    transaction_id, version, action, value_token
                ),
            })

        if (
            record.get("needs_reference")
            or record.get("needs_amount")
            or record.get("entry_mode") == "date"
        ):
            button("❌ ยกเลิก", "cancel")
        elif state == "waiting_project":
            if record.get("entry_mode") in {"new_project", "manual_entry"}:
                button("⬅️ กลับ", "back")
                button("❌ ยกเลิก", "cancel")
            else:
                for project in self._projects:
                    button(project, "select_project", _project_token(project))
                button("➕ สร้างโครงการใหม่", "new_project")
                button("✏️ บันทึกเอง", "manual_project")
                button("❌ ยกเลิก", "cancel")
        elif state == "waiting_user":
            button("✅ ใช้ผู้ส่งรายการ", "use_sender")
            button("⬅️ กลับ", "back")
            button("❌ ยกเลิก", "cancel")
        elif state == "waiting_type":
            button("🟢 รายรับ", "income")
            button("🔴 รายจ่าย", "expense")
            button("⬅️ กลับ", "back")
            button("❌ ยกเลิก", "cancel")
        elif state == "waiting_category":
            if record.get("entry_mode") == "category":
                button("⬅️ กลับ", "back")
                button("❌ ยกเลิก", "cancel")
            else:
                categories = (
                    (("🧱 ค่าวัสดุ", "materials"), ("👷 ค่าแรง", "labor"),
                     ("🚚 ค่าขนส่ง", "transport"), ("🧾 ผู้รับเหมา", "contractor"),
                     ("📦 อื่นๆ", "other"))
                    if record.get("transaction_type") == "expense"
                    else (("💰 รับงวดงาน", "installment"),
                          ("💵 เงินทดรอง/คืนเงิน", "advance_refund"),
                          ("📦 อื่นๆ", "other"))
                )
                for label, action in categories:
                    button(label, action)
                button("✏️ บันทึกเอง", "manual_category")
                button("⬅️ กลับ", "back")
                button("❌ ยกเลิก", "cancel")
        elif state == "waiting_review":
            button("✅ คอนเฟิร์มบันทึก", "confirm")
            button("⬅️ กลับ", "back")
            button("❌ ยกเลิก", "cancel")
        elif state == "failed":
            button("🔄 ลองใหม่", "retry")

        return {
            "transaction_id": transaction_id,
            "current_state": state,
            "version": version,
            "text": self._prompt_text(record),
            "buttons": buttons,
            "manual_input_required": record.get("entry_mode") is not None,
            "duplicate_candidate": (
                {
                    "transaction_id": record["duplicate_candidate_transaction_id"],
                    "reasons": tuple(record["duplicate_candidate_reasons"]),
                }
                if record.get("duplicate_candidate_transaction_id") else None
            ),
        }

    def _choice(self, identity):
        if identity.action == "select_project":
            project = self._project_tokens.get(identity.value_token)
            if project is None:
                raise ValueError("Project callback is no longer available")
            return "select_project", project
        mapping = {
            "new_project": "new_project",
            "manual_project": "manual_entry",
            "use_sender": "use_sender",
            "income": "income",
            "expense": "expense",
            "materials": "materials",
            "labor": "labor",
            "transport": "transport",
            "contractor": "contractor",
            "other": "other",
            "installment": "installment",
            "advance_refund": "advance_refund",
            "manual_category": "manual_entry",
        }
        if identity.action not in mapping:
            raise ValueError("Callback action is not a durable transition")
        return mapping[identity.action], None

    def _handle_confirm(self, record, identity, actor):
        if record["current_state"] == "confirmed":
            return self._success(identity.transaction_id, actor)
        self._flow.confirm(
            identity.transaction_id,
            expected_version=identity.expected_version,
            **actor,
        )
        return self._run_save(identity.transaction_id, actor)

    def _run_save(self, transaction_id, actor):
        try:
            self._save_pipeline.save(transaction_id, **actor)
            return self._success(transaction_id, actor)
        except (ValueError,) as exc:
            result = self._flow_error(exc)
            result["error_code"] = "validation_error"
            result["message"] = str(exc)
            result["prompt"] = self.render(transaction_id, **actor)
            return result
        except Exception:
            record = self._flow.get_transaction(transaction_id, **actor)
            if record["current_state"] in {
                "confirmed_intent", "drive_pending", "drive_uploaded", "sheets_pending"
            }:
                error_code = (
                    "SHEETS_TRANSIENT"
                    if record["current_state"] in {"drive_uploaded", "sheets_pending"}
                    else "DRIVE_TRANSIENT"
                )
                try:
                    self._flow.mark_failed(
                        transaction_id,
                        expected_version=record["version"],
                        error_code=error_code,
                        **actor,
                    )
                except Exception:
                    pass
            result = self._error("external_save_failed")
            try:
                result["prompt"] = self.render(transaction_id, **actor)
            except Exception:
                pass
            return result

    def _success(self, transaction_id, actor):
        return {"ok": True, "prompt": self.render(transaction_id, **actor)}

    @staticmethod
    def _error(code):
        return {"ok": False, "error_code": code}

    def _flow_error(self, exc):
        name = exc.__class__.__name__
        if name == "ValueError":
            return {
                "ok": False,
                "error_code": "validation_error",
                "message": str(exc),
            }
        codes = {
            "AuthorizationError": "unauthorized",
            "StaleStateError": "stale_callback",
            "InvalidTransitionError": "invalid_transition",
            "KeyError": "not_found",
        }
        return self._error(codes.get(name, "invalid_callback"))

    @staticmethod
    def _manual_diagnostic_reason(exc):
        if exc.__class__.__name__ != "InvalidTransitionError":
            reasons = {
                "AuthorizationError": "unauthorized",
                "StaleStateError": "stale_state",
                "ValueError": "validation_error",
                "KeyError": "not_found",
            }
            return reasons.get(exc.__class__.__name__, "unclassified_error")
        message = str(exc)
        reasons = {
            "Selected transaction does not match manual input mode":
                "manual_mode_mismatch",
            "Transition contains immutable fields": "immutable_transition",
            "Unknown transaction state": "unknown_state",
            "Manual input is not expected": "manual_input_not_expected",
        }
        if message.startswith("Transition is invalid from "):
            return "transition_state_mismatch"
        return reasons.get(message, "invalid_transition_unclassified")

    @staticmethod
    def _actor(platform, chat_id, telegram_user_id):
        return {
            "platform": str(platform),
            "chat_id": str(chat_id),
            "telegram_user_id": str(telegram_user_id),
        }

    @staticmethod
    def _prompt_text(record):
        state = record["current_state"]
        candidate_warning = ""
        if record.get("duplicate_candidate_transaction_id"):
            candidate_warning = (
                "⚠️ พบรายการเดิมที่คล้ายกัน กรุณาตรวจหมายเลขอ้างอิง "
                "ยอด วันที่ และคู่โอนก่อนยืนยัน\n"
            )
        if record.get("needs_reference"):
            return candidate_warning + "พิมพ์หมายเลขอ้างอิงจากสลิปก่อนดำเนินการต่อ"
        if record.get("needs_amount"):
            return candidate_warning + "กรุณาพิมพ์ยอดเงินที่มากกว่า 0 (รองรับทศนิยม)"
        if record.get("entry_mode") == "date":
            return candidate_warning + "กรุณาพิมพ์วันที่รายการในรูปแบบ YYYY-MM-DD"
        if state == "waiting_project" and record.get("entry_mode") == "new_project":
            return candidate_warning + "พิมพ์ชื่อโครงการใหม่"
        if state == "waiting_project" and record.get("entry_mode") == "manual_entry":
            return candidate_warning + "พิมพ์ชื่อโครงการสำหรับรายการนี้"
        if state == "waiting_category" and record.get("entry_mode") == "category":
            return candidate_warning + "พิมพ์หมวดรายการ"
        if state in ("waiting_review", "confirmed"):
            fields = record.get("ocr_fields") or {}

            def display(value):
                text = " ".join(str(value).split()) if value is not None else ""
                return text or "ไม่ระบุ"

            category_labels = {
                "materials": "ค่าวัสดุ", "labor": "ค่าแรง",
                "transport": "ค่าขนส่ง", "contractor": "ผู้รับเหมา",
                "other": "อื่นๆ", "installment": "รับงวดงาน",
                "advance_refund": "เงินทดรอง/คืนเงิน",
            }
            transaction_type = record.get("transaction_type")
            category = record.get("category")
            direction = display({"income": "รายรับ", "expense": "รายจ่าย"}.get(
                transaction_type, transaction_type))
            label = display(category_labels.get(category, category))
            if state == "confirmed":
                try:
                    value = Decimal(str(fields.get("amount")))
                    amount = f"{value:,.2f} บาท" if value.is_finite() and value > 0 else "ตรวจยอดในสมุด"
                except InvalidOperation:
                    amount = "ตรวจยอดในสมุด"
                return "\n".join([
                    "บันทึกรายการสำเร็จ",
                    f"{direction} {amount}",
                    f"วันที่รายการ · {display(fields.get('date'))}",
                    f"โครงการ · {display(record.get('project'))}",
                    f"หมวด · {label}",
                ])
            return candidate_warning + "\n".join([
                "ตรวจสอบข้อมูลก่อนยืนยันการบันทึก",
                f"อ้างอิง: {display(record.get('reference_no'))}",
                f"ยอดเงิน: {display(fields.get('amount'))} บาท",
                f"วันที่: {display(fields.get('date'))}",
                f"โครงการ: {display(record.get('project'))}",
                "ประเภท: " + direction,
                f"หมวด: {label}",
                f"ผู้โอน: {display(fields.get('payer'))}",
                f"ผู้รับเงิน: {display(fields.get('payee'))}",
                f"หมายเหตุ: {display(fields.get('note'))}",
                "ยังไม่ได้บันทึก กรุณาตรวจสอบก่อนกดคอนเฟิร์ม",
            ])
        labels = {
            "waiting_project": "เลือกโครงการสำหรับรายการนี้",
            "waiting_user": "เลือกผู้ส่งรายการ",
            "waiting_type": "เลือกประเภทรายการ",
            "waiting_category": "เลือกหมวดรายการ",
            "waiting_review": "ตรวจสอบข้อมูลและยืนยันการบันทึก",
            "confirmed_intent": "กำลังเตรียมบันทึก",
            "drive_pending": "กำลังอัปโหลดสลิป",
            "drive_uploaded": "อัปโหลดสลิปแล้ว",
            "sheets_pending": "กำลังบันทึกรายการ",
            "cancelled": "ยกเลิกรายการแล้ว",
            "failed": (
                "ยังยืนยันผลการบันทึกไม่ได้ กรุณาตรวจ “รายการล่าสุด” และสมุดบัญชีก่อน\n"
                "ถ้ายังไม่พบรายการ ให้กด “ลองใหม่” จากข้อความนี้ อย่าส่งสลิปซ้ำ"
            ),
        }
        return candidate_warning + labels.get(state, state)
