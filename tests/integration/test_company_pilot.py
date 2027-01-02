import importlib.util
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from contextlib import nullcontext

ROOT = Path(__file__).resolve().parents[2] / 'plugins/accounting-slip-bridge'


def load(name):
    spec = importlib.util.spec_from_file_location('test_pilot_' + name, ROOT / (name + '.py'))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


routes, flow, wiring, google = map(load, ('company_pilot', 'transaction_flow', 'telegram_wiring', 'google_adapters'))
BOOKS = {'PILOT-01': dict(name='Alpha', sheet='sheet-a', folder='folder-a'),
         'PILOT-02': dict(name='Beta', sheet='sheet-b', folder='folder-b')}


class PilotTests(unittest.TestCase):
    def test_live_one_book_owner_and_cross_company_hold(self):
        root = self.file.parent
        state = root / "state"
        state.mkdir()
        data = dict(scope="live-v1", owner="22", bot="11", books={"TSK": BOOKS["PILOT-01"]},
                    watch_names=["Beta"], owner_check=hashlib.sha256(b"lekza-live-v1/11/22").hexdigest())
        path = state / "company-books.json"
        path.write_text(json.dumps(data))
        env = dict(LEKZA_RUNTIME_ENV="production", LEKZA_LIVE_COMPANY="TSK",
                   LEKZA_REPORT_TELEGRAM_CHAT_ID="22", LEKZA_REPORT_TELEGRAM_USER_IDS="22",
                   TELEGRAM_ALLOWED_USERS="22", TELEGRAM_BOT_TOKEN="11:mock", LEKZA_TENANT_ID="TSK",
                   LEKZA_REPORT_TELEGRAM_BOT_TOKEN="11:mock", LEKZA_ACCOUNTING_SPREADSHEET_ID="sheet-a",
                   LEKZA_SLIP_FOLDER_ID="folder-a", LEKZA_TRANSACTION_STATE_DB=str(state/"transactions.db"),
                   LEKZA_REPORT_LEDGER_DB=str(state/"deliveries.db"))
        with patch.object(routes,"LIVE_ROOT",root):
            trm = dict(env, LEKZA_LIVE_COMPANY="TRM", LEKZA_TENANT_ID="TRM",
                       LEKZA_ACCOUNTING_SPREADSHEET_ID="sheet-b", LEKZA_SLIP_FOLDER_ID="folder-b")
            second = dict(data, books={"TRM": BOOKS["PILOT-02"]}, watch_names=["Alpha"])
            path.write_text(json.dumps(second))
            self.assertEqual(routes.config(trm), second)
            self.assertTrue(routes.on_hold(second, dict(payer="Alpha", payee="Beta")))
            for key in ("LEKZA_LIVE_COMPANY", "LEKZA_TENANT_ID",
                        "LEKZA_ACCOUNTING_SPREADSHEET_ID", "LEKZA_SLIP_FOLDER_ID"):
                with self.assertRaises(ValueError):
                    routes.config({**trm, key: env[key]})
            path.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                routes.config(trm)
            self.assertEqual(routes.config(env),data)
            for key in ("LEKZA_REPORT_TELEGRAM_CHAT_ID","TELEGRAM_ALLOWED_USERS",
                        "LEKZA_SLIP_FOLDER_ID","LEKZA_ACCOUNTING_SPREADSHEET_ID",
                        "LEKZA_LIVE_COMPANY","LEKZA_TRANSACTION_STATE_DB","TELEGRAM_BOT_TOKEN"):
                with self.subTest(key=key), self.assertRaises(ValueError):
                    routes.config({**env,key:"other"})
            for payer,payee in (("Alpha","Beta"),("Beta","Alpha"),("shop","Beta")):
                self.assertTrue(routes.on_hold(data,dict(payer=payer,payee=payee)))
            self.assertFalse(routes.on_hold(data,dict(payer="Alpha",payee="shop")))
            bound = json.loads(json.dumps(data))
            bound["books"]["TSK"]["bank_names"] = ["ALPHAENGIN"]
            path.write_text(json.dumps(bound))
            active = routes.config(env)
            for field, direction in (("payer", "expense"), ("payee", "income")):
                proposal = routes.review_proposal(active["books"], {field: "Alpha Engin."}, "", [])
                self.assertEqual(("TSK", direction), (proposal["company_id"], proposal["transaction_type"]))
            self.assertFalse(routes.review_proposal(active["books"], {"payer": "ALPHAENGIN2"}, "", []))
            self.assertTrue(routes.on_hold(active, dict(payer="ALPHAENGIN", payee="Beta")))
            self.assertTrue(routes.on_hold(active, dict(payer="Alpha", payee="ALPHAENGIN")))
            bound["watch_names"].append("Alpha-Engin")
            path.write_text(json.dumps(bound))
            with self.assertRaises(ValueError):
                routes.config(env)
            for key in ("watch_names", "aliases", "bank_names"):
                for bad in ("Beta", {"Beta": True}, [None], ["หจก."], [""], [] if key=="watch_names" else 33):
                    broken = json.loads(json.dumps(data))
                    target = broken if key=="watch_names" else broken["books"]["TSK"]
                    target[key] = bad
                    path.write_text(json.dumps(broken))
                    with self.subTest(key=key,bad=bad), self.assertRaises(ValueError):
                        routes.config(env)
            data["books"]["PILOT-02"] = BOOKS["PILOT-02"]
            path.write_text(json.dumps(data))
            with self.assertRaises(ValueError):
                routes.config(env)

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        base = Path(folder.name)
        self.file = base/'synthetic.jpg'
        self.file.write_bytes(b'\xff\xd8\xff\xe0synthetic-jpeg')
        store = flow.SQLiteStateStore(base/'test.db')
        self.addCleanup(store.close)
        self.flow = flow.TransactionFlow(store, allowed_source_roots=[base])
        self.actor = dict(platform='telegram', chat_id='owner', telegram_user_id='owner')
        self.ctrl = routes.controller(wiring, google, self.flow, Mock(), [], lambda: None,
                                      dict(books=BOOKS, owner='owner'), Mock())

    def begin(self, caption='', ref='REF-100', **fields):
        data = dict(reference_no=ref, date='2026-12-16', amount='100.25')
        data.update(fields)
        return self.ctrl.begin_from_ocr(chat_id='owner', telegram_user_id='owner',
            source_image_path=self.file, session_id='s', tenant_id='staging', handoff_id=caption+ref,
            thread_id=None, ocr_result={'parsed':data}, caption=caption)['transaction_id']

    def choose(self, tx, label):
        prompt = self.ctrl.render(tx, **self.actor)
        button = next(b for b in prompt['buttons'] if label in b['label'])
        return self.ctrl.handle_callback(button['callback_data'], **self.actor)

    def test_separate_companies_same_name_and_duplicate(self):
        for i, (co, cat, direction) in enumerate((('Alpha','รับงวดงาน','income'),('Beta','ค่าวัสดุ','expense'))):
            tx = self.begin(f'{co} | โครงการ ถนน A | {cat}', ref=f'slip-{i}')
            if i == 0:
                first = tx
            record = self.flow.get_transaction(tx, **self.actor)
            self.assertEqual('waiting_review', record['current_state'])
            self.assertEqual(direction, record['transaction_type'])
            self.assertEqual('ถนน A', record['project'])
            self.assertTrue(record['project_id'].startswith(f'PILOT-0{i+1}-'))
            self.assertFalse(record.get('drive_file_id'))
            prompt = self.ctrl.render(tx, **self.actor)
            self.assertIn(co, prompt['text'])
            self.assertIn('100.25', prompt['text'])
            old = prompt['buttons'][0]['callback_data']
            self.assertFalse(self.ctrl.handle_callback(old, **dict(self.actor, telegram_user_id='other'))['ok'])
            self.assertTrue(self.choose(tx,'แก้ไข')['ok'])
            self.assertFalse(self.ctrl.handle_callback(old, **self.actor)['ok'])
        self.assertEqual(first, self.begin('Beta | โครงการ ใหม่ | ค่าแรง', ref='slip-0'))
        self.file = self.file.with_name('other.jpg')
        self.file.write_bytes(b'\xff\xd8\xff\xe0other')
        with self.assertRaises(flow.DuplicateReferenceError):
            self.begin('Beta | โครงการ อื่น | ค่าแรง', ref='slip-0')

    def test_ocr_receipt_credits_and_reason(self):
        m = dict(calls=2, attempts=[dict(credits="0.25"),dict(credits="0.25")],
                 missing=["note","amount"], unresolved=["amount"])
        text = routes._ocr_receipt(m)
        for value in ("2 ครั้ง","บันทึกช่วยจำ","ยังอ่านไม่ได้ · ยอดเงิน","รวม 0.50"):
            self.assertIn(value, text)
        m["attempts"][0]["estimated"] = True
        self.assertIn("รวมประมาณ", routes._ocr_receipt(m))
        m["attempts"][1] = {}
        self.assertIn("ไม่ทราบ", routes._ocr_receipt(m))
        self.assertNotIn("รวม", routes._ocr_receipt(m))
        self.assertIn("1 ครั้ง", routes._ocr_receipt(dict(calls=1)))

    def test_ocr_on_first_card_and_receipt_excludes_duplicate_scans(self):
        import sqlite3
        from contextlib import closing
        tx = self.begin(payer="Alpha", payee="Test Vendor", note="ค่าแรง โครงการ งานตัวอย่าง")
        row = self.flow.get_transaction(tx, **self.actor)
        meter = dict(calls=2, attempts=[dict(credits="0.25"), dict(credits="0.25")],
                     missing=["date"], unresolved=[])
        with closing(sqlite3.connect(self.flow._store.path)) as db:
            db.execute("CREATE TABLE ocr_ingress(tenant_id,content_sha256,state,transaction_id,ocr_result_json)")
            db.execute("INSERT INTO ocr_ingress VALUES('staging','a','ready',NULL,?)", (json.dumps(dict(ocr_meter=meter)),))
            db.execute("INSERT INTO ocr_ingress VALUES('staging','b','completed',?,?)",
                       (tx, json.dumps(dict(ocr_meter=dict(calls=1)))))
            db.commit()
            for state in ("waiting_review", "confirmed"):
                with patch.object(self.flow, "get_transaction", return_value=dict(row, source_image_sha256="a", current_state=state)):
                    text = self.ctrl.render(tx, **self.actor)["text"]
                    self.assertIn("เรียก OCR 2 ครั้ง", text)
                    self.assertIn("รวม 0.50", text)
                    self.assertIn("รอบสองอ่านส่วนที่ขาดได้ครบ", text)
                db.execute("UPDATE ocr_ingress SET state='completed',transaction_id=?", (tx,))
                db.commit()

    def test_receipt_after_confirmation_is_scoped_and_exact(self):
        with patch.dict(BOOKS["PILOT-01"], bank_names=["ALPHAENGIN"]):
            tx = self.begin(payer="Alpha Engin", payee="Test Vendor", amount="12345.60",
                            note="ค่าแรง โครงการ งานตัวอย่าง")
            row = self.flow.get_transaction(tx, **self.actor)
            self.assertEqual(row["current_state"], "waiting_review")
            self.assertFalse(row.get("sheets_row_identity"))
            self.assertNotIn("บันทึกรายการสำเร็จ", self.ctrl.render(tx, **self.actor)["text"])
            with patch.object(self.flow, "get_transaction", return_value=dict(row, current_state="confirmed")):
                receipt = self.ctrl.render(tx, **self.actor)["text"]
            for value in ("กิจการ · Alpha", "บันทึกรายการสำเร็จ", "รายจ่าย 12,345.60 บาท",
                          "วันที่รายการ · 2026-12-16", "โครงการ · งานตัวอย่าง", "หมวด · ค่าแรง",
                          "LK-" + hashlib.sha256(tx.encode()).hexdigest()[:8]):
                self.assertEqual(receipt.count(value), 1)
            self.assertNotIn("Test Vendor", receipt)
            self.assertNotIn(row["reference_no"], receipt)
            income = dict(row, current_state="confirmed", transaction_type="income", category="installment")
            self.assertIn("รายรับ 12,345.60 บาท", wiring.TelegramTransactionController._prompt_text(income))

    def test_confirm_during_correction_keeps_review_or_retry(self):
        tx = self.begin('Alpha | โครงการ ถนน A | ค่าวัสดุ')
        with patch.object(routes, "audit_generation", side_effect=ValueError):
            blocked = self.choose(tx, "คอนเฟิร์ม")
            self.assertEqual("correction_pending",blocked["error_code"])
            self.assertIn("/job resume",blocked["message"])
            self.assertEqual(self.flow.get_transaction(tx, **self.actor)["current_state"], "waiting_review")
        with patch.object(routes, "audit_generation", side_effect=[0, ValueError(), ValueError()]), \
                patch.object(routes, "serialize_writes", return_value=nullcontext()):
            failed = self.choose(tx, "คอนเฟิร์ม")
            self.assertFalse(failed["ok"])
            self.assertIn("/job resume",failed["prompt"]["text"])
        prompt = self.ctrl.render(tx, **self.actor)
        self.assertTrue(any("ลองใหม่" in b["label"] for b in prompt["buttons"]))
        with patch.object(routes, "audit_generation", side_effect=ValueError):
            retry = self.choose(tx, "ลองใหม่")
            self.assertEqual("correction_pending", retry["error_code"])
            self.assertIn("/job resume", retry["message"])

    def test_date_choices_are_explicit_and_versioned(self):
        tx = self.begin('Alpha | โครงการ ถนน A | ค่าวัสดุ', date=None)
        prompt = self.ctrl.render(tx, **self.actor)
        buttons = [b for b in prompt['buttons'] if 'ใช้วันที่' in b['label']]
        self.assertEqual(len(buttons), 2)
        old = buttons[1]['callback_data']
        self.assertFalse(self.ctrl.handle_callback(old, **dict(self.actor, telegram_user_id='other'))['ok'])
        self.assertTrue(self.ctrl.handle_callback(old, **self.actor)['ok'])
        self.assertFalse(self.ctrl.handle_callback(old, **self.actor)['ok'])
        record = self.flow.get_transaction(tx, **self.actor)
        self.assertEqual('waiting_review', record['current_state'])
        self.assertFalse(record.get('drive_file_id'))

    def test_restart_between_insert_and_suggestion(self):
        from unittest.mock import patch
        with patch.object(self.ctrl, 'history', side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.begin()
        with self.flow._store._connection as db:
            self.assertEqual('', db.execute('SELECT company_id FROM transaction_state').fetchone()[0])
        tx = self.begin()
        self.assertIn('เลือกกิจการ', self.ctrl.render(tx, **self.actor)['text'])

    def test_memo_button_and_explicit_payer_memory_only_on_confirm(self):
        from tests.integration.test_telegram_transaction_wiring import FakeSavePipeline
        pipeline = FakeSavePipeline(self.flow)
        jobs = Mock()
        jobs.catalog.return_value = {routes.project_id('PILOT-01', routes.GENERAL):
                                     dict(name=routes.GENERAL, state='active')}
        with patch.object(google, 'ProductionSavePipeline', return_value=pipeline):
            self.ctrl = routes.controller(wiring, google, self.flow, Mock(), [], lambda: None,
                dict(books=BOOKS, owner='owner'), Mock(), jobs=jobs)
        fields = dict(payer='นาย ตัวอย่าง ก***', payee='ร้านสมมติ', note='เบิกค่างานรั้ว สวนตัวอย่าง')
        tx = self.begin(**fields)
        first = self.choose(tx, 'Alpha')['prompt']
        proposal = first['buttons'][0]
        self.assertEqual('สร้างจากหมายเหตุ · งานรั้ว สวนตัวอย่าง', proposal['label'])
        entry = self.choose(tx, 'สร้างโครงการใหม่')['prompt']
        self.assertTrue(entry['ask_project_name'])
        self.assertIn('ช่องข้อความ', entry['text'])
        self.assertFalse(self.ctrl.handle_callback(proposal['callback_data'], **self.actor)['ok'])
        for label in ('สร้างจากหมายเหตุ', 'รายจ่าย', 'ผู้รับเหมา', 'จำผู้โอน'):
            self.assertTrue(self.choose(tx, label)['ok'])
        row = self.flow.get_transaction(tx, **self.actor)
        self.assertEqual(('waiting_review', 'งานรั้ว สวนตัวอย่าง', 1, 'contractor'),
                         (row['current_state'], row['project'], row['new_project'], row['category']))
        self.assertEqual([], self.ctrl.history(row))
        self.assertEqual(0, pipeline.calls)
        payload = self.ctrl.render(tx, **self.actor)['buttons'][0]['callback_data']
        with patch.object(routes, 'serialize_writes', return_value=nullcontext()):
            for _ in range(2):
                result = self.ctrl.handle_callback(payload, **self.actor)
                self.assertEqual('confirmed', result['prompt']['current_state'])
        self.assertEqual(1, pipeline.calls)
        self.assertFalse(self.ctrl.history(dict(row, tenant_id='elsewhere')))
        self.assertFalse(self.ctrl.history(dict(row, telegram_user_id='elsewhere')))
        fields['payer'] = 'นายตัวอย่าง ก***'
        next_id = self.begin(ref='REF-101', **fields)
        second = self.flow.get_transaction(next_id, **self.actor)
        self.assertEqual(('PILOT-01', 'expense', 'waiting_project'),
                         (second['company_id'], second['transaction_type'], second['current_state']))
        self.choose(next_id, 'สร้างจากหมายเหตุ')
        self.assertTrue(self.choose(next_id, 'ไม่จำผู้จ่าย')['ok'])
        self.choose(next_id, 'ยกเลิก')
        self.assertEqual({'PILOT-01'}, routes.remembered_companies(BOOKS, fields, self.ctrl.history(row)))

    def test_memo_proposal_guards_and_payer_conflicts(self):
        note = 'เบิกค่างานรั้ว สวนตัวอย่าง'
        project = 'งานรั้ว สวนตัวอย่าง'
        for invalid in ('ค่าแรง', 'เบิกค่างานรั้ว สวน 500 บาท', 'งานรั้ว สวน และ งานไฟ บ้าน',
                        'งานรั้ว สวน\nโครงการ B', 'งานรั้ว สวน 123456', '=งานรั้ว สวน'):
            self.assertIsNone(routes.memo_project(invalid, {}))
        for state in ('closed', 'archived'):
            self.assertIsNone(routes.memo_project(note, {'p': dict(name=project, state=state)}))
        self.assertEqual(project, routes.memo_project(note, {'p': dict(name=project, state='active')}))
        self.assertIsNone(routes.memo_project(note, {'p': dict(name='งานรั้ว สนนตัวอย่าง', state='active')}))
        fields = dict(payer='นาย ทดสอบ ข***')
        rows = [dict(company_id=c, payer_choice=c, transaction_type='expense',
                     ocr_fields=fields, project=project, category='labor') for c in BOOKS]
        self.assertFalse(routes.suggest(BOOKS, fields, '', rows))
        self.assertFalse(routes.suggest(BOOKS, dict(payer='นาย ทดสอบ ค***'), '', rows[:1]))
        self.assertFalse(routes.remembered_companies(BOOKS, fields, [dict(rows[0], payer_choice='-PILOT-01'), rows[0]]))
        self.assertIsNone(routes.payer_key(dict(payer='Alpha'), BOOKS))
        self.assertIsNone(routes.payer_key(dict(payer='นาย ***'), BOOKS))
        self.assertEqual('income', routes.suggest(BOOKS, dict(fields, payee='Beta'), '', rows[:1])['transaction_type'])

    def test_reply_bound_to_owner_version_and_project(self):
        def ask(ref):
            tx = self.begin(ref=ref)
            self.choose(tx, 'Alpha')
            return tx, self.choose(tx, 'สร้างโครงการใหม่')['prompt']['reply_key']
        a, ka = ask('REF-110')
        self.choose(a, 'กลับ')
        b, kb = ask('REF-111')
        for key, actor in [(ka, self.actor), (kb, dict(self.actor, telegram_user_id='other'))]:
            self.assertFalse(self.ctrl.handle_project_reply(key, 'ชื่อเก่า', **actor)['ok'])
        self.assertTrue(self.ctrl.handle_project_reply(kb, 'สวนจำลอง', **self.actor)['ok'])
        self.assertFalse(self.ctrl.handle_project_reply(kb, 'เปลี่ยนชื่อ', **self.actor)['ok'])
        self.assertEqual('สวนจำลอง', self.flow.get_transaction(b, **self.actor)['project'])
        self.assertFalse(self.flow.get_transaction(a, **self.actor)['project'])

    def test_confirm_order_and_overlapping_remember_buttons(self):
        from tests.integration.test_telegram_transaction_wiring import FakeSavePipeline
        pipeline = FakeSavePipeline(self.flow)
        with patch.object(google, 'ProductionSavePipeline', return_value=pipeline):
            self.ctrl = routes.controller(wiring, google, self.flow, Mock(), [], lambda: None,
                dict(books=BOOKS, owner='owner'), Mock())
        fields = dict(payer='นาย ตัวอย่าง ก***')
        a,b,c = [self.begin('Alpha | โครงการ ถนน A | ค่าแรง', ref=f'REF-12{i}', **fields) for i in range(3)]
        button = next(x['callback_data'] for x in self.ctrl.render(b, **self.actor)['buttons']
                      if 'จำผู้โอน' in x['label'])
        with patch.object(routes, 'serialize_writes', return_value=nullcontext()):
            self.choose(c, 'จำผู้โอน')
            self.choose(c, 'คอนเฟิร์ม')
            self.assertTrue(self.ctrl.handle_callback(button, **self.actor)['ok'])
            self.assertEqual('PILOT-01', self.flow.get_transaction(b, **self.actor)['payer_choice'])
            self.choose(b, 'คอนเฟิร์ม')
            self.choose(a, 'ไม่จำผู้จ่าย')
            self.choose(a, 'คอนเฟิร์ม')
        self.assertEqual(3, pipeline.calls)
        self.assertFalse(routes.remembered_companies(BOOKS, fields, self.ctrl.history(
            self.flow.get_transaction(a, **self.actor))))
        closed = dict(p=dict(name='งานรั้วสวนตัวอย่าง', state='closed'))
        proposal = routes.review_proposal(BOOKS, dict(payer='Alpha', note='โครงการ งานรั้ว สวนตัวอย่าง'),
                                          '', [], catalog=closed)
        self.assertFalse(proposal.get('project'))

    def test_manual_and_change_company(self):
        tx = self.begin()
        self.assertTrue(self.choose(tx,'Alpha')['ok'])
        self.assertTrue(self.choose(tx,'สร้างโครงการ')['ok'])
        self.assertTrue(self.ctrl.handle_manual_message('สะพาน', **self.actor)['ok'])
        self.assertTrue(self.choose(tx,'รายจ่าย')['ok'])
        self.assertTrue(self.choose(tx,'ค่าแรง')['ok'])
        self.assertTrue(self.choose(tx,'แก้ไข')['ok'])
        self.assertTrue(self.choose(tx,'Beta')['ok'])
        self.assertTrue(self.choose(tx,'ส่วนกลาง')['ok'])
        self.assertTrue(self.choose(tx,'รายรับ')['ok'])
        self.assertEqual('waiting_review',self.choose(tx,'รับงวดงาน')['prompt']['current_state'])

    def test_own_account_aliases_only_allow_cancel(self):
        with patch.dict(BOOKS["PILOT-01"], bank_names=["Alpha Ltd"]):
            tx = self.begin("Alpha | โครงการ A | รับงวดงาน",payer="Alpha",payee="Alpha Ltd")
            prompt = self.ctrl.render(tx, **self.actor)
            self.assertIn("รอตรวจ", prompt["text"])
            self.assertEqual([b["label"] for b in prompt["buttons"]], ["ยกเลิก"])
            payload = wiring.encode_callback(tx, prompt["version"], "confirm")
            self.assertFalse(self.ctrl.handle_callback(payload, **self.actor)["ok"])
            self.assertTrue(self.choose(tx,"ยกเลิก")["ok"])

    def test_transfer_only_allows_cancel_and_no_shared_retry(self):
        tx = self.begin(payer='Alpha',payee='Beta')
        prompt = self.ctrl.render(tx, **self.actor)
        self.assertIn('รอตรวจ', prompt['text'])
        self.assertEqual(len(prompt['buttons']), 1)
        drive, sheets = Mock(), Mock()
        with self.assertRaises(google.IncompatibleSchemaError):
            google.ProductionSavePipeline(self.flow, drive, sheets).save(tx, **self.actor)
        self.assertFalse(drive.mock_calls or sheets.mock_calls)
        self.assertTrue(self.choose(tx,'ยกเลิก')['ok'])

    def test_missing_field_and_conflicting_direction(self):
        tx = self.begin('Alpha | โครงการ A | ค่าวัสดุ', amount=None)
        self.assertNotIn('คอนเฟิร์ม', self.ctrl.render(tx, **self.actor)['text'])
        response = self.ctrl.handle_manual_message('1', **self.actor)
        self.assertEqual('waiting_review', response['prompt']['current_state'])
        conflict = self.begin('Alpha | โครงการ A | ค่าวัสดุ', ref='REF-201', payee='Alpha')
        self.assertEqual('waiting_type', self.ctrl.render(conflict, **self.actor)['current_state'])
        self.assertEqual({}, routes.suggest(BOOKS, {'payer':'Alpha','payee':'Beta'}, '', []))

    def test_learn_only_consistent_history(self):
        h = dict(company_id='PILOT-01', project='A', category='labor',
                 transaction_type='expense', ocr_fields={'payee':'Partner'})
        fields = dict(payer='Alpha', payee='Partner')
        self.assertEqual('A', routes.suggest(BOOKS, fields, '', [h,h])['project'])
        self.assertNotIn('project', routes.suggest(BOOKS, fields, '', [h,dict(h,project='B')]))
        self.assertNotIn('project', routes.suggest(BOOKS, dict(fields,payer='Beta'), '', [h,h]))

    def test_atomic_project_and_reuse(self):
        tx = self.begin('Alpha | โครงการ ถนน | ค่าวัสดุ')
        row = self.flow.get_transaction(tx, **self.actor)
        sheets = google.GoogleSheetsAdapter('test',lambda:'synthetic',session=Mock())
        sheets._sheet_id = Mock(return_value=2)
        sheets._request = Mock(return_value=Mock(status_code=200, json=lambda:dict(values=[])))
        batch = ['transaction']
        sheets._include_project(row, batch)
        self.assertEqual(2,len(batch))
        sheets._request.return_value.json=lambda:dict(values=[[row['project_id'],'ถนน','','active']])
        sheets._include_project(row,batch)
        self.assertEqual(2,len(batch))
        with self.assertRaises(google.IncompatibleSchemaError):
            sheets._include_project(dict(row, company_id='PILOT-02'),batch)

    def test_bank_abbreviation_and_one_tap_review(self):
        from unittest.mock import patch
        with patch.dict(BOOKS['PILOT-01'], bank_names=['ALPHAENGIN']):
            tx = self.begin(payer='Alpha Engin.', payee='ผู้รับจำลอง', note='บริจาคเพื่อการศึกษา')
            row = self.flow.get_transaction(tx, **self.actor)
            self.assertEqual(('PILOT-01','expense','ทำบุญ/บริจาค','ส่วนกลาง','waiting_review'),
                tuple(row[k] for k in ('company_id','transaction_type','category','project','current_state')))
            self.assertFalse(row['drive_file_id'])
            prompt = self.ctrl.render(tx, **self.actor)
            self.assertIn('คอนเฟิร์ม', prompt['buttons'][0]['label'])
            self.assertTrue(self.choose(tx,'เปลี่ยนโครงการ')['ok'])
            self.assertTrue(self.choose(tx,'สร้างโครงการ')['ok'])
            result = self.ctrl.handle_manual_message('งานทดสอบ', **self.actor)
            self.assertEqual('waiting_review', result['prompt']['current_state'])
            self.assertIn('ทำบุญ/บริจาค', result['prompt']['text'])
            self.assertFalse(self.ctrl.handle_callback(prompt['buttons'][0]['callback_data'],**self.actor)['ok'])
            self.assertTrue(self.choose(tx,'เปลี่ยนหมวด')['ok'])
            self.assertEqual('waiting_review', self.choose(tx,'ค่าแรง')['prompt']['current_state'])

    def test_receiver_income_and_unknown_category(self):
        tx = self.begin(payee='ห.จ.ก. Beta', payer='Customer')
        row = self.flow.get_transaction(tx,**self.actor)
        self.assertEqual(('PILOT-02','income','other','waiting_review'),
            tuple(row[k] for k in ('company_id','transaction_type','category','current_state')))
        self.assertFalse(row['drive_file_id'])

    def test_evidence_is_scoped_and_conflicts_stay_manual(self):
        books = {'X':dict(name='ตัวอย่าง วิศวกรรม',bank_names=['EXAMPLE ENG']),
                 'Y':dict(name='บริษัททดสอบ (1999)')}
        for payer in ('หจก. ตัวอย่างวิศวกรรม','ห้างหุ้นส่วนจำกัด ตัวอย่าง วิศวกรรม','EXAMPLE-ENG'):
            proposal=routes.review_proposal(books,dict(payer=payer,note='ค่าวัสดุ โครงการ สนาม A'),'',[])
            self.assertEqual(('X','expense','materials','สนาม A'),
                tuple(proposal[k] for k in ('company_id','transaction_type','category','project')))
        for fields in (dict(payer='EXAMPLE'),dict(payee='EXAMPLE ENG',payer='บริษัททดสอบ 1999'),
                       dict(payer='EXAMPLE ENG',payee='EXAMPLE ENG'),dict(payer='EXAMPLE ENG LTD')):
            self.assertEqual({}, routes.review_proposal(books, fields, '', []))
        books['Y']['bank_names']=['EXAMPLE ENG']
        self.assertEqual({}, routes.review_proposal(books,dict(payee='EXAMPLE ENG'),'',[]))

    def test_active_site_alias_and_thai_ocr_hints(self):
        site = "อาคารใหม่ รพ ตัวอย่างเหนือ"
        jobs = Mock()
        jobs.catalog.return_value = {routes.project_id("PILOT-01", site): dict(name=site, state="active")}
        self.ctrl = routes.controller(wiring, google, self.flow, Mock(), [], lambda: None,
            dict(books=BOOKS, owner='owner'), Mock(), jobs=jobs)
        for i, hint in enumerate(("รพ.ตัวอย่างเหนือ", "sw ต้วอย่างเหนือ", "sw ทวอย่างเหนือ", "ตัวอย่างเหนือ", "อาคารใหม่")):
            tx = self.begin(payer="Alpha", note="ค่าแรงช่างไฟ "+hint, ref=f"ALIAS-{i}")
            row = self.flow.get_transaction(tx, **self.actor)
            self.assertEqual((site,"labor","waiting_review",0),
                tuple(row[k] for k in ("project","category","current_state","new_project")))
        for ambiguous in ("รพ ตัวอย่างเหนือ รพ ทดสอบ", "อาคารใหม่ รพ ทดสอบ"):
            self.assertEqual((None, True), routes.project_hint(ambiguous, {site}))
        jobs.catalog.return_value["other"] = dict(name="คลินิก รพ ตัวอย่างเหนือ",state="active")
        for i,hint in enumerate(("รพ ตัวอย่างเหนือ", "รพ ไม่รู้จัก", "รพ ตัวอย่างเหนืออื่น")):
            tx = self.begin(payer="Alpha", note="ค่าแรง "+hint, ref=f"UNSURE-{i}")
            row = self.flow.get_transaction(tx, **self.actor)
            self.assertIsNone(row["project"])
            self.assertEqual(row["current_state"],"waiting_project")

    def test_edit_unresolved_site_rechecks_active_book(self):
        site = "อาคารใหม่ รพ ตัวอย่างเหนือ"
        jobs = Mock()
        jobs.catalog.return_value = {routes.project_id("PILOT-01", site): dict(name=site, state="active")}
        self.ctrl = routes.controller(wiring, google, self.flow, Mock(), [], lambda: None,
            dict(books=BOOKS, owner="owner"), Mock(), jobs=jobs)
        tx = self.begin(payer="Alpha", note="ค่าแรง")
        self.assertEqual("waiting_project", self.ctrl.render(tx, **self.actor)["current_state"])
        self.choose(tx, "แก้หมายเหตุ")
        self.assertTrue(self.choose(tx, "กลับโดยไม่แก้ไข")["ok"])
        self.choose(tx, "แก้หมายเหตุ")
        result = self.ctrl.handle_manual_message("ค่าแรง รพ.ตัวอย่างเหนือ", **self.actor)
        self.assertEqual("waiting_review", result["prompt"]["current_state"])
        self.assertEqual(site, self.flow.get_transaction(tx, **self.actor)["project"])

    def test_note_review_is_scoped_versioned_and_keeps_amount(self):
        tx = self.begin("Alpha | โครงการ สนามใหม่ | ค่าแรง", note="ข้อความคลาดเคลื่อน")
        preview = self.ctrl.render(tx, **self.actor)
        stale = preview["buttons"][0]["callback_data"]
        self.assertIn("ข้อความคลาดเคลื่อน",preview["text"])
        self.assertIn("พิมพ์",self.choose(tx, "แก้หมายเหตุ")["prompt"]["text"])
        self.assertFalse(self.ctrl.handle_callback(stale, **self.actor)["ok"])
        self.assertFalse(self.ctrl.handle_manual_message("=SUM(A1)",**self.actor)["ok"])
        self.assertIsNone(self.ctrl.handle_manual_message("ทดสอบ",**dict(self.actor,telegram_user_id="other")))
        result = self.ctrl.handle_manual_message("ค่าแรงช่างไฟ สนามใหม่",**self.actor)
        self.assertIn("ค่าแรงช่างไฟ สนามใหม่", result["prompt"]["text"])
        self.assertEqual("waiting_review",result["prompt"]["current_state"])
        self.assertEqual("สนามใหม่", self.flow.get_transaction(tx,**self.actor)["project"])
        self.assertIn("100.25",result["prompt"]["text"])
        self.assertFalse(self.ctrl.handle_callback(stale, **self.actor)["ok"])
        self.assertIsNone(self.flow.get_transaction(tx,**self.actor)["drive_file_id"])

    def test_named_project_and_scoped_history(self):
        h = dict(company_id='PILOT-02',project='สะพานตะวัน',transaction_type='expense',
                 category='labor',ocr_fields={'payee':'Vendor'})
        fields = dict(payer='Beta',payee='Vendor',note='ค่าวัสดุ สะพานตะวัน')
        row=routes.review_proposal(BOOKS,fields,'',[h])
        self.assertEqual(('สะพานตะวัน','materials',0),(row['project'],row['category'],row['new_project']))
        row=routes.review_proposal(BOOKS,dict(fields,payer='Alpha'),'', [h,h])
        self.assertEqual(routes.GENERAL,row['project'])
        row=routes.review_proposal(BOOKS,dict(fields,note=''),'', [h,h])
        self.assertEqual(('สะพานตะวัน','labor'),(row['project'],row['category']))

    def test_confirm_feedback_precedes_dashboard_and_replay_is_read_only(self):
        from tests.integration.test_telegram_transaction_wiring import FakeSavePipeline
        pipeline = FakeSavePipeline(self.flow)
        events = []
        def notify(prompt):
            events.append("busy" if prompt == "saving" else prompt["current_state"])
        with patch.object(google, "ProductionSavePipeline", return_value=pipeline):
            self.ctrl = routes.controller(wiring, google, self.flow, Mock(), [], lambda: None,
                dict(books=BOOKS, owner="owner"), lambda: events.append("dashboard"))
        tx = self.begin("Alpha | โครงการ สนามใหม่ | ค่าแรง")
        payload = self.ctrl.render(tx, **self.actor)["buttons"][0]["callback_data"]
        with patch.object(routes, "serialize_writes", return_value=nullcontext()):
            for _ in range(2):
                result = self.ctrl.handle_callback(payload, feedback=notify, **self.actor)
                self.assertEqual("confirmed", result["prompt"]["current_state"])
        self.assertEqual(["busy", "confirmed", "dashboard"], events)
        self.assertEqual(1, pipeline.calls)

    def test_dashboard_recovery_never_repeats_confirm_or_summary(self):
        from tests.integration.test_telegram_transaction_wiring import FakeSavePipeline
        pipeline = FakeSavePipeline(self.flow)
        jobs = Mock()
        pid = routes.project_id("PILOT-01", "สนามใหม่")
        jobs.catalog.return_value = {pid: dict(name="สนามใหม่", state="active")}
        publish = Mock(side_effect=[RuntimeError("transient"), None])
        with patch.object(google, "ProductionSavePipeline", return_value=pipeline):
            self.ctrl = routes.controller(wiring, google, self.flow, Mock(), [], lambda: None,
                dict(books=BOOKS, owner="owner"), publish, jobs=jobs)
        tx = self.begin("Alpha | โครงการ สนามใหม่ | ค่าแรง")
        payload = self.ctrl.render(tx, **self.actor)["buttons"][0]["callback_data"]
        with patch.object(routes, "serialize_writes", return_value=nullcontext()), \
                patch.object(routes.time, "sleep") as pause:
            for _ in range(2):
                result = self.ctrl.handle_callback(payload, **self.actor)
                self.assertEqual("confirmed", result["prompt"]["current_state"])
                self.assertNotIn("ยังไม่อัปเดต", result["prompt"]["text"])
        pause.assert_called_once()
        self.assertEqual(2, publish.call_count)
        jobs.refresh.assert_called_once_with("PILOT-01")
        self.assertEqual(1, pipeline.calls)

    def test_dashboard_persistent_mismatch_still_raises(self):
        publish = Mock(side_effect=ValueError("mismatch"))
        with patch.object(routes.time, "sleep"), self.assertRaises(ValueError):
            routes.publish_confirmed(publish)
        self.assertEqual(2, publish.call_count)

    def test_conflicting_hints_and_revised_auto_selection(self):
        north, south = "อาคารใหม่ รพ ตัวอย่างเหนือ", "อาคารใหม่ รพ ตัวอย่างใต้"
        for text in ("ค่าใช้จ่ายส่วนกลาง รพ.ตัวอย่างใต้", north+"อื่น", "ส่วนกลาง รพ.ตัวอย่างใต้"):
            self.assertEqual((None,True), routes.project_hint(text, {north,south}))
        jobs = Mock()
        jobs.catalog.return_value = {routes.project_id("PILOT-01", n): dict(name=n, state="active")
                                     for n in (north, south, routes.GENERAL)}
        self.ctrl = routes.controller(wiring, google, self.flow, Mock(), [], lambda: None,
            dict(books=BOOKS, owner="owner"), Mock(), jobs=jobs)
        tx = self.begin(payer="Alpha", note="ค่าแรง รพ.ตัวอย่างเหนือ")
        self.choose(tx, "แก้หมายเหตุ")
        revised = self.ctrl.handle_manual_message("ค่าแรง รพ.ตัวอย่างใต้", **self.actor)
        self.assertIn(south, revised["prompt"]["text"])
        self.choose(tx, "เปลี่ยนโครงการ")
        self.choose(tx, north)
        self.choose(tx, "แก้หมายเหตุ")
        self.ctrl.handle_manual_message("ค่าแรงงวดสอง รพ.ตัวอย่างใต้", **self.actor)
        self.assertEqual(north, self.flow.get_transaction(tx, **self.actor)["project"])

    def test_new_project_suggestion_is_rechecked_after_note_edit(self):
        north, south = "อาคารใหม่ รพ ตัวอย่างเหนือ", "คลินิกใหม่ รพ ตัวอย่างใต้"
        self.assertEqual((None,True), routes.project_hint("อาคารใหม่ รพ ตัวอย่างใต้", {north,south}))
        jobs = Mock()
        jobs.catalog.return_value = {routes.project_id("PILOT-01", n): dict(name=n, state="active")
                                     for n in (north, south, routes.GENERAL)}
        self.ctrl = routes.controller(wiring, google, self.flow, Mock(), [], lambda: None,
            dict(books=BOOKS, owner="owner"), Mock(), jobs=jobs)
        tx = self.begin(payer="Alpha", note="ค่าแรง โครงการ: สนามใหม่")
        self.assertTrue(self.flow.get_transaction(tx, **self.actor)["new_project"])
        self.choose(tx, "แก้หมายเหตุ")
        revised = self.ctrl.handle_manual_message("ค่าแรง รพ.ตัวอย่างใต้", **self.actor)
        self.assertIn(south, revised["prompt"]["text"])
        row = self.flow.get_transaction(tx, **self.actor)
        self.assertFalse(row["new_project"])
        self.assertNotIn("suggested_project_id", row["ocr_fields"])
