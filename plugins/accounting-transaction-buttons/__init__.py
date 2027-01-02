"""Patch Hermes Telegram callbacks into the durable Lekza controller."""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
import gc
import hashlib
import importlib.util
import json
import logging
import os
from pathlib import Path
import re
import sys
import threading
import time
import weakref
from zoneinfo import ZoneInfo


_PATCH_ATTR = "_lekza_transaction_buttons_v1"
_TELEGRAM_MODULES = (
    "hermes_plugins.platforms__telegram.adapter",
    "hermes_plugins.telegram_platform.adapter",
    "plugins.platforms.telegram.adapter",
)
# In-place plugin reload retains our verified class registry. A fresh plugin
# module cannot inherit trust from a marker on an adapter it did not patch.
_PATCH_LOCK = globals().get("_PATCH_LOCK") or threading.RLock()
if "_PATCHED" not in globals():
    _PATCHED = weakref.WeakKeyDictionary()
_OBSERVED_ADAPTERS = ()
_WATCH = globals().get("_WATCH")
_CONTROLLER = None
_INGRESS_LEDGER = None
_CONTROLLER_LOCK = threading.Lock()
_SAVING = set()
_MODULE_CACHE = {}
_LOG = logging.getLogger("lekza.accounting_transaction_buttons")
_STARTUP_REBIND_TIMEOUT_SECONDS = 30.0
_MANUAL_PDF_COMMANDS = frozenset({"/report pdf", "รายงานเดือนนี้ pdf"})
_CHAT_MENU = (
    ("📷 ส่งสลิป", "📋 รายการล่าสุด"),
    ("🟢 รายรับเดือนนี้", "🔴 รายจ่ายเดือนนี้"),
    ("🏗 โครงการ", "📊 รายงาน PDF"),
    ("🗓 รายงานย้อนหลัง",),
)
_CHAT_ACTIONS = dict(zip(
    (label for row in _CHAT_MENU for label in row),
    ("slip", "recent", "income", "expense", "projects", "pdf", "history"),
))
_CHAT_ACTIONS["เมนู"] = "menu"


class AdapterCompatibilityError(RuntimeError):
    """The loaded Hermes Telegram adapter cannot be patched safely."""


def _load_runtime_module(name, path):
    cached = _MODULE_CACHE.get(name)
    if cached is not None:
        return cached
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    _MODULE_CACHE[name] = module
    return module


def _live_company():
    return (os.environ.get("LEKZA_RUNTIME_ENV") == "production" and
            ("LEKZA_LIVE_COMPANY" in os.environ or Path("/data/lekza-live").exists()))


def _company_menu():
    return os.environ.get("LEKZA_RUNTIME_ENV") == "staging" or _live_company()


def _controller_from_environment():
    global _CONTROLLER
    if _CONTROLLER is not None:
        return _CONTROLLER
    with _CONTROLLER_LOCK:
        if _CONTROLLER is not None:
            return _CONTROLLER
        bridge = Path(__file__).resolve().parents[1] / "accounting-slip-bridge"
        wiring = _load_runtime_module(
            "lekza_telegram_wiring", bridge / "telegram_wiring.py"
        )
        flow_module = _load_runtime_module(
            "lekza_transaction_flow", bridge / "transaction_flow.py"
        )
        google = _load_runtime_module(
            "lekza_google_adapters", bridge / "google_adapters.py"
        )
        guard = _load_runtime_module(
            "lekza_staging_guard", bridge / "staging_guard.py"
        )
        runtime_mode = guard.validate_runtime_environment()
        if runtime_mode == "staging":
            guard.validate_staging_environment()
        try:
            projects = json.loads(os.environ.get("LEKZA_ACTIVE_PROJECTS_JSON", "[]"))
        except json.JSONDecodeError as exc:
            raise ValueError("LEKZA_ACTIVE_PROJECTS_JSON must be JSON") from exc
        if not isinstance(projects, list) or any(
            not isinstance(item, str) for item in projects
        ):
            raise ValueError("LEKZA_ACTIVE_PROJECTS_JSON must be a JSON string list")
        store = flow_module.SQLiteStateStore.from_environment()
        flow = flow_module.TransactionFlow.from_environment(store, projects=projects)
        token_provider = google.RefreshingTokenProvider.from_environment()
        pipeline = google.ProductionSavePipeline(
            flow,
            google.GoogleDriveAdapter.from_environment(token_provider=token_provider),
            google.GoogleSheetsAdapter.from_environment(token_provider=token_provider),
        )
        controller = wiring.TelegramTransactionController(
            flow,
            pipeline,
            projects=projects,
            prompt_lease_seconds=float(
                os.environ.get("LEKZA_PROMPT_DELIVERY_LEASE_SECONDS", "120")
            ),
        )
        if _live_company() or (runtime_mode == "staging" and any(Path("/data/lekza-staging/state", f).exists()
                for f in ("company-books.json", "mini-dashboard-signing.key"))):
            pilot = _load_runtime_module("lekza_company_pilot", bridge / "company_pilot.py")
            settings = pilot.config(os.environ)
            if not settings:
                raise ValueError("Staging company routing is unavailable")
            sync = _load_runtime_module("lekza_company_sync", bridge / "sync_staging.py")
            job_mod = _load_runtime_module("lekza_jobs", bridge / "project_jobs.py")
            # Load the same configured PDF dependencies as the monthly report,
            # even when the first request after a restart is a project PDF.
            _load_runtime_module("scheduled_reporting", _reporting_scripts_path() / "scheduled_reporting.py")
            def publish():
                sync.sync(settings)
            jobs = job_mod.Jobs(pilot, google, settings, token_provider, store.path, publish)
            controller = pilot.controller(
                wiring, google, flow, pipeline, projects, token_provider, settings,
                publish, jobs=jobs,
            )
        _CONTROLLER = controller
    return _CONTROLLER


def _set_controller_for_tests(controller):
    global _CONTROLLER, _INGRESS_LEDGER
    _CONTROLLER = controller
    desired_path = getattr(
        getattr(getattr(controller, "_flow", None), "_store", None), "path", None
    )
    if (
        _INGRESS_LEDGER is not None and desired_path is not None
        and Path(_INGRESS_LEDGER.path) != Path(desired_path)
    ):
        _INGRESS_LEDGER.close()
        _INGRESS_LEDGER = None


def _ingress_ledger_from_environment():
    global _INGRESS_LEDGER
    environment = dict(os.environ)
    if not environment.get("LEKZA_TRANSACTION_STATE_DB") and _CONTROLLER is not None:
        flow = getattr(_CONTROLLER, "_flow", None)
        store = getattr(flow, "_store", None)
        path = getattr(store, "path", None)
        if path:
            environment["LEKZA_TRANSACTION_STATE_DB"] = str(path)
    desired_path = Path(
        str(environment.get("LEKZA_TRANSACTION_STATE_DB") or "")
    ).expanduser()
    if (
        _INGRESS_LEDGER is not None
        and desired_path.is_absolute()
        and Path(_INGRESS_LEDGER.path) == desired_path.resolve()
    ):
        return _INGRESS_LEDGER
    with _CONTROLLER_LOCK:
        if (
            _INGRESS_LEDGER is not None
            and desired_path.is_absolute()
            and Path(_INGRESS_LEDGER.path) == desired_path.resolve()
        ):
            return _INGRESS_LEDGER
        bridge = Path(__file__).resolve().parents[1] / "accounting-slip-bridge"
        ingress = _load_runtime_module(
            "lekza_ocr_ingress", bridge / "ocr_ingress.py"
        )
        if _INGRESS_LEDGER is not None:
            _INGRESS_LEDGER.close()
        _INGRESS_LEDGER = ingress.OcrIngressLedger.from_environment(environment)
    return _INGRESS_LEDGER


def _validate_staging_actor(chat_id, telegram_user_id):
    bridge = Path(__file__).resolve().parents[1] / "accounting-slip-bridge"
    guard = _load_runtime_module(
        "lekza_staging_guard", bridge / "staging_guard.py"
    )
    runtime_mode = guard.validate_runtime_environment()
    if runtime_mode == "staging":
        guard.validate_staging_actor(str(chat_id), str(telegram_user_id))
    elif _live_company():
        live = _load_runtime_module("lekza_company_pilot", bridge / "company_pilot.py").live_config(os.environ)
        if str(chat_id) != live["owner"] or str(telegram_user_id) != live["owner"]:
            raise PermissionError("Private owner chat required")


def _is_manual_pdf_command(text):
    return " ".join(str(text or "").strip().casefold().split()) in _MANUAL_PDF_COMMANDS


def _configured_telegram_id(value, name, *, allow_negative=False):
    identifier = str(value or "").strip()
    digits = (
        identifier[1:]
        if allow_negative and identifier.startswith("-")
        else identifier
    )
    if (
        not digits
        or not digits.isascii()
        or not digits.isdecimal()
        or int(identifier) == 0
        or str(int(identifier)) != identifier
    ):
        raise ValueError(f"{name} must be a canonical Telegram identifier")
    return identifier


def _validate_report_actor(chat_id, telegram_user_id, environment=None):
    environment = os.environ if environment is None else environment
    configured_chat = _configured_telegram_id(
        environment.get("LEKZA_REPORT_TELEGRAM_CHAT_ID"),
        "LEKZA_REPORT_TELEGRAM_CHAT_ID",
        allow_negative=True,
    )
    raw_users = str(
        environment.get("LEKZA_REPORT_TELEGRAM_USER_IDS") or ""
    ).strip()
    user_items = [item.strip() for item in raw_users.split(",")]
    if not raw_users:
        raise ValueError("LEKZA_REPORT_TELEGRAM_USER_IDS is required")
    if any(not item for item in user_items):
        raise ValueError("LEKZA_REPORT_TELEGRAM_USER_IDS must be valid CSV")
    allowed_users = {
        _configured_telegram_id(item, "LEKZA_REPORT_TELEGRAM_USER_IDS")
        for item in user_items
    }
    if len(allowed_users) != len(user_items):
        raise ValueError(
            "LEKZA_REPORT_TELEGRAM_USER_IDS must not contain duplicates"
        )
    if (
        str(chat_id) != configured_chat
        or str(telegram_user_id) not in allowed_users
    ):
        raise PermissionError("Telegram actor is not authorized for manual reporting")
    _validate_staging_actor(chat_id, telegram_user_id)
    return True


def _reporting_scripts_path():
    return (
        Path(__file__).resolve().parents[2]
        / "skills/accounting/scheduled-project-report/scripts"
    )


@contextmanager
def _manual_report_runner(chat_id, thread_id):
    scripts = _reporting_scripts_path()
    _load_runtime_module("scheduled_reporting", scripts / "scheduled_reporting.py")
    runner_module = _load_runtime_module(
        "lekza_manual_report_runner", scripts / "run_report.py"
    )
    runner, artifacts = runner_module.build_runner(
        os.environ,
        destination_chat_id=str(chat_id),
        destination_thread_id=thread_id,
    )
    try:
        yield runner
    finally:
        artifacts.close()


def _run_manual_pdf_report(chat_id, thread_id, message_id):
    with _manual_report_runner(chat_id, thread_id) as runner:
        return runner.run_current_month_pdf(
            datetime.now(timezone.utc),
            f"telegram-message:{message_id}",
        )


def _menu_keyboard():
    from telegram import ReplyKeyboardMarkup
    return ReplyKeyboardMarkup(
        [list(row) for row in _CHAT_MENU], resize_keyboard=True,
        is_persistent=True, one_time_keyboard=False,
    )


def _menu_summary(action, now):
    """Require the expected company set before displaying any totals."""
    scripts = _reporting_scripts_path()
    query = _load_runtime_module(
        "lekza_menu_queries",
        scripts.parents[1] / "conversational-accounting-agent/scripts/query_accounting.py",
    )
    reporting = _load_runtime_module("scheduled_reporting", scripts / "scheduled_reporting.py")
    projects, rows = query.build_reader().read()
    expected = {"PILOT-01", "PILOT-02"}
    if _live_company():
        company = os.environ.get("LEKZA_LIVE_COMPANY")
        if company not in ("TSK", "TRM") or company != os.environ.get("LEKZA_TENANT_ID"):
            raise ValueError("Company binding unavailable")
        expected = {company}
    if {p.get("company_id") for p in projects} != expected:
        raise ValueError("Company books unavailable")
    label = "Lekza" if _live_company() else "Staging"
    if action == "recent":
        # Validate all displayed periods, including older slips confirmed today.
        history = reporting.ReportingPeriod("recent", date.min, date.max, "recent")
        reporting.aggregate_report("recent", history, projects, rows)
        dated = []
        for index, row in enumerate(rows):
            if row["status"].strip() != "confirmed":
                continue
            day = reporting._transaction_date(row["date"])
            raw = str(row.get("confirmed_at") or "").strip()
            if raw:
                stamp = datetime.fromisoformat(raw.replace("Z", "+00:00"))
                if stamp.utcoffset() is None:
                    raise ValueError("Missing confirmation timezone")
            else:
                # Older imports may only have a slip date.
                stamp = datetime(day.year, day.month, day.day, tzinfo=reporting.BANGKOK)
            dated.append((stamp, index, day, row))
        lines = [f"{label} · รายการที่ยืนยันล่าสุด" if dated else f"{label} · ยังไม่มีรายการที่ยืนยัน"]
        for _, _, day, row in sorted(dated, reverse=True)[:5]:
            kind = "รับ" if row["type"] == "income" else "จ่าย"
            ref = hashlib.sha256(row["transaction_id"].strip().encode()).hexdigest()[:8]
            category = reporting._category_label(row.get("category") or "—")
            lines.append(f"วันที่สลิป {day:%d/%m/%Y} · {row['project']}\n{kind} {reporting._amount(row['amount']):,.2f} บาท"
                         f" · {category} · LK-{ref}")
        return reporting.chunk_telegram_text("\n\n".join(lines), limit=1900)

    period = reporting.current_month_period(now)
    report = reporting.aggregate_report("monthly", period, projects, rows)
    lines = [f"{label} · {period.start:%d/%m/%Y} – {period.end:%d/%m/%Y}"]
    if action in ("income", "expense"):
        label = "รายรับ" if action == "income" else "รายจ่าย"
        lines.append(f"{label}รวม {getattr(report, action):,.2f} บาท")
        for project in report.projects:
            amount = getattr(project, action)
            if amount:
                lines.append(f"{project.project_name}\n{amount:,.2f} บาท")
    elif action == "projects":
        def outcome(item):
            label = "เงินสดสุทธิ"
            margin = f" ({100 * item.net / item.income:,.2f}%)" if item.income else ""
            return f"{label} {item.net:+,.2f} บาท{margin}"
        lines.append("รับหักจ่ายสุทธิเดือนนี้ · " + outcome(report))
        for project in report.projects:
            lines.append(f"{project.project_name}\nรับ {project.income:,.2f} · จ่าย {project.expense:,.2f} · " + outcome(project))
        lines.append("ดูค่างานและผลตามสัญญาใน Dashboard → เลือกชื่อโครงการ")
    else:
        raise ValueError("Unknown shortcut")
    return reporting.chunk_telegram_text("\n\n".join(lines), limit=1900)


def _menu_owner(chat, user):
    _validate_staging_actor(chat, user)
    path = Path(__file__).resolve().parents[1] / "accounting-slip-bridge/company_pilot.py"
    pilot = _load_runtime_module("lekza_company_pilot", path)
    config = pilot.config(os.environ)
    if not config or chat != user or config["owner"] != user:
        raise PermissionError("Private staging chat only")


_MONTHS = ("ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.",
           "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค.")


def _history_keyboard(page, now):
    """Show weeks in the month of their Sunday, including cross-year weeks."""
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup

    today = now.astimezone(ZoneInfo("Asia/Bangkok")).date()
    first = today.replace(day=1)

    def button(label, data):
        return InlineKeyboardButton(label, callback_data="hist:" + data)

    def month_label(day):
        return f"{_MONTHS[day.month - 1]} {day.year + 543}"

    def week_label(end):
        return f"{end - timedelta(days=6):%d/%m} – {end:%d/%m}/{end.year + 543}"

    rows = []
    if page == "start" or re.fullmatch(r"y:[0-9]{4}", page):
        year = today.year if page == "start" else int(page[2:])
        if not 1 <= year <= today.year:
            raise ValueError("Invalid history year")
        if page == "start":
            month = first - timedelta(days=1)
            sunday = today - timedelta(days=today.weekday()+1)
            rows.extend([[button("เดือนก่อน · " + month_label(month), f"m:{month:%Y-%m}")],
                         [button("สัปดาห์ก่อน · " + week_label(sunday), f"w:{sunday}")]])
        navigation = []
        if year > 1:
            navigation.append(button(f"‹ {year+542}", f"y:{year-1:04d}"))
        if year < today.year:
            navigation.append(button(f"{year+544} ›", f"y:{year+1:04d}"))
        if navigation:
            rows.append(navigation)
        count = today.month if year == today.year else 12
        months = [button(_MONTHS[i-1], f"pick:{year:04d}-{i:02d}") for i in range(1, count+1)]
        rows.extend(months[i:i+3] for i in range(0, count, 3))
        title = f"รายงานย้อนหลัง · พ.ศ. {year+543}\nเลือกเดือนเพื่อดูยอดรายเดือนหรือรายสัปดาห์"
    elif re.fullmatch(r"pick:[0-9]{4}-[0-9]{2}", page):
        start = date.fromisoformat(page[5:] + "-01")
        if start > first:
            raise ValueError("Future selection")
        title = f"รายงานย้อนหลัง · {month_label(start)}\nสัปดาห์จัดตามวันอาทิตย์ที่ปิดงวด"
        if start < first:
            rows.append([button("ทั้งเดือน · " + month_label(start), "m:" + page[5:])])
        sunday = start + timedelta(days=6-start.weekday())
        while sunday.month == start.month and sunday < today:
            rows.append([button(week_label(sunday), f"w:{sunday}")])
            sunday += timedelta(days=7)
        if not rows:
            title += "\nยังไม่มีงวดที่ปิดแล้วในเดือนนี้"
        rows.append([button("‹ เลือกเดือนอื่น", "y:" + page[5:9])])
    else:
        raise ValueError("Invalid page")
    return title, InlineKeyboardMarkup(rows)


def _run_history(chat, now, code, callback_id):
    with _manual_report_runner(chat, None) as runner:
        return runner.run_history(now, code, "telegram-callback:" + callback_id)


async def _history_callback(query, page):
    message = getattr(query, "message", None)
    chat = str(getattr(message, "chat_id", ""))
    user = str(getattr(getattr(query, "from_user", None), "id", ""))
    try:
        _menu_owner(chat, user)
        _validate_report_actor(chat, user)
    except Exception:
        return await _answer_callback(query, "เฉพาะเจ้าของบัญชี")
    now = datetime.now(timezone.utc)
    if not page.startswith(("m:", "w:")):
        try:
            text, keyboard = _history_keyboard(page, now)
        except ValueError:
            return await _answer_callback(query, "งวดไม่ถูกต้อง")
        await _answer_callback(query, "เลือกงวดรายงาน")
        return await query.edit_message_text(text=text, reply_markup=keyboard, parse_mode=None)
    callback_id = str(getattr(query, "id", "") or "")
    try:
        scripts = _reporting_scripts_path()
        reporting = _load_runtime_module("scheduled_reporting", scripts / "scheduled_reporting.py")
        reporting.history_period(page, now)
        if not callback_id:
            raise ValueError("Missing request ID")
    except ValueError:
        return await _answer_callback(query, "เลือกได้เฉพาะงวดที่ปิดแล้ว")
    await _answer_callback(query, "กำลังจัดทำรายงานย้อนหลัง")
    try:
        await asyncio.to_thread(_run_history, chat, now, page, callback_id)
    except Exception as exc:
        _LOG.warning("History report unavailable (%s)", type(exc).__name__)
        await message.reply_text("ส่งรายงานย้อนหลังไม่ครบ กรุณาตรวจไฟล์ในแชทก่อนลองอีกครั้ง")


async def _chat_shortcut(message, action, chat, user):
    try:
        _menu_owner(chat, user)
    except Exception:
        _LOG.warning("Staging chat menu unavailable for this actor")
        return
    try:
        if action == "history":
            _validate_report_actor(chat, user)
            text, keyboard = _history_keyboard("start", datetime.now(timezone.utc))
            return await message.reply_text(text, reply_markup=keyboard, parse_mode=None)
        if action == "pdf":
            _validate_report_actor(chat, user)
            if not message.message_id:
                raise ValueError("Missing message ID")
            await asyncio.to_thread(_run_manual_pdf_report, chat, None, str(message.message_id))
            return
        if action == "menu":
            parts = ["เลือกเมนูด้านล่าง หรือกด Dashboard เพื่อดูภาพรวมใน Mini App"]
        elif action == "slip":
            parts = ["กดปุ่มแนบไฟล์แล้วเลือกรูปสลิป ใส่คำบรรยาย เช่น\n"
                     "ชื่อกิจการ | โครงการ ถนน A | ค่าวัสดุ\n"
                     "ตรวจเลขอ้างอิง ยอดเงิน และกิจการก่อนกดยืนยัน"]
        else:
            parts = await asyncio.to_thread(_menu_summary, action, datetime.now(timezone.utc))
        keyboard = _menu_keyboard()
        for part in parts:
            await message.reply_text(part, reply_markup=keyboard, parse_mode=None)
    except Exception:
        _LOG.warning("Staging shortcut failed")
        await message.reply_text("เปิดเมนูนี้ไม่ได้ชั่วคราว กรุณาตรวจแชทก่อนลองอีกครั้ง")


def _validate_adapter_class(adapter_cls):
    missing = [
        name
        for name in ("_handle_callback_query", "_handle_text_message")
        if not callable(getattr(adapter_cls, name, None))
    ]
    if missing:
        raise AdapterCompatibilityError(
            "Incompatible Hermes Telegram adapter; missing callable handler(s): "
            + ", ".join(missing)
        )


def _rows(mod, prompt):
    Button = getattr(mod, "InlineKeyboardButton")
    Markup = getattr(mod, "InlineKeyboardMarkup")
    buttons = [
        Button(item["label"], callback_data=item["callback_data"])
        for item in prompt.get("buttons", [])
    ]
    return Markup([[button] for button in buttons])


async def _answer_callback(query, text):
    """The Telegram progress popup is independent of durable processing."""
    answer = getattr(query, "answer", None)
    if answer is not None:
        try:
            await asyncio.wait_for(answer(text=text), timeout=3)
        except Exception as exc:
            _LOG.warning("Lekza callback acknowledgement unavailable (%s)", type(exc).__name__)


async def _send_confirmation_uncertain_notice(message):
    try:
        await message.reply_text(
            "ยังแสดงผลการยืนยันไม่ได้ กรุณาตรวจ “รายการล่าสุด” ก่อน อย่าส่งสลิปซ้ำ",
            parse_mode=None,
        )
    except Exception as exc:
        _LOG.warning("Lekza callback notice unavailable (%s)", type(exc).__name__)


_PROJECT_REPLY = "พิมพ์ชื่อโครงการในช่องตอบกลับแล้วกดส่ง"


async def _show_prompt(mod, query, prompt):
    text = str(prompt.get("text") or "Lekza")
    markup = _rows(mod, prompt)
    edit = getattr(query, "edit_message_text", None)
    if edit is not None:
        await edit(text=text, reply_markup=markup)
    if prompt.get("ask_project_name"):
        # An inline edit alone doesn't open the mobile keyboard. Keep the
        # original buttons available even when the client can't start a reply.
        try:
            from telegram import ForceReply
            await query.message.reply_text(
                f"{_PROJECT_REPLY}\nร่าง {prompt['reply_key']}",
                reply_markup=ForceReply(input_field_placeholder="ชื่อโครงการใหม่"),
                parse_mode=None,
            )
        except Exception:
            _LOG.warning("Project reply keyboard unavailable")


async def _company_save(mod, controller, query, data, actor):
    """Keep Telegram I/O off the save worker, including during dashboard sync."""
    loop = asyncio.get_running_loop()
    events = asyncio.Queue()
    done = object()

    def notify(event):
        loop.call_soon_threadsafe(events.put_nowait, event)

    def save():
        try:
            return controller.handle_callback(data, feedback=notify, **actor)
        finally:
            notify(done)

    worker = asyncio.create_task(asyncio.to_thread(save))
    delivered = None
    busy = False
    try:
        while (event := await events.get()) is not done:
            try:
                if event == "saving":
                    # Keep the original callback for crash recovery. Concurrent taps
                    # are acknowledged without re-entering the controller.
                    markup = mod.InlineKeyboardMarkup([[mod.InlineKeyboardButton(
                        "⏳ กำลังบันทึก กรุณารอสักครู่", callback_data=data)]])
                    busy = True
                    await asyncio.wait_for(query.edit_message_reply_markup(reply_markup=markup), 2)
                elif event.get("current_state") == "confirmed":
                    await asyncio.wait_for(_show_prompt(mod, query, event), 4)
                    delivered = event
            except Exception as exc:
                _LOG.warning("Telegram progress unavailable (%s)", type(exc).__name__)
        result = await worker
        if delivered and result.get("prompt") == delivered:
            return None
        if result.get("prompt"):
            busy = False
        return result
    finally:
        if busy and not delivered:
            try:
                await asyncio.wait_for(query.edit_message_reply_markup(
                    reply_markup=query.message.reply_markup), 2)
            except Exception:
                _LOG.warning("Unable to restore Telegram buttons")


async def _recover_prompts(adapter, message, chat, user):
    """Retry the notification only. Never call OCR, transitions or the save pipeline."""
    try:
        if not _company_menu():
            return
        _menu_owner(chat, user)
        expected = os.environ["TELEGRAM_BOT_TOKEN"].split(":", 1)[0]
        if str(adapter._bot.id) != expected:
            return
        _validate_bindings(adapter)
    except Exception as exc:
        _LOG.warning("Lekza recovery unavailable: %s", type(exc).__name__)
        return
    try:
        actor = dict(platform="telegram", chat_id=chat, telegram_user_id=user)
        controller = _controller_from_environment()
        tenant = os.environ.get("LEKZA_TENANT_ID") or chat
        pending = await asyncio.to_thread(controller.undelivered_prompts, tenant, **actor)
        delivered = False
        for tid in pending:
            claim = await asyncio.to_thread(controller.acquire_initial_prompt_delivery, tid, **actor)
            if claim is not None:
                await _deliver_initial_prompt(controller, adapter, {"transaction_id": tid}, actor, claim)
                delivered = True
        if not pending:
            await message.reply_text("ไม่มีการ์ดค้างส่ง โปรดตรวจการ์ดเดิมและรายการล่าสุดก่อนส่งสลิปอีกครั้ง")
        elif not delivered:
            await message.reply_text("กำลังส่งการ์ด กรุณารอสักครู่แล้วตรวจแชทเดิม อย่าส่งรูปซ้ำ")
    except PermissionError:
        return
    except Exception as exc:
        _LOG.error("Lekza prompt recovery failed: %s", type(exc).__name__)
        await message.reply_text("ยังเรียกการ์ดไม่ได้ กรุณาแจ้งผู้ดูแลและอย่าส่งสลิปซ้ำ")


def _patch_module(mod_name, *, strict=False):
    with _PATCH_LOCK:
        return _patch_module_locked(mod_name, strict=strict)


def _patch_module_locked(mod_name, *, strict):
    mod = sys.modules.get(mod_name)
    if mod is None:
        if strict:
            raise AdapterCompatibilityError(
                f"Hermes Telegram adapter module is not loaded: {mod_name}"
            )
        return False
    adapter_cls = getattr(mod, "TelegramAdapter", None)
    if adapter_cls is None:
        if strict:
            raise AdapterCompatibilityError(
                f"Hermes Telegram adapter module has no TelegramAdapter: {mod_name}"
            )
        return False
    _validate_adapter_class(adapter_cls)
    if vars(adapter_cls).get(_PATCH_ATTR, False):
        if adapter_cls not in _PATCHED:
            raise AdapterCompatibilityError("Unverified Telegram patch. Restart gateway")
        return True
    original_callback = getattr(adapter_cls, "_handle_callback_query", None)
    original_text = getattr(adapter_cls, "_handle_text_message", None)
    original_command = getattr(adapter_cls, "_handle_command", None)

    async def job_command(message, raw):
        chat = str(getattr(message, "chat_id", ""))
        user = str(getattr(getattr(message, "from_user", None), "id", ""))
        try:
            _menu_owner(chat, user)
        except Exception:
            return
        try:
            result = await asyncio.to_thread(_controller_from_environment().job_service.command, raw, user)
        except Exception as exc:
            return await message.reply_text(str(exc) if type(exc).__name__ == "Reject"
                                            else "เปิดโครงการไม่ได้ กรุณาตรวจคำสั่งหรือเปิด Dashboard ใหม่")
        if isinstance(result, bytes):
            return await message.reply_document(document=result, filename="LekzaWorks-project.pdf")
        return await message.reply_text(result["text"], reply_markup=_rows(mod, result)
                                        if result.get("buttons") else None, parse_mode=None)

    async def handle_command(self, update, context, _original=original_command):
        message = getattr(update, "message", None) or getattr(update, "effective_message", None)
        raw = (getattr(message, "text", None) or "").strip()
        command = raw.lower()
        chat = str(getattr(message, "chat_id", None) or "")
        user = str(getattr(getattr(message, "from_user", None), "id", None) or "")
        if _company_menu() and command == "/recover":
            return await _recover_prompts(self, message, chat, user)
        live = _live_company()
        menu = _company_menu() and (command in ("/start", "/menu") or
                (not live and command == "/start@lekza_hermes_staging_bot"))
        if live or menu:
            try:
                _menu_owner(chat, user)
            except Exception:
                if live:
                    return
                return await _original(self, update, context)
        if _company_menu() and (raw == "/job" or raw.startswith(("/job ", "/start job_"))):
            return await job_command(message, raw)
        if menu:
            return await _chat_shortcut(message, "menu", chat, user)
        return await _original(self, update, context)

    async def handle_callback(self, update, context, _original=original_callback):
        query = getattr(update, "callback_query", None)
        data = str(getattr(query, "data", "") or "")
        if data.startswith("hist:") and _company_menu():
            return await _history_callback(query, data[5:])
        if data.startswith("job:") and _company_menu():
            chat = str(getattr(getattr(query, "message", None), "chat_id", ""))
            user = str(getattr(getattr(query, "from_user", None), "id", ""))
            try:
                _menu_owner(chat, user)
            except Exception:
                return await query.answer(text="เฉพาะเจ้าของบัญชี")
            await query.answer(text="กำลังตรวจสอบ")
            try:
                result = await asyncio.to_thread(_controller_from_environment().job_service.confirm, data, user)
            except Exception as exc:
                return await query.message.reply_text(str(exc) if type(exc).__name__ == "Reject"
                    else "ยังยืนยันผลไม่ได้ กรุณาตรวจ Dashboard ก่อนทำซ้ำ")
            return await query.edit_message_text(text=result, parse_mode=None)
        if not data.startswith("lk:"):
            if _live_company():
                try:
                    _menu_owner(str(getattr(getattr(query, "message", None), "chat_id", "")),
                                str(getattr(getattr(query, "from_user", None), "id", "")))
                except Exception:
                    return
            return await _original(self, update, context)
        long_running = data.rsplit(":", 1)[-1] in {"cf", "rt"}
        message = getattr(query, "message", None)
        chat_id = str(getattr(message, "chat_id", ""))
        user_id = str(getattr(getattr(query, "from_user", None), "id", ""))
        try:
            _validate_staging_actor(chat_id, user_id)
        except Exception:
            await _answer_callback(query, "ไม่สามารถดำเนินการได้")
            return
        try:
            controller = _controller_from_environment()
        except Exception:
            return await _answer_callback(query, "ยังเปิดระบบไม่ได้ กรุณาลองอีกครั้ง")
        company_save = long_running and getattr(controller, "company_pilot", False) is True
        key = (chat_id, user_id, data.split(":")[1])
        if company_save:
            with _PATCH_LOCK:
                duplicate = key in _SAVING
                _SAVING.add(key)
            if duplicate:
                return await _answer_callback(query, "กำลังบันทึก กรุณารอสักครู่")
        result = None
        try:
            if long_running:
                _LOG.info("Lekza confirm/retry received")
                await _answer_callback(query, "กำลังบันทึก กรุณารอสักครู่" if company_save else "กำลังตรวจสอบ")
            actor = dict(platform="telegram", chat_id=chat_id, telegram_user_id=user_id)
            if company_save:
                result = await _company_save(mod, controller, query, data, actor)
                if result is None:  # Receipt already displayed before the dashboard refresh.
                    return
            else:
                result = await asyncio.to_thread(controller.handle_callback, data, **actor)
            if long_running:
                _LOG.info("Lekza confirm/retry controller returned ok=%s prompt=%s",
                          bool(result.get("ok")), bool(result.get("prompt")))
            else:
                await _answer_callback(query, "สำเร็จ" if result.get("ok") else "ไม่สามารถดำเนินการได้")
            if result.get("error_code") == "correction_pending":
                # Reply separately so the original confirm/retry buttons survive recovery.
                return await message.reply_text(result["message"], parse_mode=None)
            if result.get("prompt"):
                await _show_prompt(mod, query, result["prompt"])
            elif long_running and result.get("error_code") not in {
                "unauthorized", "not_found", "malformed_callback",
            }:
                await _send_confirmation_uncertain_notice(message)
        except Exception as exc:
            # A confirmed receipt is authoritative even if editing the Telegram card fails.
            if (long_running and result and result.get("ok") is True
                    and (result.get("prompt") or {}).get("current_state") == "confirmed"):
                if (type(exc).__name__ == "BadRequest"
                        and str(exc).lower().startswith("message is not modified")):
                    return
                _LOG.warning("Lekza saved receipt display failed (%s)", type(exc).__name__)
                try:
                    await message.reply_text(
                        "บันทึกแล้ว แต่ปรับการ์ดเดิมไม่ได้ ตรวจได้ที่ “รายการล่าสุด” ไม่ต้องส่งสลิปซ้ำ",
                        parse_mode=None,
                    )
                except Exception as notice_error:
                    _LOG.warning("Lekza receipt notice unavailable (%s)", type(notice_error).__name__)
                return
            if company_save and result and (result.get("prompt") or {}).get("current_state") == "failed":
                # The original confirm token is stale. Deliver the versioned retry separately.
                prompt = result["prompt"]
                try:
                    return await message.reply_text(text=prompt["text"], reply_markup=_rows(mod, prompt),
                                                    parse_mode=None)
                except Exception:
                    _LOG.warning("Could not deliver retry buttons")
            _LOG.error("Lekza callback processing or display failed (%s)", type(exc).__name__)
            if long_running:
                await _send_confirmation_uncertain_notice(message)
            elif result is None:
                await _answer_callback(query, "ไม่สามารถดำเนินการได้")
        finally:
            if company_save:
                with _PATCH_LOCK:
                    _SAVING.discard(key)

    async def handle_text(self, update, context, _original=original_text):
        message = getattr(update, "message", None)
        if message is None:
            message = getattr(update, "effective_message", None)
        text = getattr(message, "text", None)
        chat_id_value = getattr(message, "chat_id", None)
        if chat_id_value is None:
            chat_id_value = getattr(
                getattr(update, "effective_chat", None), "id", None
            )
        from_user = getattr(message, "from_user", None)
        if from_user is None:
            from_user = getattr(update, "effective_user", None)
        user_id_value = getattr(from_user, "id", None)
        live = _live_company()
        if live:
            try:
                _menu_owner(str(chat_id_value or ""), str(user_id_value or ""))
            except Exception:
                return
        message_id_value = getattr(message, "message_id", None)
        if message_id_value is None:
            message_id_value = getattr(update, "update_id", None)
        _LOG.info("Lekza text handler entered")
        _LOG.info(
            "Lekza text extraction message_present=%s chat_present=%s "
            "user_present=%s text_present=%s",
            message is not None,
            chat_id_value is not None,
            user_id_value is not None,
            bool(text),
        )
        if text:
            if _company_menu() and text.strip().lower() == "/recover":
                return await _recover_prompts(self, message, str(chat_id_value), str(user_id_value))
            if _company_menu() and (text == "/job" or text.startswith(("/job ", "/start job_"))):
                return await job_command(message, text)
            if _company_menu() and text in _CHAT_ACTIONS:
                return await _chat_shortcut(
                    message, _CHAT_ACTIONS[text], str(chat_id_value or ""), str(user_id_value or "")
                )
            if _is_manual_pdf_command(text):
                reply = getattr(message, "reply_text", None)
                try:
                    chat_id = str(chat_id_value or "")
                    user_id = str(user_id_value or "")
                    _validate_report_actor(chat_id, user_id)
                    if message_id_value in (None, ""):
                        raise ValueError("Telegram manual report requires a message identity")
                    await asyncio.to_thread(
                        _run_manual_pdf_report,
                        chat_id,
                        getattr(message, "message_thread_id", None),
                        str(message_id_value),
                    )
                except PermissionError:
                    if reply is not None:
                        await reply("ไม่มีสิทธิ์ขอรายงานนี้")
                except Exception as exc:
                    error_type = type(exc).__name__
                    if not error_type.isidentifier():
                        error_type = "Exception"
                    _LOG.warning(
                        "Lekza manual PDF report failed error_type=%s",
                        error_type[:80],
                    )
                    if reply is not None:
                        await reply("ไม่สามารถสร้างรายงาน PDF ได้ กรุณาลองใหม่")
                return
            try:
                chat_id = str(chat_id_value or "")
                user_id = str(user_id_value or "")
                if not live:
                    _validate_staging_actor(chat_id, user_id)
                controller = _controller_from_environment()
                actor = dict(platform="telegram", chat_id=chat_id, telegram_user_id=user_id)
                quoted = getattr(getattr(message, "reply_to_message", None), "text", None)
                if isinstance(quoted, str) and quoted.startswith(_PROJECT_REPLY):
                    match = re.fullmatch(_PROJECT_REPLY + r"\nร่าง ([a-f0-9]{12})", quoted)
                    if not match or getattr(controller, "company_pilot", False) is not True:
                        return await message.reply_text("กรุณาเปิดรายการที่ต้องการอีกครั้ง")
                    result = await asyncio.to_thread(controller.handle_project_reply, match[1], text, **actor)
                else:
                    result = await asyncio.to_thread(controller.handle_manual_message, text, **actor)
                _LOG.info(
                    "Lekza manual result present=%s ok=%s prompt_present=%s "
                    "error_code=%s diagnostic_stage=%s diagnostic_reason=%s",
                    result is not None,
                    bool(result and result.get("ok")),
                    bool(result and result.get("prompt")),
                    result.get("error_code") if result else None,
                    result.get("diagnostic_stage") if result else None,
                    result.get("diagnostic_reason") if result else None,
                )
                if result is not None:
                    response = result.get("prompt") or {
                        "text": result.get("message") or "ไม่สามารถรับข้อมูลนี้ได้ กรุณาลองใหม่",
                        "buttons": [],
                    }
                    reply = getattr(message, "reply_text", None)
                    if reply is not None:
                        await reply(
                            response["text"],
                            reply_markup=_rows(mod, response),
                        )
                    _LOG.info("Lekza text fallback original=false")
                    return
            except Exception as exc:
                if live:
                    _LOG.warning("Live accounting handler stopped before fallback")
                    return
                error_type = type(exc).__name__
                if not error_type.isidentifier():
                    error_type = "Exception"
                _LOG.warning(
                    "Lekza text handler failed error_type=%s fallback=true",
                    error_type[:80],
                )
        _LOG.info("Lekza text fallback original=true")
        return await _original(self, update, context)

    async def send_lekza_transaction_prompt(
        self, chat_id, transaction_id, telegram_user_id, thread_id=None
    ):
        prompt = await asyncio.to_thread(
            _controller_from_environment().render,
            transaction_id,
            platform="telegram",
            chat_id=str(chat_id),
            telegram_user_id=str(telegram_user_id),
        )
        thread_kwargs = (
            {"message_thread_id": int(thread_id)} if thread_id is not None else {}
        )
        return await self._bot.send_message(
            chat_id=int(chat_id),
            text=prompt["text"],
            reply_markup=_rows(mod, prompt),
            **thread_kwargs,
        )

    setattr(adapter_cls, "_handle_callback_query", handle_callback)
    setattr(adapter_cls, "_handle_text_message", handle_text)
    if callable(original_command) and _company_menu():
        setattr(adapter_cls, "_handle_command", handle_command)
    setattr(adapter_cls, "send_lekza_transaction_prompt", send_lekza_transaction_prompt)
    setattr(adapter_cls, _PATCH_ATTR, True)
    methods = {
        "_handle_text_message": handle_text,
        "_handle_callback_query": handle_callback,
        "send_lekza_transaction_prompt": send_lekza_transaction_prompt,
    }
    if vars(adapter_cls).get("_handle_command") is handle_command:
        methods["_handle_command"] = handle_command
    _PATCHED[adapter_cls] = methods
    return True


def _patch_loaded_adapter():
    patched = False
    for name in _TELEGRAM_MODULES:
        try:
            patched = _patch_module(name) or patched
        except AdapterCompatibilityError as exc:
            _LOG.error("Lekza Telegram callback patch disabled: %s", exc)
    return patched


def _known_adapter_classes():
    with _PATCH_LOCK:
        return {cls for cls in _PATCHED if cls.__module__ in _TELEGRAM_MODULES}


def _validate_bindings(adapter):
    """Only accept the exact handlers installed by this plugin on this instance."""
    with _PATCH_LOCK:
        expected = _PATCHED.get(type(adapter))
        if not expected:
            raise AdapterCompatibilityError("Unregistered Telegram adapter")
        for name, fn in expected.items():
            bound = getattr(adapter, name, None)
            if (getattr(bound, "__self__", None) is not adapter
                    or getattr(bound, "__func__", None) is not fn):
                raise AdapterCompatibilityError("Unexpected Telegram method binding")


def _rebind_loaded_adapter_instances():
    """Repair callbacks captured before this plugin patched the adapter class."""
    rebound = {"text": 0, "callback": 0}
    adapter_classes = _known_adapter_classes()
    if not adapter_classes:
        return rebound
    for candidate in gc.get_objects():
        if type(candidate) not in adapter_classes:
            continue
        try:
            _validate_bindings(candidate)
            counts = _rebind_registered_handlers(candidate)
        except AdapterCompatibilityError:
            _LOG.error("Lekza ignored incompatible Telegram handler")
            continue
        rebound["text"] += counts["text"]
        rebound["callback"] += counts["callback"]
    return rebound


def _registered_handler_counts():
    """Count handlers already bound to the currently patched methods."""
    counts = {"text": 0, "callback": 0}
    adapter_classes = _known_adapter_classes()
    for candidate in gc.get_objects():
        if type(candidate) not in adapter_classes:
            continue
        handlers = getattr(getattr(candidate, "_app", None), "handlers", None)
        if not isinstance(handlers, dict):
            continue
        try:
            _validate_bindings(candidate)
        except AdapterCompatibilityError:
            continue
        expected = {
            candidate._handle_text_message.__func__: "text",
            candidate._handle_callback_query.__func__: "callback",
        }
        for group in handlers.values():
            for handler in group:
                callback = getattr(handler, "callback", None)
                # Managed Hermes wraps PTB callbacks during update admission.
                # Inspect only the immediate target. Never replace the wrapper
                # or bypass its update-claim and retry handling.
                if getattr(callback, "_telegram_admitted", False) is True:
                    callback = getattr(callback, "__wrapped__", None)
                if getattr(callback, "__self__", None) is not candidate:
                    continue
                kind = expected.get(getattr(callback, "__func__", None))
                if kind is not None:
                    counts[kind] += 1
    return counts


def _repair_reloaded_adapters():
    """Only scan existing instances when the managed adapter classes change."""
    global _OBSERVED_ADAPTERS
    with _PATCH_LOCK:
        current = tuple(getattr(sys.modules.get(name), "TelegramAdapter", None)
                        for name in _TELEGRAM_MODULES)
        if current == _OBSERVED_ADAPTERS:
            return
        _patch_loaded_adapter()
        _rebind_loaded_adapter_instances()
        _OBSERVED_ADAPTERS = current


def _watch_for_registered_handlers():
    deadline = time.monotonic() + _STARTUP_REBIND_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        _patch_loaded_adapter()
        _rebind_loaded_adapter_instances()
        counts = _registered_handler_counts()
        if counts["text"] and counts["callback"]:
            _LOG.info(
                "Lekza Telegram startup handler ready text=%s callback=%s",
                counts["text"],
                counts["callback"],
            )
            break
        time.sleep(0.1)
    else:
        _LOG.error("Lekza Telegram startup handler rebind timed out")
    owner = sys.modules.get(__name__)
    while owner and sys.modules.get("lekza_accounting_transaction_buttons") is owner:
        time.sleep(2)
        if sys.modules.get("lekza_accounting_transaction_buttons") is not owner:
            break
        try:
            _repair_reloaded_adapters()
        except Exception as exc:
            _LOG.error("Lekza Telegram reload check failed: %s", type(exc).__name__)


def _start_registered_handler_watch():
    global _WATCH
    if _WATCH is not None and _WATCH.is_alive():
        return _WATCH
    thread = threading.Thread(
        target=_watch_for_registered_handlers,
        name="lekza-telegram-handler-rebind",
        daemon=True,
    )
    _WATCH = thread
    thread.start()
    return thread


def _rebind_registered_handlers(adapter):
    """Point already-registered PTB handlers at the patched adapter methods."""
    app = getattr(adapter, "_app", None)
    handlers = getattr(app, "handlers", None)
    if not isinstance(handlers, dict):
        return {"text": 0, "callback": 0}

    rebound = {"text": 0, "callback": 0}
    replacements = {
        "_handle_text_message": ("text", adapter._handle_text_message),
        "_handle_callback_query": ("callback", adapter._handle_callback_query),
    }
    if (_company_menu()
            and callable(getattr(adapter, "_handle_command", None))):
        replacements["_handle_command"] = ("command", adapter._handle_command)
    for group in handlers.values():
        for handler in group:
            callback = getattr(handler, "callback", None)
            if getattr(callback, "__self__", None) is not adapter:
                continue
            function = getattr(callback, "__func__", callback)
            replacement = replacements.get(getattr(function, "__name__", ""))
            if replacement is None:
                continue
            kind, patched_callback = replacement
            try:
                handler.callback = patched_callback
            except Exception as exc:
                raise AdapterCompatibilityError(
                    f"Hermes Telegram registered {kind} handler cannot be rebound"
                ) from exc
            if kind in rebound:
                rebound[kind] += 1
    _LOG.info(
        "Lekza Telegram registered handler rebind text=%s callback=%s",
        rebound["text"],
        rebound["callback"],
    )
    return rebound


def _telegram_adapter(gateway):
    adapters = getattr(gateway, "adapters", {}) or {}
    for key, adapter in adapters.items():
        platform = getattr(key, "value", key)
        if str(platform).lower() == "telegram":
            cls = type(adapter)
            with _PATCH_LOCK:
                module = sys.modules.get(cls.__module__)
                if getattr(module, "TelegramAdapter", None) is cls:
                    _patch_module(cls.__module__, strict=True)
                elif cls.__module__ not in _TELEGRAM_MODULES or cls not in _PATCHED:
                    raise AdapterCompatibilityError(
                        "Loaded Telegram adapter class cannot be resolved to its module"
                    )
                _validate_bindings(adapter)
            _rebind_registered_handlers(adapter)
            return adapter
    raise AdapterCompatibilityError("Gateway has no loaded Telegram adapter")


def _session_id(event, session_store):
    source = getattr(event, "source", None)
    if session_store is not None:
        get_or_create = getattr(session_store, "get_or_create_session", None)
        if callable(get_or_create):
            entry = get_or_create(source)
            value = getattr(entry, "session_id", None)
            if value:
                return str(value)
    message_id = str(getattr(event, "message_id", "") or "")
    if not message_id:
        raise ValueError("Telegram OCR handoff requires message_id or session store")
    return "telegram-message:" + message_id


def _ocr_ingress_identity(event, gateway):
    source = getattr(event, "source", None)
    if source is None:
        raise ValueError("Telegram OCR ingress requires event.source")
    platform = getattr(source, "platform", None)
    if hasattr(platform, "value"):
        platform = platform.value
    chat_id = str(getattr(source, "chat_id", "") or "")
    telegram_user_id = str(getattr(source, "user_id", "") or "")
    message_id = str(getattr(event, "message_id", "") or "")
    if not chat_id or not telegram_user_id or not message_id:
        raise ValueError("Telegram OCR ingress requires chat, user, and message identity")
    bot_id = ""
    for key, adapter in (getattr(gateway, "adapters", {}) or {}).items():
        adapter_platform = getattr(key, "value", key)
        if str(adapter_platform).lower() == "telegram":
            bot_id = str(getattr(getattr(adapter, "_bot", None), "id", "") or "")
            break
    tenant_id = str(os.environ.get("LEKZA_TENANT_ID") or chat_id)
    payload = {
        "tenant_id": tenant_id,
        "platform": str(platform),
        "bot_id": bot_id,
        "chat_id": chat_id,
        "telegram_user_id": telegram_user_id,
        "message_id": message_id,
    }
    message_identity = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return tenant_id, message_identity


def lookup_ocr_ingress(event, gateway):
    tenant_id, message_identity = _ocr_ingress_identity(event, gateway)
    return _ingress_ledger_from_environment().lookup_message(
        tenant_id=tenant_id, message_identity=message_identity
    )


def obtain_ocr_ingress(
    event, gateway, *, source_image_path, ocr_reader
):
    tenant_id, message_identity = _ocr_ingress_identity(event, gateway)
    return _ingress_ledger_from_environment().obtain(
        tenant_id=tenant_id,
        message_identity=message_identity,
        source_image_path=source_image_path,
        ocr_reader=ocr_reader,
    )


def find_ocr_duplicate_candidates(outcome):
    return _ingress_ledger_from_environment().find_candidates(outcome)


def persist_ocr_ingress_result(outcome):
    return _ingress_ledger_from_environment().persist_result(outcome)


def complete_ocr_ingress(outcome, transaction_id):
    return _ingress_ledger_from_environment().complete(
        outcome, transaction_id=transaction_id
    )


async def _deliver_initial_prompt(controller, adapter, record, actor, claim):
    try:
        message = await adapter.send_lekza_transaction_prompt(
            actor["chat_id"],
            record["transaction_id"],
            actor["telegram_user_id"],
            record.get("thread_id"),
        )
        message_id = getattr(message, "message_id", None)
        controller.complete_initial_prompt(claim, message_id=message_id, **actor)
    finally:
        if claim.active:
            controller.release_initial_prompt_delivery(claim)


def _log_delivery_result(task):
    if task.cancelled():
        _LOG.warning("Lekza initial prompt task cancelled")
        return
    try:
        task.result()
    except Exception as exc:
        _LOG.error("Lekza initial Telegram prompt delivery failed: %s", type(exc).__name__)


def handoff_ocr_result(
    event, gateway, session_store, *, source_image_path, ocr_result
):
    """Durably create/recover an OCR transaction and claim its first prompt."""
    source = getattr(event, "source", None)
    if source is None:
        raise ValueError("Telegram OCR handoff requires event.source")
    platform = getattr(source, "platform", None)
    if hasattr(platform, "value"):
        platform = platform.value
    actor = {
        "platform": str(platform),
        "chat_id": str(getattr(source, "chat_id", "") or ""),
        "telegram_user_id": str(getattr(source, "user_id", "") or ""),
    }
    if not actor["chat_id"] or not actor["telegram_user_id"]:
        raise ValueError("Telegram OCR handoff requires chat and user identity")
    _validate_staging_actor(actor["chat_id"], actor["telegram_user_id"])
    if _live_company():
        expected = os.environ["TELEGRAM_BOT_TOKEN"].split(":", 1)[0]
        bot_ids = [
            str(getattr(getattr(adapter, "_bot", None), "id", ""))
            for key, adapter in gateway.adapters.items()
            if str(getattr(key, "value", key)).lower() == "telegram"
        ]
        if actor["platform"] != "telegram" or bot_ids != [expected]:
            raise PermissionError("Private company bot required")
    tenant_id = str(os.environ.get("LEKZA_TENANT_ID") or actor["chat_id"])
    controller = _controller_from_environment()
    caption = str(getattr(event, "text", "") or getattr(event, "caption", "") or "")
    record = controller.begin_from_ocr(
        **({"caption": caption[:512]} if getattr(controller, "company_pilot", False) else {}),
        tenant_id=tenant_id,
        chat_id=actor["chat_id"],
        thread_id=getattr(source, "thread_id", None),
        session_id=_session_id(event, session_store),
        handoff_id=str(getattr(event, "message_id", "") or ""),
        telegram_user_id=actor["telegram_user_id"],
        source_image_path=source_image_path,
        ocr_result=ocr_result,
    )
    _LOG.info(
        "Lekza OCR handoff transaction_id=%s", record["transaction_id"]
    )
    try:
        adapter = _telegram_adapter(gateway)
    except AdapterCompatibilityError:
        _LOG.error("Lekza adapter unavailable, first prompt pending")
        return {"transaction": record, "prompt_invoked": False, "task": None,
                "delivery_pending": True}
    claim = controller.acquire_initial_prompt_delivery(
        record["transaction_id"], **actor
    )
    if claim is None:
        return {"transaction": record, "prompt_invoked": False, "task": None}
    delivery = _deliver_initial_prompt(controller, adapter, record, actor, claim)
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        try:
            asyncio.run(delivery)
        except Exception as exc:
            _LOG.error("Lekza initial Telegram prompt delivery failed: %s", type(exc).__name__)
            return {"transaction": record, "prompt_invoked": True, "task": None,
                    "delivery_pending": True}
        task = None
    else:
        task = loop.create_task(delivery)
        task.add_done_callback(_log_delivery_result)
    return {"transaction": record, "prompt_invoked": True, "task": task}


def register(ctx):
    sys.modules["lekza_accounting_transaction_buttons"] = sys.modules[__name__]
    def pre_gateway_dispatch(event, **kwargs):
        del kwargs
        source = getattr(event, "source", None)
        platform = getattr(source, "platform", None)
        if hasattr(platform, "value"):
            platform = platform.value
        if str(platform or "").lower() == "telegram":
            _repair_reloaded_adapters()
        return None

    ctx.register_hook("pre_gateway_dispatch", pre_gateway_dispatch)
    _patch_loaded_adapter()
    _rebind_loaded_adapter_instances()
    _start_registered_handler_watch()
