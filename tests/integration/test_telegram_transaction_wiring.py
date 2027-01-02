import asyncio
from concurrent.futures import ThreadPoolExecutor
import importlib.util
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import AsyncMock, mock_open, patch


ROOT = Path(__file__).resolve().parents[2]
FLOW_PATH = ROOT / "plugins/accounting-slip-bridge/transaction_flow.py"
WIRING_PATH = ROOT / "plugins/accounting-slip-bridge/telegram_wiring.py"
PLUGIN_PATH = ROOT / "plugins/accounting-transaction-buttons/__init__.py"
BRIDGE_PATH = ROOT / "plugins/accounting-slip-bridge/__init__.py"


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class FakeSavePipeline:
    """Exercises the real durable save states without external APIs."""

    def __init__(self, flow, fail_once=False):
        self.flow = flow
        self.fail_once = fail_once
        self.calls = 0

    def save(self, transaction_id, **actor):
        self.calls += 1
        record = self.flow.get_transaction(transaction_id, **actor)
        if record["current_state"] == "confirmed_intent":
            record = self.flow.mark_drive_pending(
                transaction_id, expected_version=record["version"], **actor
            )
        if self.fail_once:
            self.fail_once = False
            raise RuntimeError("synthetic external failure")
        if record["current_state"] == "drive_pending":
            record = self.flow.reserve_drive_upload(
                transaction_id,
                expected_version=record["version"],
                file_id=f"drive-{transaction_id}",
                **actor,
            )
            record = self.flow.mark_drive_uploaded(
                transaction_id,
                expected_version=record["version"],
                file_id=f"drive-{transaction_id}",
                web_view_link=f"https://drive.test/{transaction_id}",
                **actor,
            )
        if record["current_state"] == "drive_uploaded":
            record = self.flow.mark_sheets_pending(
                transaction_id, expected_version=record["version"], **actor
            )
        if record["current_state"] == "sheets_pending":
            record = self.flow.mark_confirmed(
                transaction_id,
                expected_version=record["version"],
                sheets_row_identity=f"Transactions!A:{transaction_id}",
                **actor,
            )
        return record


class TelegramTransactionWiringTests(unittest.TestCase):
    def test_new_job_requests_keyboard_and_keeps_inline_fallback(self):
        plugin = load_module("lekza_project_reply_plugin", PLUGIN_PATH)
        mod = types.SimpleNamespace(InlineKeyboardButton=lambda label, **kw: label,
                                    InlineKeyboardMarkup=lambda rows: rows)
        query = types.SimpleNamespace(edit_message_text=AsyncMock(),
                                     message=types.SimpleNamespace(reply_text=AsyncMock()))
        prompt = dict(text='พิมพ์ชื่อ', ask_project_name=True, reply_key='0123456789ab',
                      buttons=[dict(label='กลับ', callback_data='back')])
        telegram = types.SimpleNamespace(ForceReply=lambda **kwargs: kwargs)
        with patch.dict(sys.modules, {'telegram': telegram}):
            asyncio.run(plugin._show_prompt(mod, query, prompt))
            query.message.reply_text.assert_awaited_once()
            self.assertIn('ร่าง 0123456789ab', query.message.reply_text.await_args.args[0])
            markup = query.message.reply_text.await_args.kwargs['reply_markup']
            self.assertEqual('ชื่อโครงการใหม่', markup['input_field_placeholder'])
            query.message.reply_text.side_effect = RuntimeError('unavailable')
            asyncio.run(plugin._show_prompt(mod, query, prompt))
            self.assertEqual([['กลับ']], query.edit_message_text.await_args.kwargs['reply_markup'])
            asyncio.run(plugin._show_prompt(mod, query, dict(prompt, ask_project_name=False)))
            self.assertEqual(2, query.message.reply_text.await_count)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.uploads = self.root / "uploads"
        self.uploads.mkdir()
        self.slip = self.uploads / "synthetic-slip.jpg"
        self.slip.write_bytes(b"\xff\xd8\xff\xe0synthetic-jpeg")
        self.flow_module = load_module("lekza_phase_c_flow", FLOW_PATH)
        self.wiring = load_module("lekza_phase_c_wiring", WIRING_PATH)
        self.db_path = self.root / "state" / "transactions.sqlite3"
        self.store = self.flow_module.SQLiteStateStore(self.db_path)
        self.flow = self.flow_module.TransactionFlow(
            self.store,
            allowed_source_roots=[self.uploads],
            projects=["Project A", "Project B"],
        )
        self.actor = {
            "platform": "telegram",
            "chat_id": "1001",
            "telegram_user_id": "2002",
        }
        self.pipeline = FakeSavePipeline(self.flow)
        self.controller = self.wiring.TelegramTransactionController(
            self.flow, self.pipeline, projects=["Project A", "Project B"]
        )
        self.record = self.flow.begin(
            tenant_id="tenant-test",
            platform="telegram",
            chat_id="1001",
            thread_id=None,
            session_id="session-test",
            telegram_user_id="2002",
            source_image_path=self.slip,
            ocr_result={
                "confidence": 0.99,
                "parsed": {
                    "reference_no": "PHASE-C-001",
                    "amount": "1250.50",
                    "date": "2026-08-30",
                },
            },
        )

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def callback(self, prompt, action, label=None):
        for button in prompt["buttons"]:
            identity = self.wiring.decode_callback(button["callback_data"])
            if identity.action == action and (label is None or button["label"] == label):
                return button["callback_data"]
        self.fail(f"callback action {action!r} not rendered")

    def click(self, prompt, action, label=None, actor=None):
        return self.controller.handle_callback(
            self.callback(prompt, action, label), **(actor or self.actor)
        )

    def advance_to_review(self):
        prompt = self.controller.render(self.record["transaction_id"], **self.actor)
        prompt = self.click(prompt, "select_project", "Project A")["prompt"]
        prompt = self.click(prompt, "use_sender")["prompt"]
        prompt = self.click(prompt, "expense")["prompt"]
        return self.click(prompt, "materials")["prompt"]

    def test_review_shows_durable_values_without_saving(self):
        prompt = self.advance_to_review()
        before = self.flow.get_transaction(self.record["transaction_id"], **self.actor)
        for expected in ("PHASE-C-001", "1250.5 บาท", "2026-08-30", "Project A",
                         "ประเภท: รายจ่าย", "หมวด: ค่าวัสดุ",
                         "ผู้โอน: ไม่ระบุ", "ผู้รับเงิน: ไม่ระบุ", "หมายเหตุ: ไม่ระบุ"):
            self.assertIn(expected, prompt["text"])
        self.assertEqual(self.pipeline.calls, 0)
        self.assertEqual(before["current_state"], "waiting_review")
        self.controller.render(self.record["transaction_id"], **self.actor)
        self.assertEqual(before, self.flow.get_transaction(
            self.record["transaction_id"], **self.actor))
        self.assertEqual([self.wiring.decode_callback(b["callback_data"]).action
                          for b in prompt["buttons"]], ["confirm", "back", "cancel"])

    def test_review_preserves_parties_custom_category_and_duplicate_warning(self):
        self.advance_to_review()
        record = self.flow.get_transaction(self.record["transaction_id"], **self.actor)
        record["ocr_fields"].update(payer="Test Sender", payee="Test Receiver",
                                    note="Demo\n  note")
        record["category"] = "Custom category"
        record["duplicate_candidate_transaction_id"] = "synthetic-candidate"
        text = self.controller._prompt_text(record)
        for expected in ("ผู้โอน: Test Sender", "ผู้รับเงิน: Test Receiver",
                         "หมายเหตุ: Demo note", "หมวด: Custom category", "พบรายการเดิมที่คล้ายกัน"):
            self.assertIn(expected, text)

    def make_failed_missing_amount(self):
        review = self.advance_to_review()
        intent = self.flow.confirm(
            self.record["transaction_id"],
            expected_version=review["version"],
            **self.actor,
        )
        drive_pending = self.flow.mark_drive_pending(
            intent["transaction_id"],
            expected_version=intent["version"],
            **self.actor,
        )
        failed = self.flow.mark_failed(
            drive_pending["transaction_id"],
            expected_version=drive_pending["version"],
            error_code="DRIVE_TRANSIENT",
            **self.actor,
        )
        failed = self.flow.get_transaction(failed["transaction_id"], **self.actor)
        fields = dict(failed["ocr_fields"])
        fields.pop("amount")
        return self.store.transition(
            failed["transaction_id"],
            expected_version=failed["version"],
            allowed_from={"failed"},
            changes={
                "ocr_fields_json": json.dumps(fields),
                "needs_amount": 1,
                "entry_mode": "amount",
            },
            **self.actor,
        )

    def begin_manual_pending(self, prefix, index, input_mode):
        parsed = {"reference_no": f"{prefix}-{index}"}
        if input_mode == "date":
            parsed["amount"] = 10000
        elif input_mode == "amount":
            parsed.update({"amount": None, "date": "2026-08-29"})
        else:
            raise ValueError("Unsupported synthetic manual input mode")
        return self.flow.begin(
            tenant_id="tenant-test", platform="telegram", chat_id="1001",
            thread_id=None, session_id=f"{prefix.lower()}-{index}",
            telegram_user_id="2002", source_image_path=self.slip,
            ocr_result={"parsed": parsed},
        )

    def begin_manual_pending_pair(self, prefix, input_mode):
        return [
            self.begin_manual_pending(prefix, index, input_mode)
            for index in range(2)
        ]

    def expire_prompt_lease(self, transaction_id):
        with self.store._connection:
            self.store._connection.execute(
                """
                UPDATE transaction_state
                SET initial_prompt_lease_expires_at = '2000-01-01T00:00:00+00:00'
                WHERE transaction_id = ?
                """,
                (transaction_id,),
            )

    def test_project_selection_callback_uses_transaction_identity(self):
        prompt = self.controller.render(self.record["transaction_id"], **self.actor)
        payload = self.callback(prompt, "select_project", "Project A")
        identity = self.wiring.decode_callback(payload)
        result = self.controller.handle_callback(payload, **self.actor)

        self.assertEqual(identity.transaction_id, self.record["transaction_id"])
        self.assertEqual(identity.expected_version, self.record["version"])
        self.assertLessEqual(len(payload.encode("utf-8")), 64)
        self.assertTrue(result["ok"])
        self.assertEqual(result["prompt"]["current_state"], "waiting_user")

    def test_user_type_and_category_callbacks_follow_durable_transitions(self):
        prompt = self.controller.render(self.record["transaction_id"], **self.actor)
        prompt = self.click(prompt, "select_project", "Project A")["prompt"]
        prompt = self.click(prompt, "use_sender")["prompt"]
        prompt = self.click(prompt, "expense")["prompt"]
        result = self.click(prompt, "materials")

        durable = self.flow.get_transaction(self.record["transaction_id"], **self.actor)
        self.assertEqual(result["prompt"]["current_state"], "waiting_review")
        self.assertEqual(durable["selected_user_id"], "2002")
        self.assertEqual(durable["transaction_type"], "expense")
        self.assertEqual(durable["category"], "materials")

    def test_missing_amount_prompts_for_manual_value_before_any_save(self):
        record = self.flow.begin(
            tenant_id="tenant-test", platform="telegram", chat_id="1001",
            thread_id=None, session_id="missing-amount", telegram_user_id="2002",
            source_image_path=self.slip,
            ocr_result={"parsed": {
                "reference_no": "PHASE-C-NO-AMOUNT",
                "amount": None,
                "date": "2026-08-30",
            }},
        )
        prompt = self.controller.render(record["transaction_id"], **self.actor)
        self.assertTrue(prompt["manual_input_required"])
        self.assertIn("ยอดเงิน", prompt["text"])
        self.assertEqual(self.pipeline.calls, 0)

        invalid = self.controller.handle_manual_message("not-a-number", **self.actor)
        self.assertIsNone(invalid)
        self.assertEqual(self.pipeline.calls, 0)

        valid = self.controller.handle_manual_message("250.75", **self.actor)
        self.assertTrue(valid["ok"])
        self.assertEqual(valid["prompt"]["current_state"], "waiting_project")
        self.assertEqual(self.pipeline.calls, 0)

    def test_missing_date_prompts_for_manual_iso_date_before_progress(self):
        record = self.flow.begin(
            tenant_id="tenant-test", platform="telegram", chat_id="1001",
            thread_id=None, session_id="missing-date", telegram_user_id="2002",
            source_image_path=self.slip,
            ocr_result={"parsed": {
                "reference_no": "PHASE-C-NO-DATE", "amount": 363,
            }},
        )

        prompt = self.controller.render(record["transaction_id"], **self.actor)
        self.assertTrue(prompt["manual_input_required"])
        self.assertIn("วันที่", prompt["text"])
        self.assertEqual(
            [
                self.wiring.decode_callback(button["callback_data"]).action
                for button in prompt["buttons"]
            ],
            ["cancel"],
        )
        self.assertEqual(self.pipeline.calls, 0)

        invalid = self.controller.handle_manual_message("01/09/2026", **self.actor)
        self.assertIsNone(invalid)
        self.assertEqual(self.pipeline.calls, 0)

        valid = self.controller.handle_manual_message("2026-09-01", **self.actor)
        self.assertTrue(valid["ok"])
        self.assertEqual(valid["prompt"]["current_state"], "waiting_project")
        self.assertFalse(valid["prompt"]["manual_input_required"])
        self.assertEqual(self.pipeline.calls, 0)

    def test_multiple_manual_pending_requires_identity_selection_without_mutation(self):
        records = []
        for index in range(2):
            records.append(self.flow.begin(
                tenant_id="tenant-test", platform="telegram", chat_id="1001",
                thread_id=None, session_id=f"multiple-{index}", telegram_user_id="2002",
                source_image_path=self.slip,
                ocr_result={"parsed": {
                    "reference_no": f"MULTIPLE-{index}", "amount": None,
                }},
            ))
        before = [
            self.flow.get_transaction(item["transaction_id"], **self.actor)
            for item in records
        ]

        result = self.controller.handle_manual_message("100.25", **self.actor)

        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "manual_selection_required")
        identities = [
            self.wiring.decode_callback(button["callback_data"])
            for button in result["prompt"]["buttons"]
        ]
        self.assertEqual({item.action for item in identities}, {"select_manual"})
        self.assertEqual(
            {item.transaction_id for item in identities},
            {item["transaction_id"] for item in records},
        )
        after = [
            self.flow.get_transaction(item["transaction_id"], **self.actor)
            for item in records
        ]
        pending = self.flow.get_pending_manual_input(**self.actor)
        self.assertEqual(before, after)
        self.assertEqual(pending["typed_value"], "100.25")
        self.assertEqual(pending["input_mode"], "amount")
        self.assertTrue(pending["created_at"])

    def test_selecting_date_pending_applies_the_typed_value_once(self):
        records = self.begin_manual_pending_pair("DATE-SELECT", "date")
        selection = self.controller.handle_manual_message(
            "2026-08-29", **self.actor
        )["prompt"]
        target = records[1]

        selected = self.click(selection, "select_manual", "DATE-SELECT-1")
        durable = self.flow.get_transaction(target["transaction_id"], **self.actor)

        self.assertTrue(selected["ok"])
        self.assertEqual(durable["ocr_fields"]["date"], "2026-08-29")
        self.assertIsNone(durable["entry_mode"])
        self.assertEqual(selected["prompt"]["current_state"], "waiting_project")
        self.assertIsNotNone(
            self.callback(selected["prompt"], "select_project", "Project A")
        )

    def test_selecting_amount_pending_applies_the_typed_value_once(self):
        records = self.begin_manual_pending_pair("AMOUNT-SELECT", "amount")
        selection = self.controller.handle_manual_message("10000", **self.actor)[
            "prompt"
        ]
        target = records[1]

        selected = self.click(selection, "select_manual", "AMOUNT-SELECT-1")
        durable = self.flow.get_transaction(target["transaction_id"], **self.actor)

        self.assertTrue(selected["ok"])
        self.assertEqual(durable["ocr_fields"]["amount"], 10000)
        self.assertFalse(durable["needs_amount"])
        self.assertIsNone(durable["entry_mode"])

    def test_pending_manual_input_survives_restart_before_selection(self):
        records = self.begin_manual_pending_pair("PENDING-RESTART", "amount")
        selection = self.controller.handle_manual_message("88.25", **self.actor)[
            "prompt"
        ]
        payload = self.callback(
            selection, "select_manual", "PENDING-RESTART-1"
        )

        restarted_store = self.flow_module.SQLiteStateStore(self.db_path)
        try:
            restarted_flow = self.flow_module.TransactionFlow(
                restarted_store, allowed_source_roots=[self.uploads],
                projects=["Project A", "Project B"],
            )
            restarted = self.wiring.TelegramTransactionController(
                restarted_flow, FakeSavePipeline(restarted_flow),
                projects=["Project A", "Project B"],
            )
            selected = restarted.handle_callback(payload, **self.actor)
            durable = restarted_flow.get_transaction(
                records[1]["transaction_id"], **self.actor
            )

            self.assertTrue(selected["ok"])
            self.assertEqual(durable["ocr_fields"]["amount"], 88.25)
            self.assertFalse(durable["needs_amount"])
            self.assertIsNone(restarted_flow.get_pending_manual_input(**self.actor))
        finally:
            restarted_store.close()

    def test_stale_manual_selection_clears_pending_typed_value(self):
        records = self.begin_manual_pending_pair("PENDING-STALE", "amount")
        selection = self.controller.handle_manual_message("77.50", **self.actor)[
            "prompt"
        ]
        target = records[1]
        payload = self.callback(selection, "select_manual", "PENDING-STALE-1")
        self.flow.cancel(
            target["transaction_id"], expected_version=target["version"],
            **self.actor,
        )

        stale = self.controller.handle_callback(payload, **self.actor)

        self.assertEqual(stale["error_code"], "stale_callback")
        self.assertIsNone(self.flow.get_pending_manual_input(**self.actor))

    def test_replayed_manual_selection_does_not_apply_typed_value_twice(self):
        records = self.begin_manual_pending_pair("PENDING-REPLAY", "amount")
        selection = self.controller.handle_manual_message("66.25", **self.actor)[
            "prompt"
        ]
        target = records[1]
        payload = self.callback(selection, "select_manual", "PENDING-REPLAY-1")

        first = self.controller.handle_callback(payload, **self.actor)
        replay = self.controller.handle_callback(payload, **self.actor)
        durable = self.flow.get_transaction(target["transaction_id"], **self.actor)

        self.assertTrue(first["ok"])
        self.assertEqual(replay["error_code"], "stale_callback")
        self.assertEqual(durable["ocr_fields"]["amount"], 66.25)
        self.assertEqual(durable["version"], target["version"] + 1)
        self.assertIsNone(self.flow.get_pending_manual_input(**self.actor))

    def test_pending_value_is_consumed_even_if_prompt_rendering_fails(self):
        records = self.begin_manual_pending_pair("PENDING-RENDER", "amount")
        selection = self.controller.handle_manual_message("44.50", **self.actor)[
            "prompt"
        ]
        target = records[1]
        payload = self.callback(selection, "select_manual", "PENDING-RENDER-1")

        with patch.object(
            self.controller, "_success", side_effect=RuntimeError("render failed")
        ):
            failed = self.controller.handle_callback(payload, **self.actor)
        durable = self.flow.get_transaction(target["transaction_id"], **self.actor)

        self.assertFalse(failed["ok"])
        self.assertEqual(durable["ocr_fields"]["amount"], 44.5)
        self.assertIsNone(self.flow.get_pending_manual_input(**self.actor))

    def test_concurrent_manual_selections_consume_pending_value_once(self):
        records = self.begin_manual_pending_pair("PENDING-RACE", "amount")
        selection = self.controller.handle_manual_message("45.75", **self.actor)[
            "prompt"
        ]
        payloads = [
            self.callback(selection, "select_manual", f"PENDING-RACE-{index}")
            for index in range(2)
        ]
        barrier = threading.Barrier(2)

        def select(payload):
            store = self.flow_module.SQLiteStateStore(self.db_path)
            try:
                flow = self.flow_module.TransactionFlow(
                    store, allowed_source_roots=[self.uploads],
                    projects=["Project A", "Project B"],
                )
                original_get = flow.get_pending_manual_input

                def synchronized_get(**actor):
                    pending = original_get(**actor)
                    barrier.wait(timeout=2)
                    return pending

                flow.get_pending_manual_input = synchronized_get
                controller = self.wiring.TelegramTransactionController(
                    flow, FakeSavePipeline(flow),
                    projects=["Project A", "Project B"],
                )
                return controller.handle_callback(payload, **self.actor)
            finally:
                store.close()

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(select, payloads))
        durable = [
            self.flow.get_transaction(record["transaction_id"], **self.actor)
            for record in records
        ]

        self.assertEqual(sum(result["ok"] for result in results), 1)
        self.assertEqual(
            sum(item["ocr_fields"].get("amount") == 45.75 for item in durable),
            1,
        )
        self.assertIsNone(self.flow.get_pending_manual_input(**self.actor))

    def test_stale_selection_does_not_clear_a_newer_pending_value(self):
        records = [
            self.begin_manual_pending("PENDING-NEWER", index, "amount")
            for index in range(3)
        ]
        first_selection = self.controller.handle_manual_message(
            "11.25", **self.actor
        )["prompt"]
        old_target = records[2]
        stale_payload = self.callback(
            first_selection, "select_manual", "PENDING-NEWER-2"
        )
        self.flow.submit_manual(
            old_target["transaction_id"],
            expected_version=old_target["version"],
            value="22.50",
            **self.actor,
        )
        newer_selection = self.controller.handle_manual_message(
            "33.75", **self.actor
        )["prompt"]

        stale = self.controller.handle_callback(stale_payload, **self.actor)
        pending = self.flow.get_pending_manual_input(**self.actor)

        self.assertEqual(stale["error_code"], "stale_callback")
        self.assertEqual(pending["typed_value"], "33.75")
        selected = self.click(
            newer_selection, "select_manual", "PENDING-NEWER-1"
        )
        self.assertTrue(selected["ok"])

    def test_wrong_actor_cannot_consume_pending_typed_value(self):
        records = self.begin_manual_pending_pair("PENDING-ACTOR", "amount")
        selection = self.controller.handle_manual_message("55.75", **self.actor)[
            "prompt"
        ]
        target = records[1]
        payload = self.callback(selection, "select_manual", "PENDING-ACTOR-1")

        wrong = self.controller.handle_callback(
            payload, platform="telegram", chat_id="1001",
            telegram_user_id="other-user",
        )
        owner_pending = self.flow.get_pending_manual_input(**self.actor)
        selected = self.controller.handle_callback(payload, **self.actor)
        durable = self.flow.get_transaction(target["transaction_id"], **self.actor)

        self.assertEqual(wrong["error_code"], "unauthorized")
        self.assertEqual(owner_pending["typed_value"], "55.75")
        self.assertEqual(owner_pending["input_mode"], "amount")
        self.assertTrue(selected["ok"])
        self.assertEqual(durable["ocr_fields"]["amount"], 55.75)

    def test_manual_selection_rejects_pending_input_mode_mismatch(self):
        self.begin_manual_pending_pair("PENDING-MODE-DATE", "date")
        amount = self.begin_manual_pending(
            "PENDING-MODE-AMOUNT", 0, "amount"
        )
        selection = self.controller.handle_manual_message(
            "2026-08-29", **self.actor
        )["prompt"]
        pending_token = self.wiring.decode_callback(
            selection["buttons"][0]["callback_data"]
        ).value_token
        mismatched_payload = self.wiring.encode_callback(
            amount["transaction_id"], amount["version"], "select_manual",
            pending_token,
        )

        mismatched = self.controller.handle_callback(
            mismatched_payload, **self.actor
        )
        durable = self.flow.get_transaction(amount["transaction_id"], **self.actor)

        self.assertEqual(mismatched["error_code"], "invalid_transition")
        self.assertTrue(durable["needs_amount"])
        self.assertNotIn("amount", durable["ocr_fields"])
        self.assertIsNone(self.flow.get_pending_manual_input(**self.actor))

    def test_manual_failure_reports_sanitized_diagnostic_stage_and_reason(self):
        pending = self.begin_manual_pending(
            "DIAGNOSTIC-DATE", 0, "date"
        )
        with patch.object(
            self.flow,
            "submit_manual",
            side_effect=self.flow_module.InvalidTransitionError(
                "Manual input is not expected"
            ),
        ):
            result = self.controller.handle_manual_message(
                "2026-09-06", **self.actor
            )

        self.assertEqual(result["error_code"], "invalid_transition")
        self.assertEqual(result["diagnostic_stage"], "submit_manual")
        self.assertEqual(
            result["diagnostic_reason"], "manual_input_not_expected"
        )
        self.assertEqual(result["prompt"]["text"], "รายการนี้ไม่รอรับข้อมูลแล้ว")
        durable = self.flow.get_transaction(
            pending["transaction_id"], **self.actor
        )
        self.assertEqual(durable["entry_mode"], "date")

    def test_cancel_clears_pending_typed_value(self):
        records = self.begin_manual_pending_pair("PENDING-CANCEL", "date")
        target = records[1]
        cancel_payload = self.callback(
            self.controller.render(target["transaction_id"], **self.actor),
            "cancel",
        )
        self.controller.handle_manual_message("2026-08-29", **self.actor)
        self.assertIsNotNone(self.flow.get_pending_manual_input(**self.actor))

        cancelled = self.controller.handle_callback(cancel_payload, **self.actor)

        self.assertTrue(cancelled["ok"])
        self.assertEqual(cancelled["prompt"]["current_state"], "cancelled")
        self.assertIsNone(self.flow.get_pending_manual_input(**self.actor))

    def test_selected_manual_transaction_survives_restart_and_receives_amount_only(self):
        records = [self.flow.begin(
            tenant_id="tenant-test", platform="telegram", chat_id="1001",
            thread_id=None, session_id=f"selected-{index}", telegram_user_id="2002",
            source_image_path=self.slip,
            ocr_result={"parsed": {"reference_no": f"SELECTED-{index}", "amount": None}},
        ) for index in range(2)]
        selection = self.controller.handle_manual_message("ignored", **self.actor)["prompt"]
        target = records[1]
        button = next(
            item for item in selection["buttons"]
            if self.wiring.decode_callback(item["callback_data"]).transaction_id
            == target["transaction_id"]
        )
        chosen = self.controller.handle_callback(button["callback_data"], **self.actor)
        self.assertTrue(chosen["ok"])

        restarted_store = self.flow_module.SQLiteStateStore(self.db_path)
        try:
            restarted_flow = self.flow_module.TransactionFlow(
                restarted_store, allowed_source_roots=[self.uploads],
                projects=["Project A", "Project B"],
            )
            restarted = self.wiring.TelegramTransactionController(
                restarted_flow, FakeSavePipeline(restarted_flow),
                projects=["Project A", "Project B"],
            )
            submitted = restarted.handle_manual_message("345.67", **self.actor)
            self.assertTrue(submitted["ok"])
            selected = restarted_flow.get_transaction(target["transaction_id"], **self.actor)
            other = restarted_flow.get_transaction(records[0]["transaction_id"], **self.actor)
            self.assertEqual(selected["ocr_fields"]["amount"], 345.67)
            self.assertFalse(selected["needs_amount"])
            self.assertTrue(other["needs_amount"])
        finally:
            restarted_store.close()

    def test_manual_selection_rejects_stale_version_and_wrong_actor(self):
        records = [self.flow.begin(
            tenant_id="tenant-test", platform="telegram", chat_id="1001",
            thread_id=None, session_id=f"guard-{index}", telegram_user_id="2002",
            source_image_path=self.slip,
            ocr_result={"parsed": {"reference_no": f"GUARD-{index}", "amount": None}},
        ) for index in range(2)]
        prompt = self.controller.handle_manual_message("ignored", **self.actor)["prompt"]
        payload = next(
            item["callback_data"] for item in prompt["buttons"]
            if self.wiring.decode_callback(item["callback_data"]).transaction_id
            == records[0]["transaction_id"]
        )
        wrong = self.controller.handle_callback(
            payload, platform="telegram", chat_id="1001", telegram_user_id="wrong"
        )
        self.assertEqual(wrong["error_code"], "unauthorized")
        selected = self.controller.handle_callback(payload, **self.actor)
        self.assertTrue(selected["ok"])
        self.flow.cancel(
            records[0]["transaction_id"], expected_version=records[0]["version"], **self.actor
        )
        stale_text = self.controller.handle_manual_message("100", **self.actor)
        self.assertEqual(stale_text["error_code"], "stale_callback")
        stale = self.controller.handle_callback(payload, **self.actor)
        self.assertEqual(stale["error_code"], "stale_callback")
        untouched = self.flow.get_transaction(records[1]["transaction_id"], **self.actor)
        self.assertTrue(untouched["needs_amount"])

    def test_save_validation_error_is_not_classified_as_external_transient(self):
        class ValidationPipeline:
            def save(self, transaction_id, **actor):
                raise ValueError("Transaction amount must be valid")

        controller = self.wiring.TelegramTransactionController(
            self.flow, ValidationPipeline(), projects=["Project A", "Project B"]
        )
        review = self.advance_to_review()
        result = controller.handle_callback(
            self.callback(review, "confirm"), **self.actor
        )
        durable = self.flow.get_transaction(self.record["transaction_id"], **self.actor)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_code"], "validation_error")
        self.assertIsNone(durable["last_error_code"])
        self.assertEqual(durable["current_state"], "confirmed_intent")

    def test_legacy_sheets_pending_manual_amount_resumes_without_drive_rewind(self):
        review = self.advance_to_review()
        intent = self.flow.confirm(
            self.record["transaction_id"], expected_version=review["version"], **self.actor
        )
        drive_pending = self.flow.mark_drive_pending(
            intent["transaction_id"], expected_version=intent["version"], **self.actor
        )
        reserved = self.flow.reserve_drive_upload(
            drive_pending["transaction_id"], expected_version=drive_pending["version"],
            file_id="legacy-drive-id", **self.actor
        )
        uploaded = self.flow.mark_drive_uploaded(
            reserved["transaction_id"], expected_version=reserved["version"],
            file_id="legacy-drive-id", web_view_link="https://drive.test/legacy-drive-id",
            **self.actor
        )
        sheets_pending = self.flow.mark_sheets_pending(
            uploaded["transaction_id"], expected_version=uploaded["version"], **self.actor
        )
        fields = dict(self.flow.get_transaction(
            sheets_pending["transaction_id"], **self.actor
        )["ocr_fields"])
        fields.pop("amount")
        legacy = self.store.transition(
            sheets_pending["transaction_id"], expected_version=sheets_pending["version"],
            allowed_from={"sheets_pending"},
            changes={
                "ocr_fields_json": json.dumps(fields),
                "needs_amount": 1,
                "entry_mode": "amount",
            },
            **self.actor,
        )

        result = self.controller.handle_manual_message("88.25", **self.actor)

        durable = self.flow.get_transaction(legacy["transaction_id"], **self.actor)
        self.assertTrue(result["ok"])
        self.assertEqual(durable["current_state"], "confirmed")
        self.assertEqual(durable["drive_file_id"], "legacy-drive-id")
        self.assertEqual(self.pipeline.calls, 1)

    def test_failed_missing_amount_is_routable_and_retry_resumes_save(self):
        legacy = self.make_failed_missing_amount()

        pending = self.flow.get_manual_pending(**self.actor)
        self.assertEqual(pending["transaction_id"], legacy["transaction_id"])
        submitted = self.controller.handle_manual_message("1,250.75", **self.actor)
        after_amount = self.flow.get_transaction(legacy["transaction_id"], **self.actor)

        self.assertTrue(submitted["ok"])
        self.assertEqual(submitted["prompt"]["current_state"], "failed")
        self.assertEqual(
            self.wiring.decode_callback(
                submitted["prompt"]["buttons"][0]["callback_data"]
            ).action,
            "retry",
        )
        self.assertEqual(after_amount["ocr_fields"]["amount"], 1250.75)
        self.assertFalse(after_amount["needs_amount"])
        self.assertIsNone(after_amount["entry_mode"])
        self.assertEqual(after_amount["current_state"], "failed")
        self.assertEqual(after_amount["retry_state"], "drive_pending")
        self.assertEqual(after_amount["last_error_code"], "DRIVE_TRANSIENT")
        self.assertEqual(after_amount["retry_count"], legacy["retry_count"])
        self.assertEqual(self.pipeline.calls, 0)

        retry_payload = self.callback(submitted["prompt"], "retry")
        retried = self.controller.handle_callback(retry_payload, **self.actor)
        duplicate = self.controller.handle_callback(retry_payload, **self.actor)
        durable = self.flow.get_transaction(legacy["transaction_id"], **self.actor)

        self.assertEqual(retried["prompt"]["current_state"], "confirmed")
        self.assertEqual(duplicate["error_code"], "stale_callback")
        self.assertEqual(durable["current_state"], "confirmed")
        self.assertEqual(self.pipeline.calls, 1)

    def test_multiple_manual_pending_can_select_failed_amount_without_mutation(self):
        failed = self.make_failed_missing_amount()
        other = self.flow.begin(
            tenant_id="tenant-test", platform="telegram", chat_id="1001",
            thread_id=None, session_id="failed-multiple", telegram_user_id="2002",
            source_image_path=self.slip,
            ocr_result={"parsed": {
                "reference_no": "FAILED-MULTIPLE-OTHER", "amount": None,
            }},
        )
        before_other = self.flow.get_transaction(other["transaction_id"], **self.actor)

        selection = self.controller.handle_manual_message("ignored", **self.actor)
        self.assertEqual(selection["error_code"], "manual_selection_required")
        failed_payload = next(
            item["callback_data"] for item in selection["prompt"]["buttons"]
            if self.wiring.decode_callback(item["callback_data"]).transaction_id
            == failed["transaction_id"]
        )
        selected = self.controller.handle_callback(failed_payload, **self.actor)
        submitted = self.controller.handle_manual_message("99.50", **self.actor)

        self.assertTrue(selected["ok"])
        self.assertTrue(submitted["ok"])
        self.assertEqual(submitted["prompt"]["current_state"], "failed")
        self.assertEqual(
            self.flow.get_transaction(other["transaction_id"], **self.actor),
            before_other,
        )
        self.assertEqual(self.pipeline.calls, 0)

    def test_back_and_cancel_use_durable_state(self):
        prompt = self.controller.render(self.record["transaction_id"], **self.actor)
        prompt = self.click(prompt, "select_project", "Project A")["prompt"]
        prompt = self.click(prompt, "back")["prompt"]
        cancelled = self.click(prompt, "cancel")

        self.assertEqual(prompt["current_state"], "waiting_project")
        self.assertEqual(cancelled["prompt"]["current_state"], "cancelled")

    def test_manual_entry_survives_restart_and_back_clears_entry_mode(self):
        prompt = self.controller.render(self.record["transaction_id"], **self.actor)
        manual = self.click(prompt, "manual_project")["prompt"]
        self.assertTrue(manual["manual_input_required"])
        self.assertIn("พิมพ์ชื่อโครงการ", manual["text"])

        restarted_store = self.flow_module.SQLiteStateStore(self.db_path)
        try:
            restarted_flow = self.flow_module.TransactionFlow(
                restarted_store,
                allowed_source_roots=[self.uploads],
                projects=["Project A", "Project B"],
            )
            restarted = self.wiring.TelegramTransactionController(
                restarted_flow, FakeSavePipeline(restarted_flow),
                projects=["Project A", "Project B"],
            )
            submitted = restarted.handle_manual_message(
                "Project Restarted", **self.actor
            )
            self.assertEqual(submitted["prompt"]["current_state"], "waiting_user")
        finally:
            restarted_store.close()

        second = self.flow.begin(
            tenant_id="tenant-test",
            platform="telegram",
            chat_id="1001",
            thread_id=None,
            session_id="session-back",
            telegram_user_id="2002",
            source_image_path=self.slip,
            ocr_result={"parsed": {
                "reference_no": "PHASE-C-002",
                "amount": 1,
                "date": "2026-08-30",
            }},
        )
        manual = self.controller.render(second["transaction_id"], **self.actor)
        manual = self.click(manual, "manual_project")["prompt"]
        backed = self.click(manual, "back")["prompt"]
        self.assertFalse(backed["manual_input_required"])

    def test_confirm_invokes_save_pipeline_and_is_idempotent(self):
        review = self.advance_to_review()
        confirm_payload = self.callback(review, "confirm")
        first = self.controller.handle_callback(confirm_payload, **self.actor)
        duplicate = self.controller.handle_callback(confirm_payload, **self.actor)

        self.assertEqual(first["prompt"]["current_state"], "confirmed")
        self.assertEqual(duplicate["prompt"]["current_state"], "confirmed")
        self.assertEqual(self.pipeline.calls, 1)
        self.assertEqual(self.controller.undelivered_prompts("tenant-test", **self.actor), [])
        self.assertIsNone(self.controller.acquire_initial_prompt_delivery(
            self.record["transaction_id"], **self.actor))

    def test_prompt_crash_before_telegram_send_is_retryable(self):
        transaction_id = self.record["transaction_id"]
        abandoned = self.controller.acquire_initial_prompt_delivery(
            transaction_id, **self.actor
        )
        self.expire_prompt_lease(transaction_id)
        recovered = self.controller.acquire_initial_prompt_delivery(
            transaction_id, **self.actor
        )

        self.assertIsNotNone(abandoned)
        self.assertIsNotNone(recovered)
        self.assertNotEqual(abandoned.owner_id, recovered.owner_id)
        durable = self.flow.get_transaction(transaction_id, **self.actor)
        self.assertEqual(durable["initial_prompt_state"], "delivering")
        self.assertEqual(durable["initial_prompt_attempt_count"], 2)
        self.controller.complete_initial_prompt(
            recovered, message_id="recovered-before-send", **self.actor
        )

    def test_prompt_crash_after_send_before_persistence_may_retry_delivery(self):
        transaction_id = self.record["transaction_id"]
        accepted_messages = []
        first = self.controller.acquire_initial_prompt_delivery(
            transaction_id, **self.actor
        )
        accepted_messages.append("telegram-accepted-1")
        self.expire_prompt_lease(transaction_id)
        second = self.controller.acquire_initial_prompt_delivery(
            transaction_id, **self.actor
        )
        accepted_messages.append("telegram-accepted-2")
        self.controller.complete_initial_prompt(
            second, message_id=accepted_messages[-1], **self.actor
        )

        durable = self.flow.get_transaction(transaction_id, **self.actor)
        self.assertIsNotNone(first)
        self.assertEqual(len(accepted_messages), 2)
        self.assertEqual(durable["initial_prompt_state"], "delivered")
        self.assertEqual(durable["initial_prompt_attempt_count"], 2)
        self.assertEqual(
            durable["initial_prompt_message_id"], "telegram-accepted-2"
        )

    def test_restart_takes_over_expired_prompt_lease(self):
        transaction_id = self.record["transaction_id"]
        original = self.controller.acquire_initial_prompt_delivery(
            transaction_id, **self.actor
        )
        self.assertIsNone(
            self.controller.acquire_initial_prompt_delivery(
                transaction_id, **self.actor
            )
        )
        self.expire_prompt_lease(transaction_id)

        restarted_store = self.flow_module.SQLiteStateStore(self.db_path)
        try:
            restarted_flow = self.flow_module.TransactionFlow(
                restarted_store,
                allowed_source_roots=[self.uploads],
                projects=["Project A", "Project B"],
            )
            restarted = self.wiring.TelegramTransactionController(
                restarted_flow,
                FakeSavePipeline(restarted_flow),
                projects=["Project A", "Project B"],
            )
            takeover = restarted.acquire_initial_prompt_delivery(
                transaction_id, **self.actor
            )
            self.assertIsNotNone(takeover)
            self.assertNotEqual(original.owner_id, takeover.owner_id)
            restarted.release_initial_prompt_delivery(takeover)
        finally:
            restarted_store.close()

    def test_already_delivered_prompt_replay_does_not_acquire_or_resend(self):
        transaction_id = self.record["transaction_id"]
        claim = self.controller.acquire_initial_prompt_delivery(
            transaction_id, **self.actor
        )
        self.controller.complete_initial_prompt(
            claim, message_id="telegram-delivered", **self.actor
        )

        replay = self.controller.acquire_initial_prompt_delivery(
            transaction_id, **self.actor
        )
        durable = self.flow.get_transaction(transaction_id, **self.actor)
        self.assertIsNone(replay)
        self.assertEqual(durable["initial_prompt_state"], "delivered")
        self.assertEqual(durable["initial_prompt_attempt_count"], 1)
        self.assertEqual(durable["initial_prompt_message_id"], "telegram-delivered")

    def test_retry_after_external_failure_resumes_durable_save(self):
        self.pipeline.fail_once = True
        review = self.advance_to_review()
        failed = self.click(review, "confirm")
        retried = self.click(failed["prompt"], "retry")

        self.assertFalse(failed["ok"])
        self.assertEqual(failed["prompt"]["current_state"], "failed")
        self.assertIn("รายการล่าสุด", failed["prompt"]["text"])
        self.assertNotIn("บันทึกไม่สำเร็จ", failed["prompt"]["text"])
        self.assertEqual(retried["prompt"]["current_state"], "confirmed")
        self.assertEqual(self.pipeline.calls, 2)

    def test_stale_callback_does_not_mutate(self):
        initial = self.controller.render(self.record["transaction_id"], **self.actor)
        stale_cancel = self.callback(initial, "cancel")
        self.click(initial, "select_project", "Project A")
        before = self.flow.get_transaction(self.record["transaction_id"], **self.actor)
        result = self.controller.handle_callback(stale_cancel, **self.actor)
        after = self.flow.get_transaction(self.record["transaction_id"], **self.actor)

        self.assertEqual(result["error_code"], "stale_callback")
        self.assertEqual(after["version"], before["version"])
        self.assertEqual(after["current_state"], "waiting_user")

    def test_wrong_telegram_user_does_not_mutate(self):
        prompt = self.controller.render(self.record["transaction_id"], **self.actor)
        before = self.flow.get_transaction(self.record["transaction_id"], **self.actor)
        wrong_actor = dict(self.actor, telegram_user_id="intruder")
        result = self.click(prompt, "cancel", actor=wrong_actor)
        after = self.flow.get_transaction(self.record["transaction_id"], **self.actor)

        self.assertEqual(result["error_code"], "unauthorized")
        self.assertEqual(after["version"], before["version"])

    def test_restart_between_callbacks_renders_from_sqlite(self):
        prompt = self.controller.render(self.record["transaction_id"], **self.actor)
        waiting_user = self.click(prompt, "select_project", "Project A")["prompt"]
        payload = self.callback(waiting_user, "use_sender")

        restarted_store = self.flow_module.SQLiteStateStore(self.db_path)
        try:
            restarted_flow = self.flow_module.TransactionFlow(
                restarted_store,
                allowed_source_roots=[self.uploads],
                projects=["Project A", "Project B"],
            )
            restarted = self.wiring.TelegramTransactionController(
                restarted_flow, FakeSavePipeline(restarted_flow),
                projects=["Project A", "Project B"],
            )
            result = restarted.handle_callback(payload, **self.actor)
            self.assertEqual(result["prompt"]["current_state"], "waiting_type")
        finally:
            restarted_store.close()

    def test_malformed_callback_fails_closed_without_mutation(self):
        before = self.flow.get_transaction(self.record["transaction_id"], **self.actor)
        result = self.controller.handle_callback("lk:not-valid", **self.actor)
        after = self.flow.get_transaction(self.record["transaction_id"], **self.actor)

        self.assertEqual(result["error_code"], "malformed_callback")
        self.assertEqual(after["version"], before["version"])
        self.assertEqual(after["current_state"], before["current_state"])

    def test_runtime_patch_intercepts_lekza_callback_and_delegates_others(self):
        prompt = self.controller.render(self.record["transaction_id"], **self.actor)
        cancel_payload = self.callback(prompt, "cancel")
        original_calls = []

        class Adapter:
            async def _handle_callback_query(self, update, context):
                original_calls.append(update.callback_query.data)

            async def _handle_text_message(self, update, context):
                original_calls.append("text")

        class Button:
            def __init__(self, text, callback_data):
                self.text = text
                self.callback_data = callback_data

        class Markup:
            def __init__(self, rows):
                self.inline_keyboard = rows

        fake_name = "phase_c_fake_telegram_adapter"
        fake_module = types.ModuleType(fake_name)
        fake_module.TelegramAdapter = Adapter
        fake_module.InlineKeyboardButton = Button
        fake_module.InlineKeyboardMarkup = Markup
        sys.modules[fake_name] = fake_module
        plugin = load_module("lekza_phase_c_plugin", PLUGIN_PATH)
        plugin._set_controller_for_tests(self.controller)
        self.assertTrue(plugin._patch_module(fake_name))

        class Query:
            def __init__(self, data):
                self.data = data
                self.message = types.SimpleNamespace(chat_id=1001)
                self.from_user = types.SimpleNamespace(id=2002)
                self.answers = []
                self.edits = []

            async def answer(self, **kwargs):
                self.answers.append(kwargs)

            async def edit_message_text(self, **kwargs):
                self.edits.append(kwargs)

        try:
            with patch.dict(os.environ, {"LEKZA_RUNTIME_ENV": "production"}):
                adapter = Adapter()
                lekza_query = Query(cancel_payload)
                asyncio.run(adapter._handle_callback_query(
                    types.SimpleNamespace(callback_query=lekza_query), None
                ))
                other_query = Query("cl:existing:0")
                asyncio.run(adapter._handle_callback_query(
                    types.SimpleNamespace(callback_query=other_query), None
                ))
        finally:
            sys.modules.pop(fake_name, None)

        self.assertEqual(original_calls, ["cl:existing:0"])
        self.assertEqual(len(lekza_query.answers), 1)
        self.assertEqual(len(lekza_query.edits), 1)
        durable = self.flow.get_transaction(self.record["transaction_id"], **self.actor)
        self.assertEqual(durable["current_state"], "cancelled")

    def _dispatch_review(self, payload, *, answer_error=None, user=2002, edit_error=None):
        from unittest.mock import AsyncMock

        class Adapter:
            async def _handle_callback_query(self, update, context):
                raise AssertionError("Delegated a Lekza callback")

            async def _handle_text_message(self, update, context):
                pass

        module = types.SimpleNamespace(
            TelegramAdapter=Adapter, InlineKeyboardButton=lambda *a, **kw: kw,
            InlineKeyboardMarkup=lambda rows: rows,
        )
        plugin = load_module("lekza_ack_test", PLUGIN_PATH)
        plugin._set_controller_for_tests(self.controller)
        query = types.SimpleNamespace(
            data=payload, from_user=types.SimpleNamespace(id=user),
            message=types.SimpleNamespace(chat_id=1001, reply_text=AsyncMock()),
            answer=AsyncMock(side_effect=answer_error),
            edit_message_text=AsyncMock(side_effect=edit_error),
        )
        with patch.dict(sys.modules, {"ack_adapter": module}), patch.dict(
            os.environ, {"LEKZA_RUNTIME_ENV": "production"}, clear=True
        ):
            self.assertTrue(plugin._patch_module("ack_adapter"))
            asyncio.run(Adapter()._handle_callback_query(
                types.SimpleNamespace(callback_query=query), None
            ))
        return query

    def test_company_double_tap_one_write_and_receipt_before_refresh(self):
        payload = self.callback(self.advance_to_review(), "confirm")
        plugin = load_module("lekza_progress_test", PLUGIN_PATH)
        class Adapter:
            async def _handle_callback_query(self, update, context):
                raise AssertionError
            async def _handle_text_message(self, update, context):
                pass
        module = types.SimpleNamespace(TelegramAdapter=Adapter,
            InlineKeyboardButton=lambda label, **kw: label, InlineKeyboardMarkup=lambda rows: rows)
        delivered = threading.Event()
        edits = []
        async def edit(**kwargs):
            edits.append(kwargs["text"])
            delivered.set()
        query = types.SimpleNamespace(data=payload, from_user=types.SimpleNamespace(id=2002),
            message=types.SimpleNamespace(chat_id=1001, reply_text=AsyncMock(), reply_markup="original"),
            answer=AsyncMock(), edit_message_reply_markup=AsyncMock(), edit_message_text=edit)
        update = types.SimpleNamespace(callback_query=query)
        calls = []
        def save(data, feedback, **actor):
            calls.append(data)
            feedback("saving")
            prompt = dict(current_state="confirmed", text="saved", buttons=[])
            feedback(prompt)
            calls.append(delivered.wait(2))
            return dict(ok=True, prompt=prompt)
        ctrl = types.SimpleNamespace(company_pilot=True, handle_callback=save)
        plugin._set_controller_for_tests(ctrl)
        async def run():
            dispatch = Adapter()._handle_callback_query
            await asyncio.gather(dispatch(update, None), dispatch(update, None))
            self.assertEqual(calls, [payload, True])
            self.assertEqual(edits, ["saved"])
            query.edit_message_reply_markup.assert_awaited_once()
            self.assertIn("กำลังบันทึก", str(query.edit_message_reply_markup.await_args))
            query.message.reply_text.assert_not_awaited()
            def interrupted(data, feedback, **actor):
                feedback("saving")
                raise TimeoutError
            ctrl.handle_callback = interrupted
            await dispatch(update, None)
            query.edit_message_reply_markup.assert_awaited_with(reply_markup="original")
            query.message.reply_text.assert_awaited_once()
            def failed(data, feedback, **actor):
                feedback("saving")
                return dict(ok=False, prompt=dict(current_state="failed", text="retry",
                    buttons=[dict(label="again",callback_data="lk:retry")]))
            ctrl.handle_callback = failed
            query.edit_message_text = AsyncMock(side_effect=TimeoutError)
            await dispatch(update, None)
            query.message.reply_text.assert_awaited_with(text="retry", reply_markup=[["again"]], parse_mode=None)
        with patch.dict(sys.modules, {"progress_adapter": module}), patch.dict(
                os.environ, {"LEKZA_RUNTIME_ENV": "production"}, clear=True):
            self.assertTrue(plugin._patch_module("progress_adapter"))
            asyncio.run(run())

    def test_confirm_ack_timeout_and_replay_save_once(self):
        payload = self.callback(self.advance_to_review(), "confirm")
        query = self._dispatch_review(payload, answer_error=TimeoutError())
        self.assertEqual(self.flow.get_transaction(
            self.record["transaction_id"], **self.actor)["current_state"], "confirmed")
        query.answer.assert_awaited_once()
        query.edit_message_text.assert_awaited_once()
        self._dispatch_review(payload)
        self.assertEqual(self.pipeline.calls, 1)

    def test_stalled_confirm_popup_times_out_without_losing_the_save(self):
        cancelled = []

        async def stalled(**kwargs):
            try:
                await asyncio.sleep(6)
            except asyncio.CancelledError:
                cancelled.append(True)
                raise

        payload = self.callback(self.advance_to_review(), "confirm")
        query = self._dispatch_review(payload, answer_error=stalled)
        self.assertEqual(cancelled, [True])
        self.assertEqual(self.pipeline.calls, 1)
        self.assertEqual(self.flow.get_transaction(
            self.record["transaction_id"], **self.actor)["current_state"], "confirmed")
        query.edit_message_text.assert_awaited_once()

    def test_retry_ack_timeout_recovers_original_transaction(self):
        self.pipeline.fail_once = True
        failed = self.click(self.advance_to_review(), "confirm")["prompt"]
        self._dispatch_review(self.callback(failed, "retry"), answer_error=TimeoutError())
        self.assertEqual(self.flow.get_transaction(
            self.record["transaction_id"], **self.actor)["current_state"], "confirmed")
        self.assertEqual(self.pipeline.calls, 2)

    def test_confirm_feedback_cannot_bypass_owner_or_stale_version(self):
        review = self.advance_to_review()
        payload = self.callback(review, "confirm")
        foreign = self._dispatch_review(payload, user=999, answer_error=TimeoutError())
        foreign.edit_message_text.assert_not_awaited()
        foreign.message.reply_text.assert_not_awaited()
        self.click(review, "back")
        stale = self._dispatch_review(payload)
        stale.message.reply_text.assert_awaited_once()
        stale.edit_message_text.assert_not_awaited()
        self.assertEqual(self.pipeline.calls, 0)

    def test_replayed_confirm_with_unchanged_receipt_is_silent(self):
        class BadRequest(Exception):
            pass

        payload = self.callback(self.advance_to_review(), "confirm")
        self._dispatch_review(payload)
        replay = self._dispatch_review(payload, edit_error=BadRequest("Message is not modified: unchanged"))
        replay.message.reply_text.assert_not_awaited()
        other = self._dispatch_review(payload, edit_error=BadRequest("Message can't be edited"))
        other.message.reply_text.assert_awaited_once()
        self.assertIn("บันทึกแล้ว", other.message.reply_text.await_args.args[0])
        self.assertEqual(self.pipeline.calls, 1)

    def test_confirm_edit_timeout_reports_saved_status_without_reposting(self):
        payload = self.callback(self.advance_to_review(), "confirm")
        query = self._dispatch_review(payload, edit_error=TimeoutError())
        query.message.reply_text.assert_awaited_once()
        self.assertIn("รายการล่าสุด", query.message.reply_text.await_args.args[0])
        self.assertIn("บันทึกแล้ว", query.message.reply_text.await_args.args[0])
        self.assertEqual(self.pipeline.calls, 1)

    def test_live_denial_never_delegates_and_recovery_keeps_buttons(self):
        from unittest.mock import AsyncMock
        plugin = load_module("live_gates", PLUGIN_PATH)
        delegated = []
        class Adapter:
            async def _handle_callback_query(self, update, context):
                delegated.append("callback")

            async def _handle_text_message(self, update, context):
                delegated.append("text")

            async def _handle_command(self, update, context):
                delegated.append("command")

        user = types.SimpleNamespace(id=42)
        message = types.SimpleNamespace(chat_id=42,from_user=user,message_id=2,reply_text=AsyncMock())
        query = types.SimpleNamespace(message=message,from_user=user,answer=AsyncMock(),edit_message_text=AsyncMock())
        update = types.SimpleNamespace(message=message,callback_query=query)
        with patch.dict(sys.modules, {"live_adapter":types.SimpleNamespace(TelegramAdapter=Adapter)}), \
             patch.dict(os.environ, {"LEKZA_RUNTIME_ENV":"production","LEKZA_LIVE_COMPANY":"TSK"}, clear=True), \
             patch.object(plugin, "_validate_staging_actor") as validate, \
             patch.object(plugin, "_load_runtime_module") as pilot, \
             patch.object(plugin, "_controller_from_environment") as controller:
            pilot.return_value.config.return_value = {"owner":"42"}
            self.assertTrue(plugin._patch_module("live_adapter"))
            adapter = Adapter()
            for problem in (PermissionError(),ValueError()):
                validate.side_effect = problem
                for message.text in ("/menu","/start","/help"):
                    asyncio.run(adapter._handle_command(update,None))
                message.text = "ordinary message"
                asyncio.run(adapter._handle_text_message(update,None))
                query.data = "other:command"
                asyncio.run(adapter._handle_callback_query(update,None))
            controller.assert_not_called()
            self.assertEqual(delegated,[])
            validate.side_effect = None
            controller.return_value.handle_manual_message.return_value = None
            asyncio.run(adapter._handle_text_message(update,None))
            self.assertEqual(delegated,["text"])
            controller.return_value.handle_callback.return_value = dict(
                ok=False,error_code="correction_pending",message="ใช้ /job resume แล้วกดปุ่มเดิม")
            for action in ("cf","rt"):
                query.data = "lk:test:1:"+action
                asyncio.run(adapter._handle_callback_query(update,None))
            self.assertEqual(message.reply_text.await_count,2)
            self.assertIn("/job resume",message.reply_text.await_args.args[0])
            query.edit_message_text.assert_not_called()

    def test_staging_menu_bypasses_slip_text_and_is_private(self):
        from unittest.mock import AsyncMock, Mock
        plugin = load_module("menu_wiring", PLUGIN_PATH)
        class Adapter:
            async def _handle_callback_query(self, update, context):
                pass

            async def _handle_text_message(self, update, context):
                raise AssertionError("shortcut reached agent")

            async def _handle_command(self, update, context):
                return "delegated"

        fake = types.SimpleNamespace(TelegramAdapter=Adapter)
        keyboard = Mock()
        message = types.SimpleNamespace(chat_id=42, from_user=types.SimpleNamespace(id=42),
                                        message_id=77, reply_text=AsyncMock())
        update = types.SimpleNamespace(message=message)
        def send(label):
            message.text = label
            asyncio.run(Adapter()._handle_text_message(update, None))

        with patch.dict(sys.modules, {"menu_adapter":fake,
                                      "telegram":types.SimpleNamespace(ReplyKeyboardMarkup=keyboard,
                                          InlineKeyboardButton=Mock(), InlineKeyboardMarkup=Mock())}), \
             patch.dict(os.environ, {"LEKZA_RUNTIME_ENV":"staging"}, clear=True), \
             patch.object(plugin, "_validate_staging_actor"), \
             patch.object(plugin, "_load_runtime_module") as pilot, \
             patch.object(plugin, "_controller_from_environment") as controller, \
             patch.object(plugin, "_validate_report_actor"), \
             patch.object(plugin, "_run_manual_pdf_report") as pdf, \
             patch.object(plugin, "_menu_summary", return_value=["test"]) as summary:
            pilot.return_value.config.return_value = {"owner":"42"}
            self.assertTrue(plugin._patch_module("menu_adapter"))
            def command(text):
                message.text = text
                return asyncio.run(Adapter()._handle_command(update, None))
            command("/start")
            message.reply_text.assert_awaited_once()
            self.assertTrue(keyboard.call_args.kwargs["is_persistent"])
            self.assertFalse(keyboard.call_args.kwargs["one_time_keyboard"])
            self.assertEqual(command("/start link"), "delegated")
            with patch.dict(os.environ, {"LEKZA_RUNTIME_ENV":"production"}):
                self.assertEqual(command("/start"), "delegated")
            message.reply_text.reset_mock()
            send("เมนู")
            menu = keyboard.call_args.args[0]
            self.assertEqual([2, 2, 2, 1], list(map(len, menu)))
            self.assertEqual(menu[-1], ["🗓 รายงานย้อนหลัง"])
            self.assertTrue(keyboard.call_args.kwargs["is_persistent"])
            for row in menu:
                for label in row:
                    send(label)
            pdf.assert_called_once_with("42", None, "77")
            self.assertEqual(summary.call_count, 4)
            self.assertEqual(message.reply_text.await_count, 7)
            message.chat_id = -42
            self.assertEqual(command("/start"), "delegated")
            send("เมนู")
            send(menu[2][1])
            message.chat_id = message.from_user.id = 43
            send(menu[1][0])
            self.assertEqual(message.reply_text.await_count, 7)
            self.assertEqual(summary.call_count, 4)
            self.assertEqual(pdf.call_count, 1)
            controller.assert_not_called()
            command("/job list")
            controller.assert_not_called()
            message.chat_id = message.from_user.id = 42
            service = controller.return_value.job_service
            service.command.return_value = {"text": "Project A"}
            command("/job create PILOT-01 Site A")
            service.command.assert_called_once_with("/job create PILOT-01 Site A", "42")
            service.confirm.return_value = "confirmed"
            callback = types.SimpleNamespace(data="job:yes:synthetic", message=message,
                from_user=message.from_user, answer=AsyncMock(), edit_message_text=AsyncMock())
            asyncio.run(Adapter()._handle_callback_query(types.SimpleNamespace(callback_query=callback), None))
            service.confirm.assert_called_once_with("job:yes:synthetic", "42")
            callback.edit_message_text.assert_awaited_once()

    def test_history_navigation_and_authorization_on_every_click(self):
        from datetime import datetime
        plugin = load_module("history_wiring", PLUGIN_PATH)
        now = datetime.fromisoformat("2027-01-01T00:01+07:00")

        class Adapter:
            async def _handle_callback_query(self, update, context):
                raise AssertionError("history reached agent")

            async def _handle_text_message(self, update, context):
                raise AssertionError("history reached agent")

        fake = types.SimpleNamespace(TelegramAdapter=Adapter)
        telegram = types.SimpleNamespace(InlineKeyboardButton=lambda label, callback_data: callback_data,
                                         InlineKeyboardMarkup=lambda rows: sum(rows, []))
        msg = types.SimpleNamespace(chat_id=42, reply_text=AsyncMock())
        query = types.SimpleNamespace(id="qa", from_user=types.SimpleNamespace(id=42), message=msg,
                                      answer=AsyncMock(), edit_message_text=AsyncMock())

        def click(data):
            query.data = data
            asyncio.run(Adapter()._handle_callback_query(types.SimpleNamespace(callback_query=query), None))

        with patch.dict(sys.modules, {"history_adapter":fake, "telegram":telegram}), patch.dict(
                os.environ, {"LEKZA_RUNTIME_ENV":"staging"}, clear=True), patch.object(
                plugin, "_menu_owner") as owner, patch.object(plugin, "_validate_report_actor") as auth, patch.object(
                plugin, "_run_history") as deliver, patch.object(plugin, "datetime") as clock:
            self.assertTrue(plugin._patch_module("history_adapter"))
            clock.now.return_value = now
            title, options = plugin._history_keyboard("start", now)
            self.assertIn("2570", title)
            self.assertIn("hist:m:2026-12", options)
            self.assertIn("hist:w:2026-12-27", options)
            click("hist:y:2026")
            self.assertIn("hist:pick:2026-02", query.edit_message_text.await_args.kwargs["reply_markup"])
            click("hist:pick:2026-02")
            options = query.edit_message_text.await_args.kwargs["reply_markup"]
            self.assertIn("hist:w:2026-02-01", options)
            self.assertIn("hist:m:2026-02", options)
            for invalid in ("hist:w:2026-02-04", "hist:m:2027-01", "hist:y:9999", "hist:pick:../"):
                click(invalid)
            owner.side_effect = PermissionError()
            click("hist:m:2026-12")
            owner.side_effect = None
            auth.side_effect = PermissionError()
            click("hist:m:2026-12")
            deliver.assert_not_called()
            auth.side_effect = None
            query.answer.side_effect = TimeoutError()
            click("hist:w:2026-02-01")
            deliver.assert_called_once_with("42", now, "w:2026-02-01", "qa")

    def test_recent_finds_prior_year_slip_by_confirmation_time_without_moving_totals(self):
        from datetime import datetime, timezone
        plugin = load_module("menu_recent", PLUGIN_PATH)
        scripts = plugin._reporting_scripts_path()
        query = plugin._load_runtime_module("lekza_menu_queries",
            scripts.parents[1] / "conversational-accounting-agent/scripts/query_accounting.py")
        projects = [dict(project_id="TSK-a", project_name="A", company_id="TSK")]
        first = dict(project_id="TSK-a", project="A", type="expense", category="labor",
                     transaction_id="prior", amount="123.45", status="confirmed", date="2026-12-29",
                     confirmed_at="2027-01-01T03:00:00Z")
        rows = [first] + [dict(first, transaction_id=str(i), date="2027-01-01",
                               confirmed_at=f"2027-01-01T09:0{i}:00+07:00", amount=str(i))
                          for i in range(1, 7)]
        rows.append(dict(first, transaction_id="deleted", status="deleted", amount="987.65"))
        now = datetime(2027, 1, 1, 4, tzinfo=timezone.utc)
        env = dict(LEKZA_RUNTIME_ENV="production", LEKZA_LIVE_COMPANY="TSK", LEKZA_TENANT_ID="TSK")
        with patch.dict(os.environ, env), patch.object(query, "build_reader") as reader:
            reader.return_value.read.return_value = (projects, rows)
            recent = "".join(plugin._menu_summary("recent", now))
            self.assertIn("29/12/2026", recent)
            self.assertIn("ค่าแรง", recent)
            self.assertLess(recent.index("123.45"), recent.index("6.00"))
            self.assertEqual(recent.count("LK-"), 5)
            self.assertNotIn("987.65", recent)
            self.assertIn("21.00", "".join(plugin._menu_summary("expense", now)))
            reader.return_value.read.return_value = (projects, [first])
            self.assertIn("123.45", "".join(plugin._menu_summary("recent", now)))
            self.assertIn("0.00", "".join(plugin._menu_summary("expense", now)))

    def test_staging_menu_reads_confirmed_current_month_across_books(self):
        from datetime import datetime, timezone
        plugin = load_module("menu_summary", PLUGIN_PATH)
        scripts = plugin._reporting_scripts_path()
        query = plugin._load_runtime_module("lekza_menu_queries",
            scripts.parents[1] / "conversational-accounting-agent/scripts/query_accounting.py")
        projects = [dict(project_id=code, project_name=code+" A", company_id=code)
                    for code in ("PILOT-01","PILOT-02")]
        rows = [dict(project_id=p["project_id"], project=p["project_name"], type=kind,
                     transaction_id=kind, amount=value, status="confirmed", date="2026-12-01")
                for p, kind, value in zip(projects, ["income","expense"], ["100.50","20.25"])]
        rows.extend([dict(rows[0], status="deleted", amount="999"),
                     dict(rows[1], transaction_id="older", date="2026-11-30", amount="888")])
        now = datetime(2026,11,30,18,tzinfo=timezone.utc)
        with patch.object(query, "build_reader") as reader:
            reader.return_value.read.return_value = (projects, rows)
            for action, expected in [("income","100.50"),("expense","20.25"),
                                     ("projects","80.25"),("recent","PILOT-02")]:
                result = "".join(plugin._menu_summary(action, now))
                self.assertIn(expected, result)
                self.assertNotIn("999", result)
                if action == "recent":
                    self.assertIn("888.00", result)
                else:
                    self.assertNotIn("888", result)
            reader.return_value.read.return_value = (projects[:1], rows)
            with self.assertRaises(ValueError):
                plugin._menu_summary("projects", now)

    def test_runtime_patch_routes_english_and_thai_manual_pdf_commands(self):
        original_calls = []
        replies = []

        class Adapter:
            async def _handle_callback_query(self, update, context):
                return None

            async def _handle_text_message(self, update, context):
                original_calls.append(update.message.text)

        class Message:
            def __init__(self, text, message_id, user_id=2002):
                self.text = text
                self.message_id = message_id
                self.chat_id = 1001
                self.from_user = types.SimpleNamespace(id=user_id)

            async def reply_text(self, text, **kwargs):
                replies.append(text)

        fake_name = "phase_c_manual_report_adapter"
        fake_module = types.ModuleType(fake_name)
        fake_module.TelegramAdapter = Adapter
        sys.modules[fake_name] = fake_module
        plugin = load_module("lekza_phase_c_manual_report_plugin", PLUGIN_PATH)
        self.assertTrue(plugin._patch_module(fake_name))
        environment = {
            "LEKZA_RUNTIME_ENV": "production",
            "LEKZA_REPORT_TELEGRAM_CHAT_ID": "1001",
            "LEKZA_REPORT_TELEGRAM_USER_IDS": "2002",
        }

        try:
            with patch.dict(os.environ, environment, clear=True), patch.object(
                plugin, "_run_manual_pdf_report"
            ) as run_report:
                adapter = Adapter()
                for message in (
                    Message("/report pdf", 77),
                    Message("รายงานเดือนนี้ pdf", 78),
                ):
                    asyncio.run(adapter._handle_text_message(
                        types.SimpleNamespace(message=message), None
                    ))

                unauthorized = Message("/report pdf", 79, user_id=9999)
                asyncio.run(adapter._handle_text_message(
                    types.SimpleNamespace(message=unauthorized), None
                ))
        finally:
            sys.modules.pop(fake_name, None)

        self.assertEqual(
            [call.args for call in run_report.call_args_list],
            [("1001", None, "77"), ("1001", None, "78")],
        )
        self.assertEqual(original_calls, [])
        self.assertEqual(replies, ["ไม่มีสิทธิ์ขอรายงานนี้"])

    def test_manual_pdf_authorization_rejects_missing_or_malformed_configuration(self):
        plugin = load_module("lekza_phase_c_manual_report_auth_plugin", PLUGIN_PATH)
        base = {
            "LEKZA_RUNTIME_ENV": "production",
            "LEKZA_REPORT_TELEGRAM_CHAT_ID": "1001",
            "LEKZA_REPORT_TELEGRAM_USER_IDS": "2002",
        }
        malformed = (
            ("LEKZA_REPORT_TELEGRAM_CHAT_ID", "not-a-chat"),
            ("LEKZA_REPORT_TELEGRAM_CHAT_ID", ""),
            ("LEKZA_REPORT_TELEGRAM_USER_IDS", ""),
            ("LEKZA_REPORT_TELEGRAM_USER_IDS", "2002,"),
            ("LEKZA_REPORT_TELEGRAM_USER_IDS", "2002,,2003"),
            ("LEKZA_REPORT_TELEGRAM_USER_IDS", "2002,not-a-user"),
            ("LEKZA_REPORT_TELEGRAM_USER_IDS", "2002,2002"),
        )
        for name, value in malformed:
            environment = dict(base)
            environment[name] = value
            with self.subTest(name=name, value=value), self.assertRaises(ValueError):
                plugin._validate_report_actor("1001", "2002", environment)

    def test_runtime_patch_consumes_pending_reference_from_effective_message(self):
        pending = self.controller.begin_from_ocr(
            tenant_id="1001",
            chat_id="1001",
            thread_id=None,
            session_id="effective-message-session",
            handoff_id="effective-message-handoff",
            telegram_user_id="2002",
            source_image_path=self.slip,
            ocr_result={"parsed": {}, "confidence": 1.0},
        )
        original_calls = []
        replies = []

        class Adapter:
            async def _handle_callback_query(self, update, context):
                return None

            async def _handle_text_message(self, update, context):
                original_calls.append("text")

        class Button:
            def __init__(self, text, callback_data):
                self.text = text
                self.callback_data = callback_data

        class Markup:
            def __init__(self, rows):
                self.inline_keyboard = rows

        class Message:
            text = "MANUAL-REFERENCE-001"
            chat_id = 1001
            from_user = types.SimpleNamespace(id=2002)

            async def reply_text(self, text, **kwargs):
                replies.append((text, kwargs))

        fake_name = "phase_c_effective_message_adapter"
        fake_module = types.ModuleType(fake_name)
        fake_module.TelegramAdapter = Adapter
        fake_module.InlineKeyboardButton = Button
        fake_module.InlineKeyboardMarkup = Markup
        sys.modules[fake_name] = fake_module
        plugin = load_module("lekza_phase_c_effective_message_plugin", PLUGIN_PATH)
        plugin._set_controller_for_tests(self.controller)
        self.assertTrue(plugin._patch_module(fake_name))

        update = types.SimpleNamespace(
            effective_message=Message(),
            effective_user=types.SimpleNamespace(id=2002),
        )
        try:
            with patch.dict(
                os.environ, {"LEKZA_RUNTIME_ENV": "production"}
            ), self.assertLogs(
                "lekza.accounting_transaction_buttons", level="INFO"
            ) as captured:
                adapter = Adapter()
                asyncio.run(adapter._handle_text_message(update, None))

            success_logs = "\n".join(captured.output)
            self.assertIn("message_present=True", success_logs)
            self.assertIn("text_present=True", success_logs)
            self.assertIn("manual result present=True", success_logs)
            self.assertIn("fallback original=false", success_logs)
            self.assertNotIn(Message.text, success_logs)
            self.assertNotIn("1001", success_logs)
            self.assertNotIn("2002", success_logs)

            with patch.dict(
                os.environ, {"LEKZA_RUNTIME_ENV": "production"}
            ), patch.object(
                self.controller,
                "handle_manual_message",
                return_value={
                    "ok": False,
                    "error_code": "invalid_transition",
                    "diagnostic_stage": "submit_manual",
                    "diagnostic_reason": "manual_input_not_expected",
                    "prompt": {"text": "diagnostic", "buttons": []},
                },
            ), self.assertLogs(
                "lekza.accounting_transaction_buttons", level="INFO"
            ) as diagnostic:
                asyncio.run(adapter._handle_text_message(update, None))

            diagnostic_logs = "\n".join(diagnostic.output)
            self.assertIn("error_code=invalid_transition", diagnostic_logs)
            self.assertIn("diagnostic_stage=submit_manual", diagnostic_logs)
            self.assertIn(
                "diagnostic_reason=manual_input_not_expected", diagnostic_logs
            )
            self.assertNotIn(Message.text, diagnostic_logs)
            self.assertNotIn("1001", diagnostic_logs)
            self.assertNotIn("2002", diagnostic_logs)

            sensitive_exception = "token=synthetic-secret raw customer text"
            with patch.dict(
                os.environ, {"LEKZA_RUNTIME_ENV": "production"}
            ), patch.object(
                self.controller,
                "handle_manual_message",
                side_effect=RuntimeError(sensitive_exception),
            ), self.assertLogs(
                "lekza.accounting_transaction_buttons", level="WARNING"
            ) as failed:
                asyncio.run(adapter._handle_text_message(update, None))

            failure_logs = "\n".join(failed.output)
            self.assertIn("error_type=RuntimeError", failure_logs)
            self.assertIn("fallback=true", failure_logs)
            self.assertNotIn(sensitive_exception, failure_logs)
            self.assertNotIn(Message.text, failure_logs)
            self.assertNotIn("1001", failure_logs)
            self.assertNotIn("2002", failure_logs)

            with patch.dict(
                os.environ, {"LEKZA_RUNTIME_ENV": "production"}
            ), patch.object(
                self.controller,
                "handle_manual_message",
                return_value={
                    "ok": False,
                    "error_code": "validation_error",
                    "message": "กรุณากรอกยอดใหม่",
                },
            ):
                asyncio.run(adapter._handle_text_message(update, None))
        finally:
            sys.modules.pop(fake_name, None)

        durable = self.flow.get_transaction(pending["transaction_id"], **self.actor)
        self.assertEqual(original_calls, ["text"])
        self.assertEqual(durable["reference_no"], "MANUAL-REFERENCE-001")
        self.assertFalse(durable["needs_reference"])
        self.assertEqual(len(replies), 3)
        self.assertEqual(replies[-1][0], "กรุณากรอกยอดใหม่")

    def test_runtime_patch_rebinds_already_registered_text_handler(self):
        pending = self.controller.begin_from_ocr(
            tenant_id="1001",
            chat_id="1001",
            thread_id=None,
            session_id="registered-handler-session",
            handoff_id="registered-handler-handoff",
            telegram_user_id="2002",
            source_image_path=self.slip,
            ocr_result={"parsed": {}, "confidence": 1.0},
        )
        original_calls = []
        replies = []

        class Adapter:
            async def _handle_callback_query(self, update, context):
                original_calls.append("callback")

            async def _handle_text_message(self, update, context):
                original_calls.append("text")

        class Handler:
            def __init__(self, callback):
                self.callback = callback

        class Button:
            def __init__(self, text, callback_data):
                self.text = text
                self.callback_data = callback_data

        class Markup:
            def __init__(self, rows):
                self.inline_keyboard = rows

        class Message:
            text = "REGISTERED-HANDLER-REFERENCE"
            chat_id = 1001
            from_user = types.SimpleNamespace(id=2002)

            async def reply_text(self, text, **kwargs):
                replies.append((text, kwargs))

        fake_name = "phase_c_registered_telegram_adapter"
        Adapter.__module__ = fake_name
        fake_module = types.ModuleType(fake_name)
        fake_module.TelegramAdapter = Adapter
        fake_module.InlineKeyboardButton = Button
        fake_module.InlineKeyboardMarkup = Markup
        sys.modules[fake_name] = fake_module
        plugin = load_module("lekza_phase_c_registered_plugin", PLUGIN_PATH)
        plugin._set_controller_for_tests(self.controller)

        adapter = Adapter()
        registered_text = Handler(adapter._handle_text_message)
        registered_callback = Handler(adapter._handle_callback_query)
        adapter._app = types.SimpleNamespace(
            handlers={0: [registered_text, registered_callback]}
        )
        gateway = types.SimpleNamespace(adapters={"telegram": adapter})
        update = types.SimpleNamespace(
            effective_message=Message(),
            effective_user=types.SimpleNamespace(id=2002),
        )

        try:
            with patch.dict(
                os.environ, {"LEKZA_RUNTIME_ENV": "production"}
            ), self.assertLogs(
                "lekza.accounting_transaction_buttons", level="INFO"
            ) as captured:
                self.assertIs(plugin._telegram_adapter(gateway), adapter)
                asyncio.run(registered_text.callback(update, None))

            logs = "\n".join(captured.output)
            self.assertIn("registered handler rebind text=1 callback=1", logs)
            self.assertIn("fallback original=false", logs)
            self.assertEqual(original_calls, [])
            self.assertIs(
                registered_text.callback.__func__, Adapter._handle_text_message
            )
            self.assertIs(
                registered_callback.callback.__func__, Adapter._handle_callback_query
            )
        finally:
            sys.modules.pop(fake_name, None)

        durable = self.flow.get_transaction(pending["transaction_id"], **self.actor)
        self.assertEqual(durable["reference_no"], "REGISTERED-HANDLER-REFERENCE")
        self.assertFalse(durable["needs_reference"])
        self.assertEqual(len(replies), 1)

    def test_managed_admission_preserves_bound_buttons_and_filters_stale_handlers(self):
        from functools import wraps

        plugin = load_module("lekza_admission_test", PLUGIN_PATH)
        name = "hermes_plugins.platforms__telegram.adapter"
        events = []

        class Adapter:
            async def _handle_callback_query(self, update, context):
                events.append("original")

            async def _handle_text_message(self, update, context):
                pass

        def admitted(callback):
            @wraps(callback)
            async def dispatch(update, context):
                events.append("admission")
                return await callback(update, context)
            dispatch._telegram_admitted = True
            return types.SimpleNamespace(callback=dispatch)

        Adapter.__module__ = name
        adapter = Adapter()
        stale = admitted(adapter._handle_callback_query)
        with patch.dict(sys.modules, {name: types.SimpleNamespace(TelegramAdapter=Adapter)}):
            self.assertTrue(plugin._patch_loaded_adapter())
            text = admitted(adapter._handle_text_message)
            callback = admitted(adapter._handle_callback_query)
            other = admitted(Adapter()._handle_callback_query)
            unknown = admitted(adapter._handle_callback_query)
            del unknown.callback._telegram_admitted
            handlers = [text, callback, stale, other, unknown]
            originals = [item.callback for item in handlers]
            adapter._app = types.SimpleNamespace(handlers={0: handlers})
            plugin._rebind_loaded_adapter_instances()
            self.assertEqual(plugin._registered_handler_counts(), {"text": 1, "callback": 1})
            self.assertEqual([item.callback for item in handlers], originals)
            with patch.object(plugin, "_live_company", return_value=False):
                update = types.SimpleNamespace(callback_query=types.SimpleNamespace(data="other"))
                asyncio.run(callback.callback(update, None))
            self.assertEqual(events, ["admission", "original"])
            handlers.remove(callback)
            self.assertEqual(plugin._registered_handler_counts()["callback"], 0)

    def test_managed_reload_keeps_bound_adapter_without_trusting_new_class(self):
        plugin = load_module("lekza_reload_test", PLUGIN_PATH)
        name = "hermes_plugins.platforms__telegram.adapter"
        mod = types.ModuleType(name)

        class Adapter:
            async def _handle_callback_query(self, update, context):
                pass

            async def _handle_text_message(self, update, context):
                pass

        Adapter.__module__ = name
        mod.TelegramAdapter = Adapter
        adapter = Adapter()
        callback = types.SimpleNamespace(callback=adapter._handle_callback_query)
        text = types.SimpleNamespace(callback=adapter._handle_text_message)
        adapter._app = types.SimpleNamespace(handlers={0: [callback, text]})
        gateway = types.SimpleNamespace(adapters={"telegram": adapter})
        with patch.dict(sys.modules, {name: mod}):
            self.assertTrue(plugin._patch_loaded_adapter())
            # The running object survives while Hermes replaces the module.
            mod.TelegramAdapter = type("Replacement", (), {})
            self.assertIs(plugin._telegram_adapter(gateway), adapter)
            self.assertIs(callback.callback.__func__, Adapter._handle_callback_query)
            self.assertIs(text.callback.__func__, Adapter._handle_text_message)
            self.assertFalse(hasattr(mod.TelegramAdapter, plugin._PATCH_ATTR))
            self.assertGreaterEqual(plugin._registered_handler_counts()["callback"], 1)
            adapter.send_lekza_transaction_prompt = Adapter().send_lekza_transaction_prompt
            with self.assertRaises(plugin.AdapterCompatibilityError):
                plugin._telegram_adapter(gateway)
            gateway.adapters["telegram"] = type("Unrelated", (Adapter,), {"__module__": name})()
            with self.assertRaises(plugin.AdapterCompatibilityError):
                plugin._telegram_adapter(gateway)

    def test_undelivered_recovery_is_actor_tenant_and_state_scoped(self):
        tid = self.record["transaction_id"]
        pending = self.controller.undelivered_prompts
        self.assertEqual(pending("tenant-test", **self.actor), [tid])
        self.assertEqual(pending("other-company", **self.actor), [])
        for key in ("chat_id", "telegram_user_id", "platform"):
            self.assertEqual(pending("tenant-test", **{**self.actor, key: "other"}), [])
        claim = self.controller.acquire_initial_prompt_delivery(tid, **self.actor)
        self.assertIsNone(self.controller.acquire_initial_prompt_delivery(tid, **self.actor))
        self.controller.complete_initial_prompt(claim, message_id="42", **self.actor)
        self.assertEqual(pending("tenant-test", **self.actor), [])
        self.assertEqual(self.pipeline.calls, 0)

    def test_recover_retries_notification_only_once_for_authorized_owner(self):
        plugin = load_module("lekza_recover_owner", PLUGIN_PATH)
        plugin._set_controller_for_tests(self.controller)
        send = AsyncMock(side_effect=[TimeoutError("private"), types.SimpleNamespace(message_id=42)])
        class Adapter:
            async def _handle_text_message(self, update, context):
                pass
            async def _handle_callback_query(self, update, context):
                pass
            async def send_lekza_transaction_prompt(self, *args):
                return await send(*args)

        adapter = Adapter()
        adapter._bot = types.SimpleNamespace(id=3000)
        plugin._PATCHED[Adapter] = {key: getattr(Adapter, key) for key in (
            "_handle_text_message", "_handle_callback_query", "send_lekza_transaction_prompt")}
        message = types.SimpleNamespace(reply_text=AsyncMock())

        def recover():
            asyncio.run(plugin._recover_prompts(adapter, message, "1001", "2002"))

        with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "3001:fake",
                                     "LEKZA_TENANT_ID": "tenant-test"}, clear=True), \
                patch.object(plugin, "_menu_owner") as owner, \
                patch.object(plugin, "_live_company", return_value=True):
            recover()  # wrong bot
            adapter._bot.id = 3001
            owner.side_effect = PermissionError()
            recover()
            send.assert_not_awaited()
            message.reply_text.assert_not_awaited()
            owner.side_effect = None
            adapter.send_lekza_transaction_prompt = Adapter().send_lekza_transaction_prompt
            with patch.object(self.controller, "acquire_initial_prompt_delivery") as claim:
                recover()
                claim.assert_not_called()
            send.assert_not_awaited()
            del adapter.send_lekza_transaction_prompt
            with self.assertLogs(plugin._LOG, level="ERROR") as logs:
                recover()
            self.assertNotIn("private", str(logs.output))
            recover()
            recover()
        self.assertEqual(send.await_count, 2)
        send.assert_awaited_with("1001", self.record["transaction_id"], "2002", None)
        self.assertEqual(self.controller.undelivered_prompts("tenant-test", **self.actor), [])
        self.assertEqual(self.pipeline.calls, 0)

    def test_reload_repairs_new_instance_and_rejects_unregistered_marker(self):
        plugin = load_module("lekza_recover_replacement", PLUGIN_PATH)
        name = "hermes_plugins.platforms__telegram.adapter"
        mod = types.ModuleType(name)
        def new_adapter():
            class Adapter:
                async def _handle_text_message(self, update, context):
                    pass
                async def _handle_callback_query(self, update, context):
                    pass
                async def _handle_command(self, update, context):
                    raise AssertionError("should not delegate recovery")
            Adapter.__module__ = name
            mod.TelegramAdapter = Adapter
            obj = Adapter()
            obj._app = types.SimpleNamespace(handlers={0: [
                types.SimpleNamespace(callback=obj._handle_command),
                types.SimpleNamespace(callback=obj._handle_callback_query)]})
            return obj

        with patch.dict(sys.modules, {name: mod}), patch.dict(os.environ, {"LEKZA_RUNTIME_ENV": "staging"}):
            original = new_adapter()
            plugin._patch_loaded_adapter()
            replacement = new_adapter()
            plugin._repair_reloaded_adapters()
            command, callback = replacement._app.handlers[0]
            self.assertEqual(callback.callback, replacement._handle_callback_query)
            message = types.SimpleNamespace(chat_id=123, from_user=types.SimpleNamespace(id=123), text="/recover")
            with patch.object(plugin, "_recover_prompts", new_callable=AsyncMock) as recover:
                asyncio.run(command.callback(types.SimpleNamespace(message=message), None))
                recover.assert_awaited_once_with(replacement, message, "123", "123")
            self.assertIn(type(original), plugin._PATCHED)
            plugin.__spec__.loader.exec_module(plugin)
            gateway = types.SimpleNamespace(adapters={"telegram": replacement})
            self.assertIs(plugin._telegram_adapter(gateway), replacement)
            plugin._PATCHED.clear()
            with self.assertRaises(plugin.AdapterCompatibilityError):
                plugin._telegram_adapter(gateway)

    def test_failed_adapter_leaves_one_recoverable_draft(self):
        plugin = load_module("lekza_recover_test", PLUGIN_PATH)
        plugin._set_controller_for_tests(self.controller)
        gateway = types.SimpleNamespace(adapters={"telegram": types.SimpleNamespace()})
        event = types.SimpleNamespace(source=types.SimpleNamespace(
            platform="telegram", chat_id="1001", user_id="2002", thread_id=None),
            message_id="synthetic-recover")
        data = dict(source_image_path=str(self.slip),
                    ocr_result={"parsed": {"reference_no": "RELOAD-TEST", "amount": "12.00"}})
        with patch.dict(os.environ, {"TELEGRAM_BOT_TOKEN": "3001:fake"}, clear=True), \
                patch.object(plugin, "_live_company", return_value=True), \
                patch.object(plugin, "_validate_staging_actor"), \
                patch.object(self.controller, "begin_from_ocr") as begin:
            with self.assertRaises(PermissionError):
                plugin.handoff_ocr_result(event, gateway, None, **data)
            begin.assert_not_called()
        with patch.dict(os.environ, {"LEKZA_RUNTIME_ENV": "production"}, clear=True):
            one = plugin.handoff_ocr_result(event, gateway, None, **data)
            two = plugin.handoff_ocr_result(event, gateway, None, **data)
            adapter = types.SimpleNamespace(send_lekza_transaction_prompt=AsyncMock(
                side_effect=TimeoutError("private data")))
            with patch.object(plugin, "_telegram_adapter", return_value=adapter):
                three = plugin.handoff_ocr_result(event, gateway, None, **data)
                self.assertTrue(three["delivery_pending"])
                self.assertEqual(three["transaction"]["transaction_id"], one["transaction"]["transaction_id"])
        self.assertTrue(one["delivery_pending"])
        tid = one["transaction"]["transaction_id"]
        self.assertEqual(two["transaction"]["transaction_id"], tid)
        self.assertEqual(self.controller.undelivered_prompts("1001", **self.actor), [tid])
        self.assertEqual(self.pipeline.calls, 0)

    def test_plugin_registration_rebinds_handlers_captured_before_patch(self):
        original_calls = []

        class Adapter:
            async def _handle_callback_query(self, update, context):
                original_calls.append("callback")

            async def _handle_text_message(self, update, context):
                original_calls.append("text")

        class Handler:
            def __init__(self, callback):
                self.callback = callback

        fake_name = "hermes_plugins.telegram_platform.adapter"
        Adapter.__module__ = fake_name
        fake_module = types.ModuleType(fake_name)
        fake_module.TelegramAdapter = Adapter
        sys.modules[fake_name] = fake_module
        adapter = Adapter()
        text_handler = Handler(adapter._handle_text_message)
        callback_handler = Handler(adapter._handle_callback_query)
        adapter._app = types.SimpleNamespace(
            handlers={0: [text_handler, callback_handler]}
        )
        plugin = load_module(
            "lekza_phase_c_registration_rebind_plugin", PLUGIN_PATH
        )

        class Context:
            def register_hook(self, name, callback):
                self.name = name
                self.callback = callback

        try:
            with self.assertLogs(
                "lekza.accounting_transaction_buttons", level="INFO"
            ) as captured, patch.object(
                plugin, "_start_registered_handler_watch", return_value=None
            ):
                plugin.register(Context())
            self.assertIn(
                "registered handler rebind text=1 callback=1",
                "\n".join(captured.output),
            )
            self.assertIs(
                text_handler.callback.__func__, Adapter._handle_text_message
            )
            self.assertIs(
                callback_handler.callback.__func__,
                Adapter._handle_callback_query,
            )
            self.assertEqual(original_calls, [])
        finally:
            sys.modules.pop(fake_name, None)

    def test_startup_watch_rebinds_adapter_created_after_plugin_registration(self):
        class Handler:
            def __init__(self, callback):
                self.callback = callback

        fake_name = "hermes_plugins.telegram_platform.adapter"
        previous = sys.modules.pop(fake_name, None)
        plugin = load_module("lekza_phase_c_startup_watch_plugin", PLUGIN_PATH)
        plugin._STARTUP_REBIND_TIMEOUT_SECONDS = 2.0

        class Context:
            def register_hook(self, name, callback):
                self.name = name
                self.callback = callback

        try:
            with self.assertLogs(
                "lekza.accounting_transaction_buttons", level="INFO"
            ) as captured:
                plugin.register(Context())

                class Adapter:
                    async def _handle_callback_query(self, update, context):
                        return None

                    async def _handle_text_message(self, update, context):
                        return None

                Adapter.__module__ = fake_name
                fake_module = types.ModuleType(fake_name)
                fake_module.TelegramAdapter = Adapter
                sys.modules[fake_name] = fake_module
                adapter = Adapter()
                text_handler = Handler(adapter._handle_text_message)
                callback_handler = Handler(adapter._handle_callback_query)
                adapter._app = types.SimpleNamespace(
                    handlers={0: [text_handler, callback_handler]}
                )
                deadline = time.monotonic() + 2.0
                while "startup handler ready text=1 callback=1" not in "\n".join(
                    captured.output
                ):
                    if time.monotonic() >= deadline:
                        self.fail("startup handler watch did not become ready")
                    time.sleep(0.02)

            self.assertIs(
                text_handler.callback.__func__, Adapter._handle_text_message
            )
            self.assertIs(
                callback_handler.callback.__func__,
                Adapter._handle_callback_query,
            )
        finally:
            sys.modules.pop(fake_name, None)
            if previous is not None:
                sys.modules[fake_name] = previous

    def test_image_ocr_handoff_creates_once_and_renders_initial_buttons(self):
        sent = []

        class Adapter:
            async def _handle_callback_query(self, update, context):
                return None

            async def _handle_text_message(self, update, context):
                return None

        class Button:
            def __init__(self, text, callback_data):
                self.text = text
                self.callback_data = callback_data

        class Markup:
            def __init__(self, rows):
                self.inline_keyboard = rows

        class Bot:
            async def send_message(self, **kwargs):
                sent.append(kwargs)
                return types.SimpleNamespace(message_id="telegram-message-1")

        fake_name = "phase_c_handoff_telegram_adapter"
        Adapter.__module__ = fake_name
        fake_module = types.ModuleType(fake_name)
        fake_module.TelegramAdapter = Adapter
        fake_module.InlineKeyboardButton = Button
        fake_module.InlineKeyboardMarkup = Markup
        sys.modules[fake_name] = fake_module
        plugin = load_module("lekza_phase_c_handoff_plugin", PLUGIN_PATH)
        plugin._set_controller_for_tests(self.controller)

        class Context:
            def __init__(self):
                self.hooks = {}

            def register_hook(self, name, callback):
                self.hooks[name] = callback

        plugin_context = Context()
        with patch.object(
            plugin, "_start_registered_handler_watch", return_value=None
        ):
            plugin.register(plugin_context)
        bridge = load_module("lekza_phase_c_bridge", BRIDGE_PATH)
        bridge_context = Context()
        bridge.register(bridge_context)
        adapter = Adapter()
        adapter._bot = Bot()
        adapter._bot.id = "3001"
        gateway = types.SimpleNamespace(adapters={"telegram": adapter})
        source = types.SimpleNamespace(
            platform="telegram",
            chat_id="1001",
            user_id="2002",
            thread_id=None,
        )
        event = types.SimpleNamespace(
            source=source,
            media_urls=["https://example.invalid/synthetic-slip.jpg"],
            media_types=["image/jpeg"],
            message_id="image-message-1",
        )
        retry_slip = self.uploads / "synthetic-slip-recached.jpg"
        retry_slip.write_bytes(b"\xff\xd8\xff\xe0synthetic-jpeg-recached")
        session_store = types.SimpleNamespace(
            get_or_create_session=lambda source: types.SimpleNamespace(
                session_id="image-session-1"
            )
        )
        ocr_result = {
            "akson_called": True,
            "http_status": 200,
            "confidence": 0.97,
            "raw_ocr_text": "synthetic",
            "parsed": {"reference_no": "PHASE-C-HANDOFF"},
            "usage": {},
        }
        restarted_stores = []
        observed_transaction_ids = []

        async def invoke_twice():
            hook = bridge_context.hooks["pre_gateway_dispatch"]
            hook(event, gateway=gateway, session_store=session_store)
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            observed_transaction_ids.append(
                self.store.get_by_reference("1001", "PHASE-C-HANDOFF")[
                    "transaction_id"
                ]
            )
            restarted_store = self.flow_module.SQLiteStateStore(self.db_path)
            restarted_stores.append(restarted_store)
            restarted_flow = self.flow_module.TransactionFlow(
                restarted_store,
                allowed_source_roots=[self.uploads],
                projects=["Project A", "Project B"],
            )
            plugin._set_controller_for_tests(
                self.wiring.TelegramTransactionController(
                    restarted_flow,
                    FakeSavePipeline(restarted_flow),
                    projects=["Project A", "Project B"],
                )
            )
            event.media_urls = [str(retry_slip)]
            hook(event, gateway=gateway, session_store=session_store)
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            observed_transaction_ids.append(
                restarted_store.get_by_reference("1001", "PHASE-C-HANDOFF")[
                    "transaction_id"
                ]
            )

        try:
            with patch.dict(os.environ, {"LEKZA_RUNTIME_ENV": "production"}), \
                    patch.object(
                        bridge,
                        "_materialize_media",
                        side_effect=lambda value: str(self.slip)
                        if value.startswith("https://") else value,
                    ), \
                    patch.object(
                        bridge, "call_akson_ocr", return_value=ocr_result
                    ) as ocr, \
                    patch.object(
                        bridge,
                        "call_akson_amount_extraction",
                        return_value="9.50",
                    ) as amount_fallback, \
                    patch.object(bridge.os, "makedirs"), \
                    patch("builtins.open", mock_open()):
                asyncio.run(invoke_twice())
        finally:
            for restarted_store in restarted_stores:
                restarted_store.close()
            sys.modules.pop(fake_name, None)
            sys.modules.pop("lekza_accounting_transaction_buttons", None)

        durable = self.store.get_by_reference("1001", "PHASE-C-HANDOFF")
        self.assertIsNotNone(durable)
        self.assertEqual(durable["ocr_fields"]["amount"], 9.5)
        self.assertFalse(durable["needs_amount"])
        self.assertEqual(amount_fallback.call_count, 1)
        self.assertEqual(ocr.call_count, 1)
        self.assertEqual(durable["initial_prompt_message_id"], "telegram-message-1")
        self.assertEqual(observed_transaction_ids, [durable["transaction_id"]] * 2)
        self.assertEqual(len(sent), 1)
        keyboard = sent[0]["reply_markup"].inline_keyboard
        callbacks = [button.callback_data for row in keyboard for button in row]
        self.assertTrue(callbacks)
        identities = [self.wiring.decode_callback(value) for value in callbacks]
        self.assertTrue(all(item.transaction_id == durable["transaction_id"] for item in identities))

    def test_near_duplicate_candidate_is_visible_before_confirmation(self):
        candidate = self.flow.begin(
            tenant_id="tenant-test",
            platform="telegram",
            chat_id="1001",
            thread_id=None,
            session_id="candidate-session",
            telegram_user_id="2002",
            source_image_path=self.slip,
            ocr_result={
                "confidence": 0.95,
                "duplicate_candidate": {
                    "transaction_id": self.record["transaction_id"],
                    "reasons": ["near_reference", "amount", "date"],
                },
                "parsed": {
                    "reference_no": "PHASE-C-002",
                    "amount": "1250.50",
                    "date": "2026-08-30",
                },
            },
        )
        prompt = self.controller.render(candidate["transaction_id"], **self.actor)
        self.assertIn("พบรายการเดิมที่คล้ายกัน", prompt["text"])
        self.assertEqual(
            prompt["duplicate_candidate"]["transaction_id"],
            self.record["transaction_id"],
        )

    def test_invalid_or_failed_amount_fallback_keeps_durable_manual_entry(self):
        class Context:
            def __init__(self):
                self.hooks = {}

            def register_hook(self, name, callback):
                self.hooks[name] = callback

        bridge = load_module("lekza_rc7_amount_fallback_bridge", BRIDGE_PATH)
        bridge_context = Context()
        bridge.register(bridge_context)
        source = types.SimpleNamespace(
            platform="telegram",
            chat_id="1001",
            user_id="2002",
            thread_id=None,
        )
        event = types.SimpleNamespace(
            source=source,
            media_urls=[str(self.slip)],
            media_types=["image/jpeg"],
            message_id=None,
        )

        def handoff_ocr_result(
            event, gateway, session_store, *, source_image_path, ocr_result
        ):
            transaction = self.flow.begin(
                tenant_id="1001",
                platform="telegram",
                chat_id="1001",
                thread_id=None,
                session_id=event.message_id,
                telegram_user_id="2002",
                source_image_path=source_image_path,
                ocr_result=ocr_result,
            )
            return {"transaction": transaction}

        def obtain_ingress(*args, **kwargs):
            return types.SimpleNamespace(
                status="ready", ocr_result=kwargs["ocr_reader"](),
                transaction_id=None,
            )

        buttons = types.SimpleNamespace(
            lookup_ocr_ingress=lambda *args: None,
            obtain_ocr_ingress=obtain_ingress,
            find_ocr_duplicate_candidates=lambda outcome: [],
            persist_ocr_ingress_result=lambda outcome: outcome,
            complete_ocr_ingress=lambda outcome, transaction_id: None,
            handoff_ocr_result=handoff_ocr_result,
        )
        gateway = types.SimpleNamespace(adapters={
            "telegram": types.SimpleNamespace(
                _bot=types.SimpleNamespace(id="3001")
            )
        })
        cases = (
            ("api-failure", None),
            ("zero", "0"),
            ("negative", "-1"),
            ("malformed", "not-a-number"),
        )

        try:
            with patch.dict(os.environ, {"LEKZA_RUNTIME_ENV": "production"}), \
                    patch.dict(
                        "sys.modules",
                        {"lekza_accounting_transaction_buttons": buttons},
                    ), \
                    patch.object(
                        bridge,
                        "_materialize_media",
                        return_value=str(self.slip),
                    ), \
                    patch.object(bridge, "call_akson_ocr") as ocr, \
                    patch.object(
                        bridge,
                        "call_akson_amount_extraction",
                        side_effect=[value for _, value in cases],
                    ) as fallback, \
                    patch.object(bridge.os, "makedirs"), \
                    patch("builtins.open", mock_open()):
                for label, _ in cases:
                    reference_no = f"RC7-{label.upper()}"
                    event.message_id = f"rc7-{label}-message"
                    ocr.return_value = {
                        "akson_called": True,
                        "confidence": 1.0,
                        "parsed": {"reference_no": reference_no},
                    }
                    result = bridge_context.hooks["pre_gateway_dispatch"](
                        event, gateway=gateway
                    )
                    self.assertEqual(result, {"action": "skip"})

                    durable = self.store.get_by_reference(
                        "1001", reference_no
                    )
                    self.assertNotIn("amount", durable["ocr_fields"])
                    self.assertTrue(durable["needs_amount"])
                    self.assertEqual(durable["entry_mode"], "amount")
        finally:
            sys.modules.pop("lekza_rc7_amount_fallback_bridge", None)

        self.assertEqual(fallback.call_count, len(cases))

    def test_incompatible_adapter_shape_fails_with_clear_diagnostic(self):
        class IncompatibleAdapter:
            async def _handle_callback_query(self, update, context):
                return None

        fake_name = "phase_c_incompatible_telegram_adapter"
        fake_module = types.ModuleType(fake_name)
        fake_module.TelegramAdapter = IncompatibleAdapter
        sys.modules[fake_name] = fake_module
        plugin = load_module("lekza_phase_c_incompatible_plugin", PLUGIN_PATH)
        try:
            with self.assertRaisesRegex(
                plugin.AdapterCompatibilityError,
                "missing callable handler.*_handle_text_message",
            ):
                plugin._patch_module(fake_name, strict=True)
        finally:
            sys.modules.pop(fake_name, None)


    def test_conversational_routing_amount_valid_passes(self):
        # 1. amount 363.00 ผ่าน
        record = self.flow.begin(
            tenant_id="tenant-test", platform="telegram", chat_id="1001",
            thread_id=None, session_id="conv-amount-valid", telegram_user_id="2002",
            source_image_path=self.slip,
            ocr_result={"parsed": {
                "reference_no": "CONV-AMOUNT-VALID",
                "amount": None,
                "date": "2026-08-30",
            }},
        )
        result = self.controller.handle_manual_message("363.00", **self.actor)
        self.assertTrue(result["ok"])
        self.assertEqual(result["prompt"]["current_state"], "waiting_project")

        # Verify transaction state and version updated
        durable = self.flow.get_transaction(record["transaction_id"], **self.actor)
        self.assertEqual(durable["ocr_fields"]["amount"], 363.00)
        self.assertFalse(durable["needs_amount"])
        self.assertEqual(durable["version"], record["version"] + 1)
        self.assertIsNone(durable["entry_mode"])
        self.assertIsNone(self.flow.get_pending_manual_input(**self.actor))

    def test_conversational_routing_date_valid_passes(self):
        # 2. date 2026-09-06 ผ่าน
        record = self.flow.begin(
            tenant_id="tenant-test", platform="telegram", chat_id="1001",
            thread_id=None, session_id="conv-date-valid", telegram_user_id="2002",
            source_image_path=self.slip,
            ocr_result={"parsed": {
                "reference_no": "CONV-DATE-VALID",
                "amount": 363,
                "date": None,
            }},
        )
        result = self.controller.handle_manual_message("2026-09-06", **self.actor)
        self.assertTrue(result["ok"])
        self.assertEqual(result["prompt"]["current_state"], "waiting_project")

        # Verify transaction state and version updated
        durable = self.flow.get_transaction(record["transaction_id"], **self.actor)
        self.assertEqual(durable["ocr_fields"]["date"], "2026-09-06")
        self.assertEqual(durable["version"], record["version"] + 1)
        self.assertIsNone(durable["entry_mode"])
        self.assertIsNone(self.flow.get_pending_manual_input(**self.actor))

    def assert_selected_mixed_mode_fallback(self, selected_mode, other_mode, text):
        selected = self.begin_manual_pending("MIXED-SELECTED", 0, selected_mode)
        self.begin_manual_pending("MIXED-OTHER", 1, other_mode)
        self.flow.select_manual_pending(
            selected["transaction_id"], expected_version=selected["version"],
            **self.actor,
        )
        for existing_pending in (False, True):
            if existing_pending:
                self.store.set_pending_manual_input(text, other_mode, **self.actor)
            for invalid_text in (text, "ยอดวันนี้", "not-a-value"):
                with self.subTest(pending=existing_pending, text=invalid_text):
                    before = list(self.store._connection.iterdump())
                    with (
                        patch.object(self.flow, "stage_pending_manual_input",
                                     side_effect=AssertionError("Unexpected staging")),
                        patch.object(self.flow, "get_pending_manual_input",
                                     side_effect=AssertionError("Unexpected pending read")),
                    ):
                        result = self.controller.handle_manual_message(
                            invalid_text, **self.actor
                        )
                    self.assertIsNone(result)
                    self.assertEqual(list(self.store._connection.iterdump()), before)
                    self.assertEqual(self.pipeline.calls, 0)

    def test_resolved_input_ignores_pending_overwrite_after_validation(self):
        for mode, text, other_mode, other_text in (
            ("date", "2026-09-06", "amount", "363.00"),
            ("amount", "363.00", "date", "2026-09-06"),
        ):
            with self.subTest(mode=mode):
                selected = self.begin_manual_pending(f"RACE-{mode}", 0, mode)
                peer = self.begin_manual_pending(f"RACE-{mode}", 1, other_mode)
                self.flow.select_manual_pending(
                    selected["transaction_id"],
                    expected_version=selected["version"], **self.actor,
                )
                self.store.set_pending_manual_input(text, mode, **self.actor)
                peer_before = self.store.get(peer["transaction_id"])
                validator = self.flow.validate_manual_input
                overwritten = []

                def validate_then_overwrite(value, *, input_mode):
                    validated = validator(value, input_mode=input_mode)
                    writer = self.flow_module.SQLiteStateStore(self.db_path)
                    try:
                        writer.set_pending_manual_input(
                            other_text, other_mode, **self.actor
                        )
                        overwritten.append(writer.get_pending_manual_input(**self.actor))
                    finally:
                        writer.close()
                    return validated

                with (
                    patch.object(self.flow, "validate_manual_input",
                                 side_effect=validate_then_overwrite) as validation,
                    patch.object(self.flow, "stage_pending_manual_input",
                                 side_effect=AssertionError("Unexpected staging")),
                    patch.object(self.flow, "get_pending_manual_input",
                                 side_effect=AssertionError("Unexpected pending read")),
                    patch.object(self.flow, "submit_manual",
                                 wraps=self.flow.submit_manual) as submit,
                ):
                    result = self.controller.handle_manual_message(text, **self.actor)
                self.assertTrue(result["ok"])
                validation.assert_called_once_with(text, input_mode=mode)
                submit.assert_called_once_with(
                    selected["transaction_id"], expected_version=selected["version"],
                    value=text, pending_manual_input=None, **self.actor,
                )
                updated = self.store.get(selected["transaction_id"])
                self.assertEqual(updated["version"], selected["version"] + 1)
                self.assertIsNone(updated["entry_mode"])
                self.assertEqual(updated["ocr_fields"][mode],
                                 "2026-09-06" if mode == "date" else 363.00)
                self.assertEqual(self.store.get(peer["transaction_id"]), peer_before)
                self.assertEqual(self.store.get_pending_manual_input(**self.actor),
                                 overwritten[0])
                self.assertIsNone(self.store.get_manual_selection(**self.actor))

    def test_selected_amount_with_date_peer_rejects_date_without_mutation(self):
        self.assert_selected_mixed_mode_fallback("amount", "date", "2026-09-06")

    def test_selected_date_with_amount_peer_rejects_amount_without_mutation(self):
        self.assert_selected_mixed_mode_fallback("date", "amount", "363.00")

    def test_selected_mixed_mode_matching_input_only_updates_selected(self):
        records = {
            mode: self.begin_manual_pending("MIXED-MATCH", index, mode)
            for index, mode in enumerate(("amount", "date"))
        }
        for mode, text in (("amount", "363.00"), ("date", "2026-09-06")):
            with self.subTest(mode=mode):
                selected = records[mode]
                other = records["date" if mode == "amount" else "amount"]
                before_other = self.store.get(other["transaction_id"])
                self.flow.select_manual_pending(
                    selected["transaction_id"],
                    expected_version=selected["version"], **self.actor,
                )
                result = self.controller.handle_manual_message(text, **self.actor)
                self.assertTrue(result["ok"])
                updated = self.store.get(selected["transaction_id"])
                self.assertEqual(updated["version"], selected["version"] + 1)
                self.assertIsNone(updated["entry_mode"])
                self.assertEqual(self.store.get(other["transaction_id"]), before_other)
                self.assertIsNone(self.store.get_manual_selection(**self.actor))
                self.assertIsNone(self.flow.get_pending_manual_input(**self.actor))

    def test_mixed_modes_without_selection_still_require_matching_selection(self):
        records = {
            mode: self.begin_manual_pending("MIXED-NO-SELECT", index, mode)
            for index, mode in enumerate(("amount", "date"))
        }
        before = [self.store.get(r["transaction_id"]) for r in records.values()]
        for mode, text in (("date", "2026-09-06"), ("amount", "363.00")):
            with self.subTest(mode=mode):
                result = self.controller.handle_manual_message(text, **self.actor)
                self.assertEqual(result["error_code"], "manual_selection_required")
                identities = [
                    self.wiring.decode_callback(button["callback_data"])
                    for button in result["prompt"]["buttons"]
                ]
                self.assertEqual(
                    [identity.transaction_id for identity in identities],
                    [records[mode]["transaction_id"]],
                )
                pending = self.flow.get_pending_manual_input(**self.actor)
                self.assertEqual(pending["input_mode"], mode)
                self.assertEqual(pending["typed_value"], text)
                self.assertIsNone(self.store.get_manual_selection(**self.actor))
                self.assertEqual(
                    [self.store.get(r["transaction_id"]) for r in records.values()],
                    before,
                )

    def test_conversational_routing_amount_invalid_fallback(self):
        # 3. amount + "ยอดวันนี้" → None และ state/version ไม่เปลี่ยน
        record = self.flow.begin(
            tenant_id="tenant-test", platform="telegram", chat_id="1001",
            thread_id=None, session_id="conv-amount-invalid", telegram_user_id="2002",
            source_image_path=self.slip,
            ocr_result={"parsed": {
                "reference_no": "CONV-AMOUNT-INVALID",
                "amount": None,
                "date": "2026-08-30",
            }},
        )
        before = self.flow.get_transaction(record["transaction_id"], **self.actor)

        result = self.controller.handle_manual_message("ยอดวันนี้", **self.actor)
        self.assertIsNone(result)

        after = self.flow.get_transaction(record["transaction_id"], **self.actor)
        self.assertEqual(before["version"], after["version"])
        self.assertEqual(before["current_state"], after["current_state"])
        self.assertNotIn("amount", after["ocr_fields"])
        self.assertEqual(before, after)
        self.assertIsNone(self.flow.get_pending_manual_input(**self.actor))

    def test_conversational_routing_date_invalid_fallback(self):
        # 4. date + "สรุปยอด" → None และ state/version ไม่เปลี่ยน
        record = self.flow.begin(
            tenant_id="tenant-test", platform="telegram", chat_id="1001",
            thread_id=None, session_id="conv-date-invalid", telegram_user_id="2002",
            source_image_path=self.slip,
            ocr_result={"parsed": {
                "reference_no": "CONV-DATE-INVALID",
                "amount": 363,
                "date": None,
            }},
        )
        before = self.flow.get_transaction(record["transaction_id"], **self.actor)

        result = self.controller.handle_manual_message("สรุปยอด", **self.actor)
        self.assertIsNone(result)

        after = self.flow.get_transaction(record["transaction_id"], **self.actor)
        self.assertEqual(before["version"], after["version"])
        self.assertEqual(before["current_state"], after["current_state"])
        self.assertNotIn("date", after["ocr_fields"])
        self.assertEqual(before, after)
        self.assertIsNone(self.flow.get_pending_manual_input(**self.actor))

    def test_natural_accounting_question_delegates_without_transaction_mutation(self):
        record = self.flow.begin(
            tenant_id="tenant-test", platform="telegram", chat_id="1001",
            thread_id=None, session_id="conv-natural-query", telegram_user_id="2002",
            source_image_path=self.slip,
            ocr_result={"parsed": {
                "reference_no": "CONV-NATURAL-QUERY",
                "amount": None,
                "date": "2026-09-07",
            }},
        )
        before = self.flow.get_transaction(record["transaction_id"], **self.actor)

        result = self.controller.handle_manual_message(
            "วันนี้จ่ายเท่าไหร่", **self.actor
        )

        self.assertIsNone(result)
        after = self.flow.get_transaction(record["transaction_id"], **self.actor)
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
