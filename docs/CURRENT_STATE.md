# Current State

## Staging verification on 2026-12-16

The private Telegram test account submitted one synthetic expense, reviewed the
extracted amount, date, reference, parties, project and category, then confirmed
once. The SQLite record, Transactions row, Drive object and slip URL matched.
All three stores showed a single copy for this test. No duplicate live request
was issued. Monthly reporting changed from zero to one expense.

After a staging-only update and restart, the current-month PDF opened in
Telegram with Thai labels and the correct totals. A project query and category
follow-up agreed with the PDF. This environment uses an older slip bridge with
a selective labeled-field update. The full branch and pre-OCR ingress ledger
have not been verified together on that host.

Scheduled delivery remains disabled. Google authorization is time-limited in
Testing. A company pilot with live data requires separate resources, verified
access and a durable authorization plan. No Production change was made.

## Historical baseline from 2026-08-30

### Working in the original runtime

- Telegram dispatch reaches `accounting-slip-bridge`.
- AksonOCR responds successfully over HTTP.
- OCR confidence is returned to Hermes.
- Google Sheets read/write is available.
- `accounting-button-flow` is installed.
- `telegram-clarify-pretty` is installed.

### In progress at the original snapshot

- Telegram Button Flow v2.
- Google Drive slip upload.
- Population of `Transactions.slip_url`.
- Transactional save verification.

### Priorities at the original snapshot

1. Telegram Button Flow v2.
2. Drive + `slip_url` transactional save.
3. Project Summary / Close Job.
4. Thai PDF.
5. AI Audit.
6. Cost Meter.
7. End-to-End Test.
8. Demo.

## Repository baseline

- Production skills live under `skills/accounting/`.
- Production plugins live under `plugins/`.
- Runtime exports, logs, credentials, and real accounting data are excluded from Git.

## Technical debt

- `plugins/accounting-slip-bridge/__init__.py` retains trailing whitespace from the approved 2026-08-30 Hostinger snapshot. Keep it unchanged while source parity is required; clean it only in a separately reviewed maintenance change.
