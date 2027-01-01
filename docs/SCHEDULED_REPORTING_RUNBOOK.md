# Scheduled Project Reporting Runbook

This runbook documents a future Hostinger cron installation. Do not install or
enable these entries until the normal release and production deployment gates
have been approved.

## Runtime command

The production source paths are:

```text
/data/skills/accounting/scheduled-project-report/scripts/run_report.py
/data/plugins/accounting-slip-bridge/google_adapters.py
```

The runner accepts one argument from `daily`, `weekly`, `monthly` and `reconcile`.
Weekly runs are accepted only on Sunday in `Asia/Bangkok`. Monthly runs are
accepted only on the actual last Bangkok calendar day, including February in a
leap year.

## Required external configuration

Provide these values through Hostinger runtime environment configuration, never
in Git:

- `LEKZA_RUNTIME_ENV`
- Existing Google OAuth variables used by `accounting-slip-bridge`
- `LEKZA_ACCOUNTING_SPREADSHEET_ID`
- `LEKZA_REPORT_TELEGRAM_BOT_TOKEN`
- `LEKZA_REPORT_TELEGRAM_CHAT_ID`
- `LEKZA_REPORT_TELEGRAM_USER_IDS`: comma-separated Telegram user IDs authorized to request an on-demand PDF
- Optional `LEKZA_REPORT_TELEGRAM_THREAD_ID`
- `LEKZA_REPORT_LEDGER_DB`: absolute SQLite path outside the active source boundaries
- `LEKZA_REPORT_ARCHIVE_ROOT`: absolute monthly-PDF archive root outside the active source boundaries
- `LEKZA_REPORT_THAI_FONT_PATH`: absolute Thai-capable TTF path outside the active source boundaries, such as Noto Sans Thai or TH Sarabun New
- Optional `LEKZA_REPORT_DELIVERY_LEASE_SECONDS`

For a local checkout, the complete resolved Git repository is the source
boundary. On Hostinger, the runtime source boundaries are `/data/skills` and
`/data/plugins`; neither those directories nor any descendant may contain the
archive, ledger, or font. Persistent production paths beneath
`/data/lekza-production` are outside those source boundaries and are allowed.
Restrict the ledger and archive directories to the runtime user.

## On-demand current-month PDF

An authorized user in `LEKZA_REPORT_TELEGRAM_CHAT_ID` can send
`รายงานเดือนนี้ pdf`. This text command was verified in the private Staging
chat on 2026-12-16. The plugin also recognizes `/report pdf` as text, but
the deployed Hermes command router rejected that slash command before it
reached the text handler. Use the Thai command for the pilot.

The response contains the Bangkok current calendar
month from day 1 through today. It uses a message-scoped delivery identity and a
transient PDF, so replaying the same Telegram message is suppressed without
touching the scheduled month-end PDF archive or delivery identity.

## Cron schedule

Preferred configuration when the Hostinger cron implementation supports
`CRON_TZ`:

```cron
CRON_TZ=Asia/Bangkok
10 0 * * * /usr/bin/python3 /data/skills/accounting/scheduled-project-report/scripts/run_report.py reconcile
0 21 * * * /usr/bin/python3 /data/skills/accounting/scheduled-project-report/scripts/run_report.py daily
10 21 * * 0 /usr/bin/python3 /data/skills/accounting/scheduled-project-report/scripts/run_report.py weekly
20 21 28-31 * * /usr/bin/python3 /data/skills/accounting/scheduled-project-report/scripts/run_report.py monthly
```

The monthly command is intentionally scheduled on days 28-31; the runner exits
without delivery unless the current Bangkok date is the month's final day.

If `CRON_TZ` is not supported, first verify that the host cron clock is UTC and
use the explicit UTC equivalents below. Bangkok is UTC+07:00 and has no daylight
saving transition:

```cron
10 17 * * * /usr/bin/python3 /data/skills/accounting/scheduled-project-report/scripts/run_report.py reconcile
0 14 * * * /usr/bin/python3 /data/skills/accounting/scheduled-project-report/scripts/run_report.py daily
10 14 * * 0 /usr/bin/python3 /data/skills/accounting/scheduled-project-report/scripts/run_report.py weekly
20 14 28-31 * * /usr/bin/python3 /data/skills/accounting/scheduled-project-report/scripts/run_report.py monthly
```

Do not use the UTC entries unless the host cron timezone has been positively
verified. Do not enable both schedule variants.

## Revision rollout and history

Before enabling v0.3.7, back up the delivery ledger with SQLite online backup
and verify the archive. Preserve both. On Managed Hermes register one daily
no-agent job at 00:10 Bangkok using the same scoped environment and report
entrypoint as the existing jobs, with argument `reconcile`. Do not add a
second system cron if Hermes handles it. Keep the original three times.
A Git push alone does not install the job or refresh Telegram keyboards.

Each run checks all previously delivered, closed weeks and months and resumes
unfinished v0.3.7 editions. A missed scan is covered on the next run. A period
with no original report is available on demand and is not broadcast. Changes
after the scan wait for the next one. Revisions contain Telegram text, HTML
and Thai PDF. The monthly archive adds -r1, -r2 and so on under a
per-destination hash directory. A new edition is
the full replacement total for that period. Never add it to the original.

For older complete deliveries without snapshots the first pass derives a
baseline from current rows, excluding confirmations timestamped after the
first delivered text chunk. Earlier edits, undated rows and writes that were
invisible during the original read cannot be reconstructed reliably. Compare
such periods manually against the original. Invalid legacy timestamps flag the affected period
without stopping independent periods. Incomplete older deliveries need
operator review. Do not clear the ledger to force resends.

After rollout use /start or เมนู to refresh the keyboard. Choose รายงานย้อนหลัง,
then a year and month, then the whole month or a week ending on a Sunday in
that month. The buttons for the previous week and month are shortcuts. Dates
use Bangkok time. The owner can request fresh copies of closed periods.
The existing รายงาน PDF shortcut still covers the current month.

Rollback to v0.3.6 requires disabling only the reconcile job, restoring the
prior tagged code and refreshing the keyboard. Keep the current databases,
report editions, archives and uploads. Verify new receipts and deliveries
before resuming. Never replace a newer ledger with an old backup.

## Delivery recovery

Normal cron retries skip every `delivered` ledger item. A definitively rejected
Telegram request returns to `pending` and can retry. An interrupted or ambiguous
external call remains `delivering` because Telegram Bot API has no idempotency
key; do not reset it blindly, since doing so can duplicate a message or
attachment. Reconcile the destination and ledger before any manual recovery.

## TSK overnight verification

Install report_watch.py alongside run_report.py from the approved release.
Use a separate no-agent Hermes wrapper with the existing production bootstrap,
company guard and environment. Run report_watch.py with no arguments once
daily at 00:17 Asia/Bangkok and deliver stdout locally. The script sends
one private Telegram summary directly. Use --preview in the private terminal
for a read-only check without a send. The first scheduled check needs a real
00:10 execution. A direct rehearsal cannot satisfy that check.

The watch validates scheduled execution receipts, daily and due period
deliveries, the live SQLite and Sheets owner index and closed-period snapshots.
It reports yesterday by slip date at check time. Confirmations after the
reconciliation read can create temporary differences. Separate history requests
are valid. An extra attempt, an unfinished send or an incomplete log requires
review. The delivery ledger cannot detect messages sent outside this system.

Keep state/watch.db private and persistent across restarts. An ambiguous send
is never replayed automatically. Check the private chat before recovery.
If the host, scheduler, identity binding or Telegram is down, the alert itself
may be absent. Check the local job result on missing notices. For rollback,
pause only the watch job, preserve its database, and revert to v0.3.7.
The four original jobs and the bot do not need a restart.
