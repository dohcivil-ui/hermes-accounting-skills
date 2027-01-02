import importlib.util
from pathlib import Path
import tempfile
import threading
import unittest

from PIL import Image


ROOT = Path(__file__).resolve().parents[2]
INGRESS_PATH = ROOT / "plugins/accounting-slip-bridge/ocr_ingress.py"
FLOW_PATH = ROOT / "plugins/accounting-slip-bridge/transaction_flow.py"


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class DuplicateSlipIngressTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.db_path = self.root / "state.sqlite3"
        self.image = self.root / "synthetic.png"
        canvas = Image.new("RGB", (96, 160), "white")
        for x in range(15, 80):
            for y in range(25, 135):
                if (x + y) % 11 < 4:
                    canvas.putpixel((x, y), (20, 80, 140))
        canvas.save(self.image)
        self.module = load_module("lekza_duplicate_slip_ingress", INGRESS_PATH)
        self.ledger = self.module.OcrIngressLedger(self.db_path, lease_seconds=5)
        self.calls = 0

    def test_ingress_only_persists_known_manual_field_names(self):
        clean = self.module._sanitized_ocr_result(
            {"manual_ocr_fields": ["payee", "date", "synthetic text", "date"]},
            "synthetic", None,
        )
        self.assertEqual(clean["manual_ocr_fields"], ["date", "payee"])
        self.assertEqual(self.module._sanitized_ocr_result(clean, "synthetic", None), clean)

    def tearDown(self):
        self.ledger.close()
        self.temp.cleanup()

    def read_ocr(self, reference_no="SYNTHETIC-REF-001"):
        self.calls += 1
        return {
            "confidence": 0.98,
            "parsed": {
                "reference_no": reference_no,
                "amount": 1250.5,
                "date": "2026-09-05",
                "payer": "Synthetic Payer",
                "payee": "Synthetic Payee",
            },
        }

    def finish(self, outcome, transaction_id="00000000-0000-4000-8000-000000000001"):
        self.ledger.complete(outcome, transaction_id=transaction_id)

    def test_cancelled_resend_reuses_ocr_and_never_hides_live_duplicate(self):
        flow_module = load_module("lekza_cancel_flow", FLOW_PATH)
        store = flow_module.SQLiteStateStore(self.db_path)
        try:
            flow = flow_module.TransactionFlow(store, allowed_source_roots=[self.root], projects=['A'])
            actor = dict(platform='telegram', chat_id='chat', telegram_user_id='user')

            def obtain(message, path=self.image):
                return self.ledger.obtain(tenant_id='tenant-1', message_identity=message,
                                          source_image_path=path, ocr_reader=self.read_ocr)

            def begin(outcome):
                tx = flow.begin(tenant_id='tenant-1', thread_id=None, session_id='s',
                                source_image_path=self.image,
                                ocr_result=outcome.ocr_result, **actor)
                self.finish(outcome, tx['transaction_id'])
                return tx

            old = begin(obtain('one'))
            flow.cancel(old['transaction_id'], expected_version=old['version'], **actor)
            self.assertEqual('cancelled', obtain('one').status)
            self.assertEqual('cancelled', self.ledger.lookup_message(
                tenant_id='tenant-1', message_identity='one').status)
            fresh = obtain('two')
            self.assertEqual('ready', fresh.status)
            self.assertTrue(fresh.ocr_result['reused_after_cancel'])
            self.assertFalse(self.ledger.find_candidates(fresh))
            self.assertEqual('processing', obtain('three').status)
            with store._connection:
                store._connection.execute("UPDATE ocr_ingress SET claim_expires_at=NULL")
            self.assertEqual('processing', obtain('one').status)
            fresh = obtain('after-interruption')
            self.assertEqual('ready', fresh.status)
            self.assertEqual('processing', obtain('two').status)
            self.assertEqual(1, self.calls)
            changed = self.root / 'changed.png'
            with Image.open(self.image) as canvas:
                canvas.putpixel((0, 0), (23, 42, 73))
                canvas.save(changed)
            other = obtain('four', changed)
            self.assertFalse(self.ledger.find_candidates(other))
            new = begin(fresh)
            self.assertNotEqual(old['transaction_id'], new['transaction_id'])
            self.assertEqual('duplicate', obtain('five').status)
            matches = self.ledger.find_candidates(other)
            self.assertEqual([new['transaction_id']], [m['transaction_id'] for m in matches])
            self.assertIn('exact_reference', matches[0]['reasons'])
            self.assertEqual(2, self.calls)
        finally:
            store.close()

    def test_cancelled_primary_keeps_another_active_warning(self):
        module = load_module("lekza_candidates_flow", FLOW_PATH)
        store = module.SQLiteStateStore(self.db_path)
        try:
            flow = module.TransactionFlow(store, allowed_source_roots=[self.root], projects=['A'])
            actor = dict(platform='telegram', chat_id='chat', telegram_user_id='user')
            def draft(ref, **extra):
                return flow.begin(tenant_id='tenant-1', thread_id=None, session_id='s',
                                  source_image_path=self.image, ocr_result=dict(self.read_ocr(ref), **extra),
                                  **actor)
            a, b = draft('REF-100'), draft('REF-101')
            options = [dict(transaction_id=t['transaction_id'], reasons=['near_reference']) for t in (a,b)]
            c = draft('REF-102', duplicate_candidate=options[0], other_candidates=options[1:])
            for prior, expected in [(a, b['transaction_id']), (b, None)]:
                flow.cancel(prior['transaction_id'], expected_version=prior['version'], **actor)
                self.assertEqual(expected, flow.get_transaction(c['transaction_id'], **actor)[
                    'duplicate_candidate_transaction_id'])
        finally:
            store.close()

    def test_same_message_replay_calls_ocr_once(self):
        first = self.ledger.obtain(
            tenant_id="tenant-1", message_identity="message-1",
            source_image_path=self.image, ocr_reader=self.read_ocr,
        )
        self.finish(first)
        replay = self.ledger.obtain(
            tenant_id="tenant-1", message_identity="message-1",
            source_image_path=self.image, ocr_reader=self.read_ocr,
        )
        self.assertEqual((self.calls, replay.status), (1, "duplicate"))

    def test_cached_result_cannot_attach_to_different_bytes_on_resume(self):
        original = self.ledger.obtain(
            tenant_id="tenant-1", message_identity="message-1",
            source_image_path=self.image, ocr_reader=self.read_ocr,
        )
        conn = self.ledger._connect()
        with conn:
            conn.execute("UPDATE ocr_ingress SET claim_expires_at=NULL WHERE ingress_id=?",
                         (original.ingress_id,))
        conn.close()
        other = self.image.with_name("different.jpg")
        other.write_bytes(self.image.read_bytes() + b"changed")
        with self.assertRaisesRegex(ValueError, "image"):
            self.ledger.obtain(tenant_id="tenant-1", message_identity="message-1",
                               source_image_path=other, ocr_reader=self.read_ocr)
        resumed = self.ledger.obtain(tenant_id="tenant-1", message_identity="message-1",
                                     source_image_path=self.image, ocr_reader=self.read_ocr)
        self.assertEqual((resumed.status, self.calls), ("ready", 1))

    def test_retry_cost_and_reason_persist_without_arbitrary_text(self):
        meter = dict(calls=2, missing=["amount","private"], unresolved=["amount"],
                     attempts=[dict(credits="0.25",estimated=False,secret="private"),dict(credits="private")])
        out = self.ledger.obtain(tenant_id="synthetic", message_identity="one",
            source_image_path=self.image, ocr_reader=lambda:dict(self.read_ocr(),ocr_meter=meter))
        self.ledger.persist_result(out)
        saved = out.ocr_result["ocr_meter"]
        self.assertNotIn("private", str(saved))
        self.assertEqual(saved["missing"], ["amount"])
        self.assertEqual(saved["attempts"], [dict(credits="0.25",estimated=False),{}])

    def test_meter_counts_http_calls_and_no_unconfigured_cost(self):
        from unittest.mock import patch
        bridge = load_module("lekza_ocr_meter", INGRESS_PATH.with_name("__init__.py"))
        with patch.dict("os.environ", {}, clear=True), patch.object(bridge.requests,"post"):
            calls = []
            token = bridge._meter.set(calls)
            try:
                bridge._akson_post("mock/upload")
                bridge._akson_post("mock/extract")
            finally:
                bridge._meter.reset(token)
            self.assertEqual(bridge._usage(calls),dict(calls=2,estimated_thb=None))
            with patch.dict("os.environ",dict(LEKZA_OCR_UPLOAD_THB="0.13",LEKZA_OCR_EXTRACT_THB="0.02")):
                result = dict(ocr_meter=bridge._usage(calls))
                clean = self.module._sanitized_ocr_result(result,"synthetic",None)
                self.assertEqual(clean["ocr_meter"],dict(calls=2,estimated_thb="0.15"))

    def test_new_message_with_identical_bytes_calls_ocr_once(self):
        first = self.ledger.obtain(
            tenant_id="tenant-1", message_identity="message-1",
            source_image_path=self.image, ocr_reader=self.read_ocr,
        )
        self.finish(first)
        replay = self.ledger.obtain(
            tenant_id="tenant-1", message_identity="message-2",
            source_image_path=self.image, ocr_reader=self.read_ocr,
        )
        self.assertEqual((self.calls, replay.status), (1, "duplicate"))

    def test_concurrent_identical_images_call_ocr_once(self):
        entered = threading.Event()
        release = threading.Event()
        results = []

        def slow_reader():
            self.calls += 1
            entered.set()
            self.assertTrue(release.wait(timeout=5))
            return {
                "confidence": 0.98,
                "parsed": {
                    "reference_no": "SYNTHETIC-REF-001",
                    "amount": 1250.5,
                    "date": "2026-09-05",
                    "payer": "Synthetic Payer",
                    "payee": "Synthetic Payee",
                },
            }

        def first_worker():
            ledger = self.module.OcrIngressLedger(self.db_path, lease_seconds=5)
            try:
                results.append(ledger.obtain(
                    tenant_id="tenant-1", message_identity="message-1",
                    source_image_path=self.image, ocr_reader=slow_reader,
                ))
            finally:
                ledger.close()

        worker = threading.Thread(target=first_worker)
        worker.start()
        self.assertTrue(entered.wait(timeout=5))
        second = self.ledger.obtain(
            tenant_id="tenant-1", message_identity="message-2",
            source_image_path=self.image, ocr_reader=self.read_ocr,
        )
        release.set()
        worker.join(timeout=5)
        self.assertFalse(worker.is_alive())
        self.assertEqual(second.status, "processing")
        self.assertEqual(self.calls, 1)

    def test_restart_replay_calls_ocr_once(self):
        first = self.ledger.obtain(
            tenant_id="tenant-1", message_identity="message-1",
            source_image_path=self.image, ocr_reader=self.read_ocr,
        )
        self.finish(first)
        self.ledger.close()
        self.ledger = self.module.OcrIngressLedger(self.db_path, lease_seconds=5)
        replay = self.ledger.obtain(
            tenant_id="tenant-1", message_identity="message-2",
            source_image_path=self.image, ocr_reader=self.read_ocr,
        )
        self.assertEqual((self.calls, replay.status), (1, "duplicate"))

    def test_near_reference_is_candidate_and_not_automatically_merged(self):
        first = self.ledger.obtain(
            tenant_id="tenant-1", message_identity="message-1",
            source_image_path=self.image, ocr_reader=self.read_ocr,
        )
        self.finish(first)

        changed = self.root / "changed.png"
        with Image.open(self.image) as source:
            modified = source.copy()
            modified.putpixel((1, 1), (1, 2, 3))
            modified.save(changed, compress_level=9)
        second = self.ledger.obtain(
            tenant_id="tenant-1", message_identity="message-2",
            source_image_path=changed,
            ocr_reader=lambda: self.read_ocr("SYNTHETIC-REF-002"),
        )
        candidates = self.ledger.find_candidates(second)
        self.assertEqual(second.status, "ready")
        self.assertEqual(candidates[0]["transaction_id"], first.transaction_id)
        self.assertIn("near_reference", candidates[0]["reasons"])

    def test_shared_transaction_reference_normalization_is_a_hard_duplicate(self):
        flow_module = load_module("lekza_duplicate_shared_flow", FLOW_PATH)
        store = flow_module.SQLiteStateStore(self.db_path)
        try:
            flow = flow_module.TransactionFlow(
                store, allowed_source_roots=[self.root], projects=["Project A"]
            )
            existing = flow.begin(
                tenant_id="tenant-1", platform="telegram", chat_id="chat-1",
                thread_id=None, session_id="session-1",
                telegram_user_id="user-1", source_image_path=self.image,
                ocr_result={"parsed": {
                    "reference_no": "AbC123", "amount": 1250.5,
                    "date": "2026-09-05", "payer": "Synthetic Payer",
                    "payee": "Synthetic Payee",
                }},
            )
            changed = self.root / "different-bytes.png"
            with Image.open(self.image) as source:
                modified = source.copy()
                modified.putpixel((2, 2), (9, 8, 7))
                modified.save(changed)
            incoming = self.ledger.obtain(
                tenant_id="tenant-1", message_identity="message-new",
                source_image_path=changed,
                ocr_reader=lambda: self.read_ocr("abc 123"),
            )

            candidates = self.ledger.find_candidates(incoming)

            self.assertEqual(candidates[0]["transaction_id"], existing["transaction_id"])
            self.assertIn("exact_reference", candidates[0]["reasons"])
        finally:
            store.close()

    def test_resized_compressed_image_requires_business_evidence_for_candidate(self):
        first = self.ledger.obtain(
            tenant_id="tenant-1", message_identity="message-original",
            source_image_path=self.image, ocr_reader=self.read_ocr,
        )
        self.finish(first)

        resized = self.root / "resized.jpg"
        with Image.open(self.image) as source:
            source.resize((72, 120)).save(resized, quality=72)
        related = self.ledger.obtain(
            tenant_id="tenant-1", message_identity="message-resized",
            source_image_path=resized,
            ocr_reader=lambda: self.read_ocr("DIFFERENT-900"),
        )
        candidates = self.ledger.find_candidates(related)
        self.assertIn("perceptual_image", candidates[0]["reasons"])
        self.assertIn("amount", candidates[0]["reasons"])
        self.assertIn("date", candidates[0]["reasons"])

        cropped = self.root / "cropped.jpg"
        with Image.open(self.image) as source:
            source.crop((8, 12, 88, 148)).resize((96, 160)).save(
                cropped, quality=75
            )
        cropped_outcome = self.ledger.obtain(
            tenant_id="tenant-1", message_identity="message-cropped",
            source_image_path=cropped,
            ocr_reader=lambda: self.read_ocr("CROPPED-900"),
        )
        cropped_candidates = self.ledger.find_candidates(cropped_outcome)
        self.assertIn("perceptual_image", cropped_candidates[0]["reasons"])

        unrelated = self.root / "unrelated-copy.jpg"
        with Image.open(self.image) as source:
            source.resize((64, 100)).save(unrelated, quality=65)
        different_business_data = self.ledger.obtain(
            tenant_id="tenant-1", message_identity="message-unrelated",
            source_image_path=unrelated,
            ocr_reader=lambda: {
                "confidence": 0.9,
                "parsed": {
                    "reference_no": "UNRELATED-500",
                    "amount": 1,
                    "date": "2025-01-01",
                    "payer": "Other Payer",
                    "payee": "Other Payee",
                },
            },
        )
        self.assertEqual(
            self.ledger.find_candidates(different_business_data), []
        )


if __name__ == "__main__":
    unittest.main()
