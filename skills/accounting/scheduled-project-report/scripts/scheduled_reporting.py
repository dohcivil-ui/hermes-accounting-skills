"""Scheduled project reporting for Lekza.

The public seam is :class:`ReportRunner`. Pure period, aggregation, and
rendering functions remain available so behavior can be tested without
network or runtime side effects.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from html import escape
import calendar
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import time
import urllib.parse
import uuid
from zoneinfo import ZoneInfo


_HOSTINGER_DATA_ROOT = Path("/data")


def _production_report_vendor_path():
    try:
        production_root = (
            _HOSTINGER_DATA_ROOT / "lekza-production"
        ).resolve()
        vendor_root = (production_root / "vendor").resolve()
    except OSError:
        return None
    if (
        not vendor_root.is_relative_to(production_root)
        or not vendor_root.is_dir()
    ):
        return None
    candidates = []
    try:
        paths = vendor_root.iterdir()
        for path in paths:
            candidate = path.resolve()
            reportlab_path = (candidate / "reportlab").resolve()
            if (
                candidate.is_relative_to(vendor_root)
                and reportlab_path.is_relative_to(candidate)
                and reportlab_path.is_dir()
            ):
                candidates.append(candidate)
    except OSError:
        return None
    return candidates[0] if len(candidates) == 1 else None


def bootstrap_report_vendor_path(environment=None):
    """Expose durable report dependencies without relying on venv startup files."""
    environment = os.environ if environment is None else environment
    runtime_mode = str(environment.get("LEKZA_RUNTIME_ENV") or "").strip()
    if runtime_mode not in {"production", "staging"}:
        return None
    configured = str(environment.get("LEKZA_REPORT_VENDOR_PATH") or "").strip()
    if configured:
        vendor_path = Path(configured)
    elif runtime_mode == "production":
        vendor_path = _production_report_vendor_path()
        if vendor_path is None:
            return None
    else:
        return None
    if not vendor_path.is_absolute():
        raise ValueError("LEKZA_REPORT_VENDOR_PATH must be an absolute path")
    vendor_path = vendor_path.resolve()
    if not vendor_path.is_dir():
        return None
    if not any(
        entry and Path(entry).resolve() == vendor_path
        for entry in sys.path
    ):
        sys.path.insert(0, str(vendor_path))
    return vendor_path


bootstrap_report_vendor_path()

BANGKOK = ZoneInfo("Asia/Bangkok")
REPORT_TYPES = frozenset({"daily", "weekly", "monthly"})
KNOWN_TRANSACTION_STATUSES = frozenset({"confirmed", "deleted"})
CATEGORY_LABELS = {
    "labor": "ค่าแรง",
    "materials": "วัสดุ",
    "rent": "ค่าเช่า",
    "transport": "ค่าขนส่ง",
    "contractor": "ผู้รับเหมา",
    "other": "อื่นๆ",
}
MONTHLY_CATEGORY_ORDER = ("labor", "materials", "rent", "transport", "contractor", "other")
TRANSACTIONS_SCHEMA = (
    "transaction_id", "reference_no", "date", "payer", "payee", "project_id",
    "project", "type", "category", "amount", "note", "confidence",
    "submitted_by", "drive_file_id", "slip_url", "status", "created_at",
    "confirmed_at",
)
PROJECTS_SCHEMA = (
    "project_id", "project_name", "customer", "status", "start_date",
    "created_by", "created_at",
)


class ReportingError(RuntimeError):
    """Base error for fail-closed report generation."""


class ScheduleGateError(ReportingError):
    """The requested report is not eligible on the Bangkok calendar date."""


class MalformedSheetRowError(ReportingError):
    """A required reporting value in Google Sheets is malformed."""


class DefinitiveDeliveryError(ReportingError):
    """The remote destination definitively rejected a delivery attempt."""


class AmbiguousDeliveryError(ReportingError):
    """Delivery may have succeeded and must not be repeated automatically."""


@dataclass(frozen=True)
class ReportingPeriod:
    report_type: str
    start: date
    end: date
    key: str


@dataclass
class ProjectReport:
    project_id: str
    project_name: str
    income: Decimal = Decimal("0")
    expense: Decimal = Decimal("0")
    count: int = 0
    category_expenses: dict[str, Decimal] = field(default_factory=dict)
    payee_expenses: dict[str, Decimal] = field(default_factory=dict)

    @property
    def net(self):
        return self.income - self.expense

    @property
    def top_payees(self):
        return tuple(
            sorted(self.payee_expenses.items(), key=lambda item: (-item[1], item[0]))
        )


@dataclass(frozen=True)
class Report:
    report_type: str
    period: ReportingPeriod
    projects: tuple[ProjectReport, ...]
    revision: int = 0
    history: bool = False

    @property
    def edition(self):
        if self.history:
            return "ย้อนหลัง"
        return f"ฉบับปรับปรุง {self.revision}" if self.revision else ""

    @property
    def income(self):
        return sum((project.income for project in self.projects), Decimal("0"))

    @property
    def expense(self):
        return sum((project.expense for project in self.projects), Decimal("0"))

    @property
    def net(self):
        return self.income - self.expense

    @property
    def count(self):
        return sum(project.count for project in self.projects)


@dataclass(frozen=True)
class DeliveryClaim:
    key: str
    owner: str


@dataclass(frozen=True)
class RunResult:
    report_type: str
    period_key: str
    delivered: int
    skipped: int


def _bangkok_date(now):
    if not isinstance(now, datetime) or now.tzinfo is None:
        raise ValueError("now must be a timezone-aware datetime")
    return now.astimezone(BANGKOK).date()


def reporting_period(report_type, now):
    """Return the Bangkok reporting period, enforcing weekly/monthly date gates."""
    if report_type not in REPORT_TYPES:
        raise ValueError(f"Unsupported report type: {report_type}")
    today = _bangkok_date(now)
    if report_type == "daily":
        start = today
        key = today.isoformat()
    elif report_type == "weekly":
        if today.weekday() != 6:
            raise ScheduleGateError("Weekly reports run only on Sunday in Asia/Bangkok")
        start = today - timedelta(days=6)
        key = f"{start.isoformat()}_{today.isoformat()}"
    else:
        tomorrow = today + timedelta(days=1)
        if tomorrow.month == today.month:
            raise ScheduleGateError("Monthly reports run only on the last Bangkok calendar day")
        start = today.replace(day=1)
        key = today.strftime("%Y-%m")
    return ReportingPeriod(report_type, start, today, key)


def history_period(code, now):
    """Bind a history selection to a completed Bangkok month or Sunday."""
    if re.fullmatch(r"m:[0-9]{4}-[0-9]{2}", code):
        start = date.fromisoformat(code[2:] + "-01")
        end = start.replace(day=calendar.monthrange(start.year, start.month)[1])
        period = ReportingPeriod("monthly", start, end, code[2:])
    elif re.fullmatch(r"w:[0-9]{4}-[0-9]{2}-[0-9]{2}", code):
        end = date.fromisoformat(code[2:])
        if end.weekday() != 6:
            raise ValueError("Expected a Sunday")
        start = end - timedelta(days=6)
        period = ReportingPeriod("weekly", start, end, f"{start}_{end}")
    else:
        raise ValueError("Invalid period")
    if end >= _bangkok_date(now):
        raise ValueError("Expected a closed period")
    return period


def _period_code(period):
    return "m:" + period.key if period.report_type == "monthly" else "w:" + period.end.isoformat()


def _closed(code, today):
    if code.startswith("m:"):
        return code[2:] < today.strftime("%Y-%m")
    return code[2:] < today.isoformat()


def _canonical_money(value):
    rounded = format(value, ".2f")
    if Decimal(rounded) != value:
        raise MalformedSheetRowError("Report amount exceeds satang precision")
    return rounded


def _snapshot(report):
    """Keep aggregates only. Empty new projects must not revise every old report."""
    projects = []
    active = []
    for project in report.projects:
        projects.append(dict(
            project_id=project.project_id, project_name=project.project_name,
            income=_canonical_money(project.income),
            expense=_canonical_money(project.expense), count=project.count,
            category_expenses={k: _canonical_money(v) for k, v in project.category_expenses.items()},
            payee_expenses={k: _canonical_money(v) for k, v in project.payee_expenses.items()},
        ))
        if project.count:
            # Compare published figures, independent of project display names.
            figures = projects[-1].copy()
            del figures["project_name"]
            figures["payee_expenses"] = [(name, _canonical_money(amount))
                                         for name, amount in project.top_payees[:2]]
            active.append(figures)
    active.sort(key=lambda item: item["project_id"])
    digest = hashlib.sha256(json.dumps(active, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return digest, json.dumps(projects, ensure_ascii=False)


def _restore(period, payload, revision):
    projects = []
    for row in json.loads(payload):
        for name in ("income", "expense"):
            row[name] = Decimal(row[name])
        for name in ("category_expenses", "payee_expenses"):
            row[name] = {k: Decimal(v) for k, v in row[name].items()}
        projects.append(ProjectReport(**row))
    return Report(period.report_type, period, tuple(projects), revision)


def current_month_period(now):
    """Return day one through today in the Bangkok calendar month."""
    today = _bangkok_date(now)
    return ReportingPeriod("monthly", today.replace(day=1), today, today.strftime("%Y-%m"))


def ensure_schedule_due(report_type, now):
    """Fail closed before the configured Bangkok delivery time."""
    period = reporting_period(report_type, now)
    local = now.astimezone(BANGKOK)
    due = {"daily": (21, 0), "weekly": (21, 10), "monthly": (21, 20)}[report_type]
    if (local.hour, local.minute) < due:
        raise ScheduleGateError(
            f"{report_type} report is not due before {due[0]:02d}:{due[1]:02d} Asia/Bangkok"
        )
    return period


def _project_key(row):
    project_id = str(row.get("project_id") or "").strip()
    project_name = str(row.get("project_name") or "").strip()
    if not project_name:
        raise MalformedSheetRowError("Projects.project_name is required")
    return project_id, project_name


def _amount(value):
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal, str)):
        raise MalformedSheetRowError("Confirmed transaction amount must be numeric")
    text = str(value).strip()
    if isinstance(value, str) and not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", text):
        raise MalformedSheetRowError("Confirmed transaction amount must be numeric")
    try:
        amount = Decimal(text)
    except (InvalidOperation, ValueError) as exc:
        raise MalformedSheetRowError(
            "Confirmed transaction amount must be numeric"
        ) from exc
    if not amount.is_finite() or amount < 0:
        raise MalformedSheetRowError("Confirmed transaction amount must be finite and non-negative")
    return amount


def _transaction_date(value):
    if isinstance(value, bool):
        raise MalformedSheetRowError(
            "Confirmed transaction date must be YYYY-MM-DD or a Google Sheets date serial"
        )
    if isinstance(value, (int, float, Decimal)):
        serial = Decimal(str(value))
        if not serial.is_finite() or serial != serial.to_integral_value():
            raise MalformedSheetRowError(
                "Confirmed transaction date must be YYYY-MM-DD or a Google Sheets date serial"
            )
        try:
            return date(1899, 12, 30) + timedelta(days=int(serial))
        except (OverflowError, ValueError) as exc:
            raise MalformedSheetRowError(
                "Confirmed transaction date must be YYYY-MM-DD or a Google Sheets date serial"
            ) from exc
    text = str(value or "").strip()
    try:
        parsed = date.fromisoformat(text)
    except ValueError as exc:
        raise MalformedSheetRowError(
            "Confirmed transaction date must be YYYY-MM-DD or a Google Sheets date serial"
        ) from exc
    if parsed.isoformat() != text:
        raise MalformedSheetRowError(
            "Confirmed transaction date must be YYYY-MM-DD or a Google Sheets date serial"
        )
    return parsed


def aggregate_report(report_type, period, project_rows, transaction_rows):
    """Aggregate confirmed transactions while preserving every Projects row."""
    projects = []
    by_id = {}
    by_name = {}
    for row in project_rows:
        project_id, project_name = _project_key(row)
        if (project_id and project_id in by_id) or project_name in by_name:
            raise MalformedSheetRowError("Projects contains a duplicate project identity")
        project = ProjectReport(project_id, project_name)
        projects.append(project)
        if project_id:
            by_id[project_id] = project
        by_name[project_name] = project

    confirmed_ids = set()
    for row in transaction_rows:
        status = row.get("status")
        if not isinstance(status, str) or not status.strip():
            raise MalformedSheetRowError("Transactions.status is required")
        status = status.strip()
        if status not in KNOWN_TRANSACTION_STATUSES:
            raise MalformedSheetRowError("Transactions.status is unknown")
        if status != "confirmed":
            continue
        transaction_date = _transaction_date(row.get("date"))
        if not period.start <= transaction_date <= period.end:
            continue
        transaction_id = str(row.get("transaction_id") or "").strip()
        if transaction_id:
            if transaction_id in confirmed_ids:
                raise MalformedSheetRowError("Transactions contains a duplicate confirmed ID")
            confirmed_ids.add(transaction_id)
        transaction_type = row.get("type")
        if transaction_type not in {"income", "expense"}:
            raise MalformedSheetRowError("Confirmed transaction type must be income or expense")
        amount = _amount(row.get("amount"))
        project_id = str(row.get("project_id") or "").strip()
        project_name = str(row.get("project") or "").strip()
        project = by_id.get(project_id) if project_id else None
        project = project or by_name.get(project_name)
        if project is None:
            raise MalformedSheetRowError("Confirmed transaction references an unknown project")

        project.count += 1
        if transaction_type == "income":
            project.income += amount
            continue
        project.expense += amount
        category = str(row.get("category") or "อื่นๆ").strip() or "อื่นๆ"
        project.category_expenses[category] = project.category_expenses.get(category, Decimal("0")) + amount
        payee = str(row.get("payee") or "ไม่ระบุ").strip() or "ไม่ระบุ"
        project.payee_expenses[payee] = project.payee_expenses.get(payee, Decimal("0")) + amount

    return Report(report_type, period, tuple(projects))


def _money(value):
    return f"{Decimal(value):,.2f}"


def _category_label(value):
    return CATEGORY_LABELS.get(value, value)


def _monthly_categories(project):
    keys = list(MONTHLY_CATEGORY_ORDER)
    keys.extend(sorted(set(project.category_expenses) - set(keys)))
    return tuple((key, project.category_expenses.get(key, Decimal("0"))) for key in keys)


def _title(report):
    prefix = f"{report.edition} · " if report.edition else ""
    if report.report_type == "daily":
        return f"{prefix}📊 รายงานประจำวัน {report.period.end.strftime('%d/%m/%Y')}"
    if report.report_type == "weekly":
        return (
            f"{prefix}📊 รายงานสัปดาห์ "
            f"{report.period.start.strftime('%d/%m')} — "
            f"{report.period.end.strftime('%d/%m/%Y')}"
        )
    return f"{prefix}📊 รายงานประจำเดือน {report.period.end.strftime('%m/%Y')}"


def _plain_title(report):
    suffix = f" ({report.edition})" if report.edition else ""
    if report.report_type == "daily":
        return f"รายงานประจำวัน {report.period.end.strftime('%d/%m/%Y')}"
    if report.report_type == "weekly":
        return (
            "รายงานสัปดาห์ "
            f"{report.period.start.strftime('%d/%m')} - "
            f"{report.period.end.strftime('%d/%m/%Y')}{suffix}"
        )
    return f"รายงานประจำเดือน {report.period.end.strftime('%m/%Y')}{suffix}"


def render_telegram(report):
    """Render the established Thai summary format before deterministic chunking."""
    sections = [_title(report)]
    if report.count == 0:
        sections.append("วันนี้ไม่มีรายการครับ 😴" if report.report_type == "daily" else "ช่วงนี้ไม่มีรายการครับ")
    for project in report.projects:
        lines = [
            f"📁 งาน: {project.project_name}",
            f"  💚 เงินเข้า: {_money(project.income)} บาท",
            f"  ❤️ เงินออก: {_money(project.expense)} บาท",
            f"  📌 เหลือสุทธิ: {_money(project.net)} บาท",
            f"  🧾 จำนวนรายการ: {project.count}",
        ]
        if report.report_type == "weekly":
            if project.top_payees:
                name, amount = project.top_payees[0]
                lines.append(f"  👥 คนรับเงินสูงสุด: {name} ({_money(amount)} บาท)")
            else:
                lines.append("  👥 คนรับเงินสูงสุด: ไม่มี")
        if report.report_type == "monthly":
            lines.append("\n  📂 แยกตามประเภทค่าใช้จ่าย:")
            for category, amount in _monthly_categories(project):
                lines.append(f"  • {_category_label(category)}: {_money(amount)} บาท")
            lines.append("\n  👥 Top คนรับเงิน:")
            if project.top_payees:
                for index, (name, amount) in enumerate(project.top_payees[:2], 1):
                    lines.append(f"  {index}. {name}: {_money(amount)} บาท")
            else:
                lines.append("  ไม่มี")
        sections.append("\n".join(lines))
    sections.append(
        "──────────────────\n"
        "🏦 รวมทุกงาน\n"
        f"  💚 เงินเข้า: {_money(report.income)} บาท\n"
        f"  ❤️ เงินออก: {_money(report.expense)} บาท\n"
        f"  📌 เหลือสุทธิ: {_money(report.net)} บาท\n"
        f"  🧾 จำนวนรายการรวม: {report.count}"
    )
    return "\n\n".join(sections)


def daily_text(period, projects, rows, previous_day=None, previous_ids=None):
    """A late posting is disclosed once, outside the next day's dated totals."""
    cutoff = datetime.combine(period.end, datetime.min.time(), BANGKOK).replace(hour=21)
    since = previous_day or period.start - timedelta(days=1)
    previous_cutoff = datetime.combine(since, cutoff.timetz())
    current, late, seen, visible = [], [], set(), set()
    for row in rows:
        if str(row.get("status")).strip() != "confirmed":
            current.append(row)  # validate unknown states in aggregate_report
            continue
        tid = str(row.get("transaction_id") or "").strip()
        if tid and tid in seen:
            raise MalformedSheetRowError("Transactions contains a duplicate confirmed ID")
        seen.add(tid)
        raw = str(row.get("confirmed_at") or "").strip()
        if not raw and not row.get("company_id"):
            current.append(row)  # historical single-book rows
            continue
        try:
            confirmed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if confirmed.tzinfo is None:
                raise ValueError
        except ValueError as exc:
            raise MalformedSheetRowError("Invalid confirmed_at") from exc
        if confirmed > cutoff:
            continue
        day = _transaction_date(row["date"])
        # Sheets may first expose a row after the scheduled read even though
        # its confirmed_at was assigned before the write request started.
        fingerprint = hashlib.sha256(tid.encode()).hexdigest() if tid else None
        if fingerprint and day <= period.end:
            visible.add(fingerprint)
        unseen = (fingerprint not in previous_ids if previous_ids is not None and fingerprint
                  else confirmed > previous_cutoff or day > since)
        if day < period.start and unseen:
            if row["type"] not in ("income", "expense"):
                raise MalformedSheetRowError("Unknown transaction type")
            kind = "รับ" if row["type"] == "income" else "จ่าย"
            late.append(f"{day:%d/%m/%Y} · {row['project']} · {kind} {_money(_amount(row['amount']))} บาท")
        current.append(row)
    report = aggregate_report("daily", period, projects, current)
    text = "ยอด ณ 21:00 น. เวลาไทย\n" + render_telegram(report)
    if since < period.start - timedelta(days=1):
        text += f"\nรอบล่าสุดที่ส่งครบ {since:%d/%m/%Y} · ตรวจสอบวันที่ขาดส่งแยกจากยอดวันนี้"
    if late:
        text += "\n\nยืนยันย้อนหลัง · แยกจากยอดวันนี้\n" + "\n".join(late)
    return report, text, visible


def chunk_telegram_text(value, *, limit=4096):
    """Split text deterministically without losing or reordering characters."""
    if not isinstance(value, str) or not value:
        raise ValueError("Telegram text must be a non-empty string")
    if not isinstance(limit, int) or limit < 1:
        raise ValueError("Telegram limit must be a positive integer")
    chunks = []
    remaining = value
    while len(remaining) > limit:
        split = remaining.rfind("\n\n", 0, limit + 1)
        width = split + 2 if split >= 0 else 0
        if width <= 0:
            split = remaining.rfind("\n", 0, limit + 1)
            width = split + 1 if split >= 0 else limit
        chunks.append(remaining[:width])
        remaining = remaining[width:]
    if remaining:
        chunks.append(remaining)
    return tuple(chunks)


def render_html(report):
    """Render a self-contained UTF-8 HTML report."""
    project_sections = []
    for project in report.projects:
        details = ""
        if report.report_type == "weekly":
            top = "ไม่มี"
            if project.top_payees:
                name, amount = project.top_payees[0]
                top = f"{escape(name)} ({_money(amount)} บาท)"
            details = f"<p><strong>คนรับเงินสูงสุด:</strong> {top}</p>"
        elif report.report_type == "monthly":
            categories = "".join(
                f"<li>{escape(_category_label(category))}: {_money(amount)} บาท</li>"
                for category, amount in _monthly_categories(project)
            )
            payees = "".join(
                f"<li>{escape(name)}: {_money(amount)} บาท</li>"
                for name, amount in project.top_payees[:2]
            ) or "<li>ไม่มี</li>"
            details = (
                "<h3>แยกตามประเภทค่าใช้จ่าย</h3><ul>" + categories + "</ul>"
                "<h3>Top คนรับเงิน</h3><ol>" + payees + "</ol>"
            )
        project_sections.append(
            f"<section><h2>{escape(project.project_name)}</h2>"
            "<table><thead><tr><th>รายรับ</th><th>รายจ่าย</th><th>สุทธิ</th><th>จำนวนรายการ</th></tr></thead>"
            f"<tbody><tr><td>{_money(project.income)}</td><td>{_money(project.expense)}</td>"
            f"<td>{_money(project.net)}</td><td>{project.count}</td></tr></tbody></table>{details}</section>"
        )
    body = "".join(project_sections)
    total = (
        "<section class=\"total\"><h2>รวมทุกโครงการ</h2><table><tbody><tr>"
        f"<td>รายรับรวม {_money(report.income)} บาท</td>"
        f"<td>รายจ่ายรวม {_money(report.expense)} บาท</td>"
        f"<td>สุทธิรวม {_money(report.net)} บาท</td>"
        f"<td>จำนวนรายการรวม {report.count}</td></tr></tbody></table></section>"
    )
    document = f"""<!doctype html>
<html lang="th"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>{escape(_title(report))}</title>
<style>body{{font-family:'Noto Sans Thai',Tahoma,sans-serif;margin:32px;color:#17212b}}h1{{color:#176b52}}section{{margin:24px 0}}table{{border-collapse:collapse;width:100%}}th,td{{border:1px solid #ccd5db;padding:9px;text-align:right}}th:first-child,td:first-child{{text-align:left}}.total{{background:#edf7f2;padding:16px}}</style>
</head><body><h1>{escape(_title(report))}</h1>{body}{total}</body></html>"""
    return document.encode("utf-8")


class ReportingSheetsReader:
    """Read-only, schema-locked adapter for Projects and Transactions."""

    API = "https://sheets.googleapis.com/v4/spreadsheets"

    def __init__(self, spreadsheet_id, token_provider, *, session=None, timeout=30):
        self.spreadsheet_id = str(spreadsheet_id or "").strip()
        if not self.spreadsheet_id:
            raise ValueError("Spreadsheet ID is required")
        self._token_provider = token_provider
        if session is None:
            import requests
            self._session = requests.Session()
            self._request_errors = (requests.RequestException,)
        else:
            self._session = session
            self._request_errors = (OSError,)
        self._timeout = timeout

    def _get(self, range_name):
        token = self._token_provider()
        def request(active_token):
            return self._session.get(
                f"{self.API}/{urllib.parse.quote(self.spreadsheet_id, safe='')}/values/"
                f"{urllib.parse.quote(range_name, safe='!')}",
                headers={"Authorization": f"Bearer {active_token}"},
                params={"majorDimension": "ROWS", "valueRenderOption": "UNFORMATTED_VALUE"},
                timeout=self._timeout,
            )
        try:
            response = request(token)
            refresh = getattr(self._token_provider, "refresh_if_stale", None)
            if response.status_code == 401 and callable(refresh):
                response = request(refresh(token))
        except self._request_errors as exc:
            raise ReportingError("Google Sheets read failed") from exc
        if response.status_code != 200:
            raise ReportingError("Google Sheets read failed")
        try:
            payload = response.json()
        except (TypeError, ValueError) as exc:
            raise ReportingError("Google Sheets returned malformed JSON") from exc
        values = payload.get("values")
        if not isinstance(values, list):
            raise ReportingError("Google Sheets returned malformed rows")
        return values

    @staticmethod
    def _decode_rows(values, schema, title):
        if not values or tuple(values[0]) != schema:
            raise MalformedSheetRowError(f"{title} schema is incompatible")
        decoded = []
        for number, values_row in enumerate(values[1:], 2):
            if not isinstance(values_row, list):
                raise MalformedSheetRowError(f"{title} row {number} is malformed")
            if not values_row or not any(value not in (None, "") for value in values_row):
                continue
            if len(values_row) > len(schema):
                raise MalformedSheetRowError(f"{title} row {number} has extra columns")
            padded = values_row + [""] * (len(schema) - len(values_row))
            decoded.append(dict(zip(schema, padded)))
        return decoded

    def _read_book(self):
        # Validate both frozen headers before retrieving any report data.
        for title, schema in (("Transactions", TRANSACTIONS_SCHEMA), ("Projects", PROJECTS_SCHEMA)):
            header = self._get(f"{title}!1:1")
            if len(header) != 1 or tuple(header[0]) != schema:
                raise MalformedSheetRowError(f"{title} schema is incompatible")
        transactions = self._decode_rows(
            self._get("Transactions!A:R"), TRANSACTIONS_SCHEMA, "Transactions"
        )
        projects = self._decode_rows(
            self._get("Projects!A:G"), PROJECTS_SCHEMA, "Projects"
        )
        return projects, transactions

    def read(self):
        path = Path("/data/lekza-staging/state/company-books.json")
        live = os.environ.get("LEKZA_RUNTIME_ENV") == "production" and (
            "LEKZA_LIVE_COMPANY" in os.environ or Path("/data/lekza-live").exists())
        if live and self.spreadsheet_id != os.environ.get("LEKZA_ACCOUNTING_SPREADSHEET_ID"):
            raise ReportingError("Unexpected live spreadsheet")
        if not live and (os.environ.get("LEKZA_RUNTIME_ENV") != "staging"
                or not (path.exists() or path.with_name("mini-dashboard-signing.key").exists())
                or self.spreadsheet_id != os.environ.get("LEKZA_ACCOUNTING_SPREADSHEET_ID")):
            return self._read_book()
        import importlib.util
        module = Path(__file__).resolve().parents[4] / "plugins/accounting-slip-bridge/company_pilot.py"
        spec = importlib.util.spec_from_file_location("report_company_pilot", module)
        routing = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(routing)
        settings = routing.config(os.environ)
        if not settings:
            raise ReportingError("Staging company configuration unavailable")
        return routing.read_books(self, settings)


class ArtifactBuilder:
    """Create transient UTF-8 HTML and archive monthly Thai PDFs."""

    def __init__(self, archive_root, thai_font_path):
        self.archive_root = Path(archive_root)
        self.thai_font_path = Path(thai_font_path)
        if not self.archive_root.is_absolute():
            raise ValueError("Report archive root must be absolute")
        if not self.thai_font_path.is_absolute() or not self.thai_font_path.is_file():
            raise ValueError("Thai font path must be an absolute existing file")
        self.archive_root.mkdir(parents=True, exist_ok=True)
        self._transient = tempfile.TemporaryDirectory(prefix="lekza-report-")

    @staticmethod
    def _suffix(report):
        if report.history:
            return "-history"
        return f"-r{report.revision}" if report.revision else ""

    def build_html(self, report):
        path = Path(self._transient.name) / f"project-report-{report.period.key}{self._suffix(report)}.html"
        path.write_bytes(render_html(report))
        return path

    def build_monthly_pdf(self, report, *, destination=None):
        if report.report_type != "monthly":
            raise ValueError("Only monthly reports are archived as PDF")
        target_dir = (
            self.archive_root / "monthly" /
            report.period.end.strftime("%Y") / report.period.end.strftime("%m")
        )
        if report.revision:
            if not destination:
                raise ValueError("Revision requires a destination")
            target_dir /= hashlib.sha256(destination.encode()).hexdigest()
        target_dir.mkdir(parents=True, exist_ok=True)
        suffix = self._suffix(report)
        if suffix == "-history":
            raise ValueError("Do not archive manual reports")
        target = target_dir / f"project-report-{report.period.key}{suffix}.pdf"
        if target.is_file():
            return target
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=".project-report-", suffix=".pdf", dir=target_dir
        )
        os.close(descriptor)
        temporary = Path(temporary_name)
        try:
            self._write_pdf(report, temporary)
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
        return target

    def build_transient_pdf(self, report, request_identity):
        """Build a transient period PDF without touching the scheduled archive."""
        if report.report_type not in {"weekly", "monthly"}:
            raise ValueError("Expected weekly or monthly report")
        identity = str(request_identity or "").strip()
        if not identity:
            raise ValueError("Manual report request identity is required")
        digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]
        suffix = self._suffix(report)
        target = Path(self._transient.name) / f"project-report-{report.period.key}{suffix}-{digest}.pdf"
        if target.is_file():
            return target
        with tempfile.NamedTemporaryFile(
            prefix=".manual-project-report-",
            suffix=".pdf",
            dir=self._transient.name,
            delete=False,
        ) as handle:
            temporary = Path(handle.name)
        try:
            self._write_pdf(report, temporary)
            os.replace(temporary, target)
        finally:
            if temporary.exists():
                temporary.unlink()
        return target

    def _write_pdf(self, report, output_path):
        try:
            from reportlab.lib import colors
            from reportlab.lib.enums import TA_CENTER, TA_RIGHT
            from reportlab.lib.pagesizes import A4
            from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
            from reportlab.lib.units import mm
            from reportlab.pdfbase import pdfmetrics
            from reportlab.pdfbase.ttfonts import TTFont
            from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
        except ImportError as exc:
            raise ReportingError("reportlab is required for monthly PDF reports") from exc

        font_name = "LekzaThai"
        font = TTFont(font_name, str(self.thai_font_path))
        pdf_text = " ".join(
            [_plain_title(report), "รวมทุกโครงการ", "รายรับ รายจ่าย สุทธิ จำนวนรายการ"]
            + [project.project_name for project in report.projects]
            + [_category_label(name) for project in report.projects for name, _ in _monthly_categories(project)]
            + [name for project in report.projects for name in project.payee_expenses]
        )
        required_characters = {ord(character) for character in pdf_text if not character.isspace()}
        supported = set(font.face.charToGlyph)
        missing = sorted(required_characters - supported)
        if missing:
            raise ReportingError("Configured PDF font does not cover report characters")
        pdfmetrics.registerFont(font)

        styles = getSampleStyleSheet()
        title_style = ParagraphStyle(
            "LekzaTitle", parent=styles["Title"], fontName=font_name,
            fontSize=18, leading=25, textColor=colors.HexColor("#176B52"),
        )
        heading_style = ParagraphStyle(
            "LekzaHeading", parent=styles["Heading2"], fontName=font_name,
            fontSize=13, leading=19, spaceBefore=8,
        )
        body_style = ParagraphStyle(
            "LekzaBody", parent=styles["BodyText"], fontName=font_name,
            fontSize=10, leading=15,
        )
        right_style = ParagraphStyle(
            "LekzaRight", parent=body_style, alignment=TA_RIGHT,
        )
        center_style = ParagraphStyle(
            "LekzaCenter", parent=body_style, alignment=TA_CENTER,
        )
        document = SimpleDocTemplate(
            str(output_path), pagesize=A4, rightMargin=16 * mm,
            leftMargin=16 * mm, topMargin=15 * mm, bottomMargin=15 * mm,
            title=_plain_title(report), author="Lekza Hermes Accounting",
        )
        story = [Paragraph(escape(_plain_title(report)), title_style), Spacer(1, 5 * mm)]
        table_style = TableStyle([
            ("FONTNAME", (0, 0), (-1, -1), font_name),
            ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#E4F3ED")),
            ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#AAB8BE")),
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 6),
            ("RIGHTPADDING", (0, 0), (-1, -1), 6),
        ])
        for project in report.projects:
            story.append(Paragraph(escape(project.project_name), heading_style))
            data = [
                [Paragraph("รายรับ", center_style), Paragraph("รายจ่าย", center_style), Paragraph("สุทธิ", center_style), Paragraph("จำนวนรายการ", center_style)],
                [Paragraph(_money(project.income), right_style), Paragraph(_money(project.expense), right_style), Paragraph(_money(project.net), right_style), Paragraph(str(project.count), right_style)],
            ]
            table = Table(data, colWidths=[42 * mm] * 4)
            table.setStyle(table_style)
            story.extend([table, Spacer(1, 2 * mm)])
            categories = ", ".join(
                f"{_category_label(name)}: {_money(amount)} บาท"
                for name, amount in _monthly_categories(project)
            )
            payees = ", ".join(
                f"{index}. {name}: {_money(amount)} บาท"
                for index, (name, amount) in enumerate(project.top_payees[:2], 1)
            ) or "ไม่มี"
            story.append(Paragraph("แยกตามประเภทค่าใช้จ่าย: " + escape(categories), body_style))
            story.append(Paragraph("Top คนรับเงิน: " + escape(payees), body_style))
            story.append(Spacer(1, 3 * mm))
        story.append(Paragraph("รวมทุกโครงการ", heading_style))
        total_data = [[
            Paragraph(f"รายรับรวม {_money(report.income)} บาท", body_style),
            Paragraph(f"รายจ่ายรวม {_money(report.expense)} บาท", body_style),
            Paragraph(f"สุทธิรวม {_money(report.net)} บาท", body_style),
            Paragraph(f"จำนวนรายการรวม {report.count}", body_style),
        ]]
        total_table = Table(total_data, colWidths=[42 * mm] * 4)
        total_table.setStyle(table_style)
        story.append(total_table)
        document.build(story)

    def close(self):
        self._transient.cleanup()


class TelegramSender:
    """Telegram Bot adapter for text and document deliveries."""

    API = "https://api.telegram.org"

    def __init__(self, bot_token, chat_id, *, thread_id=None, session=None, timeout=30):
        self._bot_token = str(bot_token or "").strip()
        self.chat_id = str(chat_id or "").strip()
        self.thread_id = None if thread_id in (None, "") else str(thread_id)
        if not self._bot_token or not self.chat_id:
            raise ValueError("Telegram bot token and report chat ID are required")
        if session is None:
            import requests
            self._session = requests.Session()
            self._request_errors = (requests.RequestException,)
        else:
            self._session = session
            self._request_errors = (OSError,)
        self._timeout = timeout
        self.destination = f"telegram:{self.chat_id}"
        if self.thread_id is not None:
            self.destination += f":thread:{self.thread_id}"

    def _post(self, method, *, data, files=None):
        try:
            response = self._session.post(
                f"{self.API}/bot{self._bot_token}/{method}",
                data=data,
                files=files,
                timeout=self._timeout,
            )
        except self._request_errors as exc:
            raise AmbiguousDeliveryError("Telegram delivery outcome is uncertain") from exc
        if response.status_code >= 500 or response.status_code == 408:
            raise AmbiguousDeliveryError("Telegram delivery outcome is uncertain")
        if response.status_code != 200:
            raise DefinitiveDeliveryError(f"Telegram rejected {method} with HTTP {response.status_code}")
        try:
            payload = response.json()
        except (TypeError, ValueError) as exc:
            raise AmbiguousDeliveryError("Telegram returned malformed success data") from exc
        if payload.get("ok") is not True:
            raise DefinitiveDeliveryError(f"Telegram rejected {method}")
        result = payload.get("result")
        message_id = result.get("message_id") if isinstance(result, dict) else None
        if message_id is None:
            raise AmbiguousDeliveryError("Telegram success did not include message_id")
        return str(message_id)

    def _base_data(self):
        data = {"chat_id": self.chat_id}
        if self.thread_id is not None:
            data["message_thread_id"] = self.thread_id
        return data

    def _check_destination(self, destination):
        if destination != self.destination:
            raise ValueError("Telegram destination does not match configured sender")

    def send_text(self, destination, text):
        self._check_destination(destination)
        if len(text) > 4096:
            raise ValueError("Telegram text exceeds the 4096-character limit")
        data = self._base_data()
        data["text"] = text
        return self._post("sendMessage", data=data)

    def send_document(self, destination, path, caption):
        self._check_destination(destination)
        path = Path(path)
        if not path.is_file():
            raise ValueError("Telegram document path does not exist")
        data = self._base_data()
        data["caption"] = str(caption)
        with path.open("rb") as stream:
            return self._post(
                "sendDocument", data=data,
                files={"document": (path.name, stream, "application/octet-stream")},
            )


class DeliveryLedger:
    """SQLite state machine for at-most-once scheduled Telegram delivery.

    An item whose external call began but did not return remains ``delivering``.
    It is intentionally not reclaimed automatically because Telegram has no
    server-side idempotency key and replay could duplicate a message.
    """

    def __init__(self, path, *, lease_seconds=120, clock=time.time):
        self.path = Path(path)
        if not self.path.is_absolute():
            raise ValueError("Delivery ledger path must be absolute")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lease_seconds = float(lease_seconds)
        if self.lease_seconds <= 0:
            raise ValueError("Delivery lease must be positive")
        self._clock = clock
        self._initialize()

    def _connect(self):
        connection = sqlite3.connect(str(self.path), timeout=30)
        connection.row_factory = sqlite3.Row
        return connection

    @contextmanager
    def _connection(self):
        connection = self._connect()
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _initialize(self):
        with self._connection() as connection:
            connection.execute(
                """CREATE TABLE IF NOT EXISTS report_deliveries (
                    delivery_key TEXT PRIMARY KEY,
                    report_type TEXT NOT NULL,
                    period_key TEXT NOT NULL,
                    destination TEXT NOT NULL,
                    artifact_type TEXT NOT NULL,
                    chunk_index INTEGER NOT NULL,
                    state TEXT NOT NULL CHECK(state IN ('pending','delivering','delivered')),
                    lease_owner TEXT,
                    lease_expires REAL,
                    external_attempted INTEGER NOT NULL DEFAULT 0,
                    attempt_count INTEGER NOT NULL DEFAULT 0,
                    external_id TEXT,
                    updated_at REAL NOT NULL
                )"""
            )

            connection.execute("""CREATE TABLE IF NOT EXISTS report_editions (
                destination TEXT NOT NULL, code TEXT NOT NULL, revision INTEGER NOT NULL,
                digest TEXT NOT NULL, payload TEXT NOT NULL, chunk_limit INTEGER NOT NULL,
                complete INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY(destination, code, revision))""")

    def latest_editions(self, destination):
        with self._connection() as db:
            return {row["code"]: row for row in db.execute("""
                SELECT e.* FROM report_editions e
                JOIN (SELECT code, max(revision) AS revision FROM report_editions
                      WHERE destination=? GROUP BY code) latest USING(code,revision)
                WHERE destination=? ORDER BY code""", (destination, destination))}

    def legacy_periods(self, destination):
        """Only completed pre-upgrade sets can seed a comparison. Never guess a missing delivery."""
        with self._connection() as db:
            return db.execute("""
                SELECT report_type,period_key,count(*) AS parts,
                       min(CASE WHEN artifact_type='telegram_text' THEN updated_at END) AS sent
                FROM report_deliveries WHERE destination=? AND report_type IN ('weekly','monthly')
                GROUP BY report_type,period_key
                HAVING min(state='delivered') AND max(artifact_type='telegram_text')
                   AND max(artifact_type='html_attachment')
                   AND (report_type='weekly' OR max(artifact_type='pdf_attachment'))""",
                (destination,)).fetchall()

    def save_edition(self, destination, report, limit, previous=None, *, baseline=False):
        """Compare against the head observed before the Sheets read, never a later snapshot."""
        code = _period_code(report.period)
        digest, payload = _snapshot(report)
        revision = 0 if previous is None else previous["revision"] + 1
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            head = db.execute("""SELECT * FROM report_editions WHERE destination=? AND code=?
                                 ORDER BY revision DESC LIMIT 1""", (destination, code)).fetchone()
            if head is not None:
                if previous is None:
                    if baseline:
                        return None
                    return db.execute("""SELECT * FROM report_editions
                        WHERE destination=? AND code=? AND revision=0""", (destination, code)).fetchone()
                if (head["revision"] != previous["revision"] or not head["complete"]
                        or head["digest"] == digest):
                    return None
            elif previous is not None:
                raise ReportingError("Missing prior report edition")
            elif not baseline and db.execute("""SELECT 1 FROM report_deliveries
                    WHERE destination=? AND report_type=? AND period_key=?""",
                    (destination, report.report_type, report.period.key)).fetchone():
                raise ReportingError("Existing legacy report requires reconciliation")
            db.execute("""INSERT INTO report_editions
                (destination,code,revision,digest,payload,chunk_limit,complete) VALUES(?,?,?,?,?,?,?)""",
                (destination, code, revision, digest, payload, limit, int(baseline)))
            return db.execute("""SELECT * FROM report_editions WHERE destination=? AND code=?
                                 AND revision=?""", (destination, code, revision)).fetchone()

    def finish_edition(self, destination, edition):
        with self._connection() as db:
            db.execute("""UPDATE report_editions SET complete=1
                          WHERE destination=? AND code=? AND revision=?""",
                       (destination, edition["code"], edition["revision"]))

    def delivered(self, key):
        with self._connection() as db:
            return db.execute("SELECT state FROM report_deliveries WHERE delivery_key=?",
                              (key,)).fetchone()[0] == "delivered"

    def bind_history_request(self, destination, identity, code, report, limit):
        # Replayed callbacks may see different rows after a partial send.
        # Do not splice a changed total or newly added chunks into that request.
        payload = _snapshot(report)[1]
        digest = hashlib.sha256(payload.encode()).hexdigest()
        with self._connection() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS history_requests (
                destination TEXT, identity TEXT, code TEXT, digest TEXT, chunk_limit INTEGER,
                PRIMARY KEY(destination, identity))""")
            db.execute("INSERT OR IGNORE INTO history_requests VALUES(?,?,?,?,?)",
                       (destination, identity, code, digest, limit))
            bound = db.execute("""SELECT code,digest,chunk_limit FROM history_requests
                                  WHERE destination=? AND identity=?""", (destination, identity)).fetchone()
            return bound[2] if (bound[0], bound[1]) == (code, digest) else None

    def previous_daily(self, period_key, destination):
        """Only complete chunk sets advance the watermark for this chat."""
        with self._connection() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='daily_text'").fetchone():
                return None
            for key, frozen in db.execute(
                    "SELECT day,chunks FROM daily_text WHERE destination=? AND day<? ORDER BY day DESC",
                    (destination, period_key)):
                delivered = {r[0] for r in db.execute(
                    """SELECT chunk_index FROM report_deliveries WHERE report_type='daily'
                       AND destination=? AND period_key=? AND artifact_type='telegram_text'
                       AND state='delivered'""", (destination, key))}
                if delivered and delivered == set(range(len(json.loads(frozen)))):
                    return date.fromisoformat(key)
        return None

    def daily_ids(self, previous, destination):
        if previous is None:
            return None
        with self._connection() as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='daily_ids'").fetchone():
                return None
            row = db.execute("SELECT ids FROM daily_ids WHERE day=? AND destination=?",
                             (previous.isoformat(), destination)).fetchone()
            return set(json.loads(row[0])) if row else None

    def freeze_daily(self, period_key, destination, chunks, visible=None):
        """Keep chunk boundaries stable even if corrections arrive between retries."""
        with self._connection() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS daily_text (
                day TEXT, destination TEXT, chunks TEXT, PRIMARY KEY(day, destination))""")
            inserted = db.execute("INSERT OR IGNORE INTO daily_text VALUES(?,?,?)",
                                  (period_key, destination, json.dumps(list(chunks), ensure_ascii=False)))
            if inserted.rowcount == 1 and visible is not None:
                db.execute("""CREATE TABLE IF NOT EXISTS daily_ids (
                    day TEXT, destination TEXT, ids TEXT NOT NULL, PRIMARY KEY(day, destination))""")
                db.execute("INSERT INTO daily_ids VALUES(?,?,?)",
                           (period_key, destination, json.dumps(sorted(visible))))
            return json.loads(db.execute("SELECT chunks FROM daily_text WHERE day=? AND destination=?",
                                         (period_key, destination)).fetchone()[0])

    @staticmethod
    def delivery_key(report_type, period_key, destination, artifact_type, chunk_index):
        return "\x1f".join(
            (report_type, period_key, destination, artifact_type, str(int(chunk_index)))
        )

    def ensure(self, report_type, period_key, destination, artifact_type, chunk_index):
        key = self.delivery_key(report_type, period_key, destination, artifact_type, chunk_index)
        now = self._clock()
        with self._connection() as connection:
            connection.execute(
                """INSERT OR IGNORE INTO report_deliveries
                   (delivery_key,report_type,period_key,destination,artifact_type,chunk_index,state,updated_at)
                   VALUES (?,?,?,?,?,?,'pending',?)""",
                (key, report_type, period_key, destination, artifact_type, int(chunk_index), now),
            )
        return key

    def claim(self, key):
        now = self._clock()
        owner = uuid.uuid4().hex
        with self._connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT state,lease_expires,external_attempted FROM report_deliveries WHERE delivery_key=?",
                (key,),
            ).fetchone()
            if row is None:
                raise KeyError(key)
            if row["state"] == "delivered":
                return None
            if row["state"] == "delivering":
                if row["external_attempted"] or (row["lease_expires"] or 0) > now:
                    return None
            connection.execute(
                """UPDATE report_deliveries SET state='delivering',lease_owner=?,lease_expires=?,
                   external_attempted=0,attempt_count=attempt_count+1,updated_at=? WHERE delivery_key=?""",
                (owner, now + self.lease_seconds, now, key),
            )
        return DeliveryClaim(key, owner)

    def mark_external_attempt(self, claim):
        with self._connection() as connection:
            changed = connection.execute(
                """UPDATE report_deliveries SET external_attempted=1,updated_at=?
                   WHERE delivery_key=? AND state='delivering' AND lease_owner=?""",
                (self._clock(), claim.key, claim.owner),
            ).rowcount
        if changed != 1:
            raise ReportingError("Delivery claim is no longer owned")

    def mark_delivered(self, claim, external_id):
        with self._connection() as connection:
            changed = connection.execute(
                """UPDATE report_deliveries SET state='delivered',external_id=?,lease_owner=NULL,
                   lease_expires=NULL,updated_at=? WHERE delivery_key=? AND state='delivering' AND lease_owner=?""",
                (str(external_id), self._clock(), claim.key, claim.owner),
            ).rowcount
        if changed != 1:
            raise ReportingError("Delivery claim is no longer owned")

    def mark_definitive_failure(self, claim):
        with self._connection() as connection:
            changed = connection.execute(
                """UPDATE report_deliveries SET state='pending',lease_owner=NULL,lease_expires=NULL,
                   external_attempted=0,updated_at=? WHERE delivery_key=? AND state='delivering' AND lease_owner=?""",
                (self._clock(), claim.key, claim.owner),
            ).rowcount
        if changed != 1:
            raise ReportingError("Delivery claim is no longer owned")


class ReportRunner:
    """Deep module coordinating one scheduled report through a small interface."""

    def __init__(self, reader, sender, ledger, artifacts, *, destination, telegram_limit=4096):
        self._reader = reader
        self._sender = sender
        self._ledger = ledger
        self._artifacts = artifacts
        self._destination = str(destination)
        self._telegram_limit = int(telegram_limit)

    def _deliver(
        self, report, artifact_type, chunk_index, callback, *,
        identity_report_type=None, identity_period_key=None,
    ):
        key = self._ledger.ensure(
            identity_report_type or report.report_type,
            identity_period_key or report.period.key,
            self._destination,
            artifact_type, chunk_index,
        )
        claim = self._ledger.claim(key)
        if claim is None:
            return False
        self._ledger.mark_external_attempt(claim)
        try:
            external_id = callback()
        except DefinitiveDeliveryError:
            self._ledger.mark_definitive_failure(claim)
            raise
        except Exception as exc:
            # Preserve delivering/attempted so cron restart cannot duplicate an
            # external side effect whose outcome is unknown.
            raise AmbiguousDeliveryError("Delivery outcome is uncertain; automatic retry suppressed") from exc
        self._ledger.mark_delivered(claim, external_id)
        return True

    def run_current_month_pdf(self, now, request_identity):
        """Generate and deliver only the current-month PDF for one Telegram request."""
        identity = str(request_identity or "").strip()
        if not identity:
            raise ValueError("Manual report request identity is required")
        period = current_month_period(now)
        projects, transactions = self._reader.read()
        report = aggregate_report("monthly", period, projects, transactions)
        pdf_path = self._artifacts.build_transient_pdf(report, identity)
        sent = self._deliver(
            report,
            "pdf_attachment",
            0,
            lambda: self._sender.send_document(
                self._destination, pdf_path, f"PDF report {period.key}"
            ),
            identity_report_type="manual_monthly_pdf",
            identity_period_key=identity,
        )
        return RunResult("manual_monthly_pdf", period.key, int(sent), int(not sent))

    def run_history(self, now, code, request_identity):
        period = history_period(code, now)
        if not request_identity or not str(request_identity).strip():
            raise ValueError("Missing history request identity")
        report = aggregate_report(period.report_type, period, *self._reader.read())
        report = replace(report, history=True)
        limit = self._ledger.bind_history_request(
            self._destination, str(request_identity), code, report, self._telegram_limit)
        if limit is None:
            raise ReportingError("Changed report requires a new history request")
        return self._send_set(report, limit, "manual_history", str(request_identity))

    def _send_set(self, report, limit, namespace, key):
        """Use one ledger slot per artifact. Never skip over a possibly delivered item."""
        delivered = skipped = 0
        period = report.period

        def send(kind, index, callback):
            nonlocal delivered, skipped
            if self._deliver(report, kind, index, callback,
                             identity_report_type=namespace, identity_period_key=key):
                delivered += 1
            else:
                identity = self._ledger.delivery_key(namespace, key, self._destination, kind, index)
                if not self._ledger.delivered(identity):
                    raise AmbiguousDeliveryError("Report delivery pending reconciliation")
                skipped += 1

        for index, text in enumerate(chunk_telegram_text(render_telegram(report), limit=limit)):
            send("telegram_text", index, lambda text=text: self._sender.send_text(self._destination, text))
        label = f" · {report.edition}" if report.edition else ""
        html = self._artifacts.build_html(report)
        send("html_attachment", 0, lambda: self._sender.send_document(
            self._destination, html, f"HTML report {period.key}{label}"))
        if report.report_type == "monthly" or report.edition:
            if namespace == "manual_history" or report.report_type == "weekly":
                pdf = self._artifacts.build_transient_pdf(report, key)
            else:
                pdf = self._artifacts.build_monthly_pdf(report, destination=self._destination)
            send("pdf_attachment", 0, lambda: self._sender.send_document(
                self._destination, pdf, f"PDF report {period.key}{label}"))
        return RunResult(namespace, period.key, delivered, skipped)

    def _send_edition(self, period, entry):
        revision = entry["revision"]
        report = _restore(period, entry["payload"], revision)
        namespace = period.report_type + ("_revision" if revision else "")
        key = f"{period.key}/r{revision}" if revision else period.key
        result = self._send_set(report, entry["chunk_limit"], namespace, key)
        self._ledger.finish_edition(self._destination, entry)
        return result

    def _legacy_baselines(self, now, known, projects, by_period, failures):
        # Pre-upgrade ledgers have delivery times but no totals. Only confirmations
        # provably later than delivery can be distinguished on the first scan.
        for row in self._ledger.legacy_periods(self._destination):
            key = row["period_key"]
            code = "m:" + key if row["report_type"] == "monthly" else "w:" + key.split("_")[-1]
            if code in known or not _closed(code, _bangkok_date(now)):
                continue
            try:
                period = history_period(code, now)
                if period.key != key:
                    raise ReportingError("Invalid legacy period")
                original = []
                for item in by_period.get(code, ()):
                    stamp = str(item.get("confirmed_at") or "").strip()
                    if stamp:
                        at = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
                        if at.tzinfo is None:
                            raise MalformedSheetRowError("Missing time zone")
                        if at.timestamp() > row["sent"]:
                            continue
                    original.append(item)
                base = aggregate_report(period.report_type, period, projects, original)
                entry = self._ledger.save_edition(self._destination, base, self._telegram_limit, baseline=True)
                if entry is not None:
                    known[code] = entry
            except (ValueError, OverflowError, ReportingError) as exc:
                failures.append(MalformedSheetRowError(f"Review legacy report {code}: {type(exc).__name__}"))

    def _reconcile(self, now):
        today = _bangkok_date(now)
        local = now.astimezone(BANGKOK)
        if (local.hour, local.minute) < (0, 10):
            raise ScheduleGateError("Report reconciliation starts at 00:10 Bangkok time")
        heads = self._ledger.latest_editions(self._destination)
        projects, rows = self._reader.read()
        # Group confirmed rows once for all tracked periods.
        by_period = {}
        seen = set()
        for row in rows:
            if str(row.get("status")).strip() == "deleted":
                continue
            if str(row.get("status")).strip() != "confirmed":
                raise MalformedSheetRowError("Unknown transaction status")
            tid = str(row.get("transaction_id") or "").strip()
            if tid and tid in seen:
                raise MalformedSheetRowError("Duplicate transaction across periods")
            seen.add(tid)
            day = _transaction_date(row["date"])
            sunday = day + timedelta(days=6 - day.weekday())
            for code in (f"m:{day:%Y-%m}", f"w:{sunday}"):
                by_period.setdefault(code, []).append(row)
        failures = []
        self._legacy_baselines(now, heads, projects, by_period, failures)
        delivered = skipped = 0
        for code, entry in heads.items():
            if not _closed(code, today):
                continue
            period = history_period(code, now)
            try:
                if not entry["complete"]:
                    pending = self._send_edition(period, entry)
                    delivered += pending.delivered
                    skipped += pending.skipped
                latest = aggregate_report(period.report_type, period, projects, by_period.get(code, ()))
                if _snapshot(latest)[0] == entry["digest"]:
                    continue
                revision = self._ledger.save_edition(
                    self._destination, latest, self._telegram_limit, previous=entry)
                if revision is not None:
                    result = self._send_edition(period, revision)
                    delivered += result.delivered
                    skipped += result.skipped
            except ReportingError as exc:
                # An uncertain week must not prevent an independent month from being checked.
                failures.append(exc)
        if failures:
            raise failures[0]
        return RunResult("reconcile", today.isoformat(), delivered, skipped)

    def run(self, report_type, now):
        if report_type == "reconcile":
            return self._reconcile(now)
        period = ensure_schedule_due(report_type, now)
        if report_type != "daily":
            for row in self._ledger.legacy_periods(self._destination):
                if row["report_type"] == report_type and row["period_key"] == period.key:
                    # A crash after the last delivery may leave a new edition unfinished.
                    # Let it finish against the frozen snapshot. Legacy sets have none.
                    if _period_code(period) not in self._ledger.latest_editions(self._destination):
                        return RunResult(report_type, period.key, 0, row["parts"])
                    break
        projects, transactions = self._reader.read()
        if report_type != "daily":
            report = aggregate_report(report_type, period, projects, transactions)
            entry = self._ledger.save_edition(self._destination, report, self._telegram_limit)
            return self._send_edition(period, entry)

        previous = self._ledger.previous_daily(period.key, self._destination)
        prior_ids = self._ledger.daily_ids(previous, self._destination)
        report, text, visible = daily_text(period, projects, transactions, previous, prior_ids)
        chunks = self._ledger.freeze_daily(period.key, self._destination,
            chunk_telegram_text(text, limit=self._telegram_limit), visible)
        delivered = 0
        for index, chunk in enumerate(chunks):
            delivered += int(self._deliver(
                report, "telegram_text", index,
                lambda chunk=chunk: self._sender.send_text(self._destination, chunk)))
        return RunResult(report_type, period.key, delivered, len(chunks) - delivered)
