"""Synthetic labeled OCR regressions; no external services."""
import copy
from decimal import Decimal
import importlib.util
from pathlib import Path
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "labeled_bridge", ROOT / "plugins/accounting-slip-bridge/__init__.py")
BRIDGE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(BRIDGE)


class LabeledOCRTests(unittest.TestCase):
    @patch.dict("os.environ", {"LEKZA_RUNTIME_ENV":"staging"})
    def test_pilot_bank_date(self):
        for line in ("โอนเงินสำเร็จ\n**5 ก.ย. 2569 - 12:34 น.**",
                     "วันที่โอนเงิน: ๕ กันยายน พ.ศ. ๒๕๖๙", "Date\n05/09/2026",
                     "| วันที่ | 5 ก. ย. 2569 |", "วันที่ 05/09/2569 เวลา 12:34:56",
                     "โอนเงินสำเร็จ\n5 ก.ย. 2569\n12:34 น."):
            with self.subTest(line=line), patch.object(BRIDGE, "call_akson_date_extraction") as call:
                result = BRIDGE._normalize_ocr_result_for_handoff(
                    {"raw_response":{"pages":[{"markdown":line}]}})
                BRIDGE._add_extracted_date(result, None)
                call.assert_not_called()
                self.assertEqual(result["parsed"]["date"], "2026-09-05")
        for scalar in ("05/09/2026", "05/09/2569", "5 ก.ย. 2569", "2026-09-05"):
            result = {"parsed":{}}
            with patch.object(BRIDGE, "call_akson_date_extraction", return_value=scalar):
                BRIDGE._add_extracted_date(result, None)
                self.assertEqual(result["parsed"]["date"], "2026-09-05")

    @patch.dict("os.environ", {"LEKZA_RUNTIME_ENV":"staging"})
    def test_pilot_does_not_invent_or_override_dates(self):
        for data in ({"text":"วันที่ 31 ก.พ. 2569"}, {"text":"วันที่ 05/09/69"},
                     {"text":"หมายเหตุ 5 ก.ย. 2569 12:34"}, {},
                     {"parsed":{"date":"2026-09-01"},"text":"5 ก.ย. 2569 12:34"}):
            result = BRIDGE._normalize_ocr_result_for_handoff(data)
            self.assertNotIn("date", result["parsed"])

    def extract(self, text, parsed=None):
        original = {"raw_ocr_text": text, "parsed": parsed or {}}
        before = copy.deepcopy(original)
        result = dict(original["parsed"])
        with patch.object(BRIDGE.requests, "post", side_effect=AssertionError("network")):
            BRIDGE._add_labeled_text_fields(result, original)
        self.assertEqual(original, before)
        return result

    def test_synthetic_multiline_receipt(self):
        result = self.extract("Transfer amount\n7.25 THB\nDate\n2026-09-18\n"
                              "Payer\nTest Sender\nPayee\nTest Receiver")
        self.assertEqual(result, dict(amount="7.25", date="2026-09-18",
                                      payer="Test Sender", payee="Test Receiver"))

    def test_thai_markdown_labels(self):
        self.assertEqual(self.extract("**จำนวนเงิน:** 1,250.50 บาท\n"
                                     "วันที่: 2026-09-18\nผู้โอน: ผู้ทดสอบ\nผู้รับเงิน: ร้านทดสอบ"),
                         dict(amount="1250.50", date="2026-09-18",
                              payer="ผู้ทดสอบ", payee="ร้านทดสอบ"))

    def test_preserve_structured_values(self):
        fields = dict(amount=9, date="invalid", payer="Original", payee="Original")
        self.assertEqual(self.extract("Amount: 7.25\nDate: 2026-09-18\n"
                                      "Payer: Other\nPayee: Other", fields), fields)

    def test_missing_party_cannot_consume_next_labeled_line(self):
        self.assertEqual(self.extract("Payer\nPayee Demo Shop"), {"payee": "Demo Shop"})
        self.assertEqual(self.extract("ผู้โอน\nผู้รับเงิน ร้านทดลอง"), {"payee": "ร้านทดลอง"})

    def test_ambiguous_fields_are_not_refilled_by_second_pass(self):
        result = BRIDGE._normalize_ocr_result_for_handoff({
            "text": "Date: 2026-09-18\nDate: 2026-09-19\nPayee: One\nPayee: Two"
        })
        with patch.object(BRIDGE, "call_akson_date_extraction", return_value="2026-09-18"), \
             patch.object(BRIDGE, "call_akson_party_note_extraction",
                          return_value={"payee": "One", "payer": "Sender"}):
            BRIDGE._add_extracted_date(result, "synthetic")
            BRIDGE._add_extracted_party_note(result, "synthetic")
        self.assertEqual(result["parsed"], {"payer": "Sender"})

    def test_conflicting_values_remain_missing(self):
        self.assertEqual(self.extract("Amount: 1\nAmount: 2\nDate: 2026-09-18\n"
                                      "Date: 2026-09-19\nPayee: One\nPayee: Two"), {})

    def test_invalid_unlabeled_and_unsupported_layouts_remain_missing(self):
        for text in ("7.25\n2026-09-18\nTest Receiver", "Date: 2026-02-30",
                     "Amount: -2", "Amount: 1.234", "Payee\nDate\n2026-09-18",
                     "| Payee | Receiver |", "Payee: Date: 2026-09-18"):
            with self.subTest(text=text):
                result = self.extract(text)
                self.assertNotIn("payee", result)
                if not text.startswith("Payee\nDate"):
                    self.assertEqual(result, {})

    def test_malformed_alternative_is_not_ignored(self):
        self.assertEqual(self.extract("Date: 2026-09-18\nDate: unclear"), {})
        self.assertEqual(self.extract("Amount: 7.25\nAmount: unclear"), {})
        self.assertEqual(self.extract("Payee\nTime\n22:00"), {})

    def test_raw_pages_and_handoff(self):
        response = {"raw_response": {"pages": [{"markdown":
                    "Payer: Sender\nPayee: Receiver\nDate: 2026-09-18"}]}}
        result = BRIDGE._normalize_ocr_result_for_handoff(response)
        self.assertEqual(result["parsed"]["payee"], "Receiver")
        self.assertEqual(result["parsed"]["date"], "2026-09-18")

    def test_normalization_rejects_conflicting_and_malformed_amount_text(self):
        for text in ("Amount: 1\nAmount: 2", "Amount: 1.234",
                     "Amount: 7.25\nAmount: unclear", "Amount: 0",
                     "Amount: 1,23", "Amount: 7.25junk"):
            for source in ({"raw_ocr_text": text}, {"text": text},
                           {"raw_response": {"pages": [{"markdown": text}]}}):
                with self.subTest(text=text, source=source):
                    before = copy.deepcopy(source)
                    with patch.object(BRIDGE.requests, "post") as post:
                        result = BRIDGE._normalize_ocr_result_for_handoff(source)
                    self.assertNotIn("amount", result["parsed"])
                    self.assertEqual(source, before)
                    post.assert_not_called()

    def test_normalization_checks_amount_across_all_text_sources(self):
        result = BRIDGE._normalize_ocr_result_for_handoff({
            "raw_ocr_text": "Amount: 1",
            "raw_response": {"text": "Amount: 2"},
        })
        self.assertNotIn("amount", result["parsed"])

    def test_normalization_preserves_structured_amount_over_text(self):
        for source in ({"parsed": {"amount": 9}},
                       {"raw_response": {"parsed": {"amount": 9}}},
                       {"raw_response": {"data": {"amount": 9}}}):
            with self.subTest(source=source):
                result = BRIDGE._normalize_ocr_result_for_handoff({
                    **source, "raw_ocr_text": "Amount: 1\nAmount: 2",
                })
                self.assertEqual(result["parsed"]["amount"], 9)

    def test_normalization_accepts_equivalent_amounts_and_existing_formats(self):
        for text, expected in (
            ("Amount: 1\nAmount: 1.00", "1"),
            ("**จำนวนเงิน:** 1,250.50 บาท", "1250.50"),
            ("Transfer amount\n7.25 THB", "7.25"),
            ("Amount: ฿ 1.00", "1.00"),
        ):
            with self.subTest(text=text):
                result = BRIDGE._normalize_ocr_result_for_handoff({"text": text})
                self.assertEqual(
                    Decimal(result["parsed"]["amount"].replace(",", "")),
                    Decimal(expected),
                )
