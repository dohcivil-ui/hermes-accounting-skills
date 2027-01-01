# LekzaWorks pilot

The private browser app and the Telegram viewer have different data sources.
The browser app in web/ supports synthetic local records, draft review,
edits, a user-entered history label, reports and temporary CSV imports.
The private distribution adds the owner-provided hero.png and pilot labels.
Use a separate browser profile for testing. Browser storage is local and
editable by its user. Never use it as a corporate ledger or an audit record.

The Telegram viewer opens via Dashboard in the staging owner's private chat.
It reads a signed, timestamped snapshot from two company books with an
owner-only access boundary. Unrelated records, original slip references,
party names, notes and attachments stay out of the snapshot. A read refresh
retrieves the latest stored snapshot and cannot trigger Google writes.
After five minutes, close and reopen the Mini App to obtain fresh proof.

The Staging QA button opens the same viewer with `?qa=1`. It requires
the same Telegram owner proof. Signed `qa-v1` snapshots are stored separately
in `qa_view`. Apply its additive schema migration before publishing the viewer.
Never send test data as `pilot-v1`. Signed stale events retain the verified
snapshot time and amounts until a newer verified snapshot replaces them.
If Telegram resumes an earlier window, close the Mini App before reopening.
The Worker tests use Node.js 24 with the built-in SQLite module.

## Date filters

Dashboard, list and on-screen reports share the selected basis and range.
The default uses the transaction date. The optional recording day comes
from the time zone aware Sheets confirmed_at value converted to Asia/Bangkok.
The exporter adds only recordedDate (YYYY-MM-DD or null) to each verified row.
There is no ledger migration. Publish a fresh signed snapshot with the new
exporter when deploying the viewer. Older snapshots and entries missing a
usable confirmation timestamp remain visible by slip date and in all-time
totals. The viewer warns about them when filtering by recording day.

Today, trailing seven days and month to date include today in Bangkok.
Previous month and a selected Thai month/year cover the full calendar month.
All-time totals count every confirmed transaction once. Recent entries and
project lifetime details retain all dates. The separate print summary and
scheduled accounting reports keep their original scope.

## Staging project controls

Select a project in Dashboard to see its entire history alongside period
totals. Cash net equals confirmed receipts less confirmed spending. Cash
margin uses receipts as the denominator. Contract result equals contract
value less confirmed spending. Contract margin uses the contract value.
Remaining receipts equal contract value less receipts, with overpayments
shown separately. Entering a value never generates a receipt. The result
only reflects costs already entered. Missing values stay blank.

Use the private bot to confirm each change within five minutes. Text drafts
for project creation and customer edits must be sent first. The bot reloads
the book and rejects stale or replayed confirmations. Close requires a value
and no pending entries. Archive hides closed jobs from the default directory
while preserving all amounts. Restore returns a job to closed status. Deletion
is restricted to active jobs without transaction history, including cancelled
entries. The general bucket is protected. The audit tab retains change history.

Install project_jobs.py with the bridge and use the existing Thai report
font and vendor configuration. Initialize both new tabs with Jobs.refresh
under the staging write lock before publishing a signed snapshot. To roll
back, restore the prior staging bridge, exporter and buttons together with
the prior Telegram viewer version. Retain the summary and audit tabs. Check
closed-job handling before accepting new entries with older code. Preserve
any transactions added after the backup.

## Hosting

Build the Telegram worker with `node miniapp/build.mjs <new-output-folder>`.
The output goes under dist/server/ in the Telegram Site. Bind D1 as DB and
apply schema.sql once via a migration. The deployment contains no user IDs
or tokens in source. Provision PILOT_BOT_ID, PILOT_OWNER_CHECK and
PILOT_VERIFY_KEY in the host's protected environment. The owner digest
binds the bot and user IDs. Keep the Ed25519 export signing key in the
staging state directory with owner-only permissions. Never upload the bot
token or Google credentials. The viewer uses Telegram's published Ed25519
key to check third-party launch data.

For the staging pilot install `sync_staging.py` beside `company_pilot.py` in
`/data/plugins/accounting-slip-bridge`. The staging-only configuration at
`/data/lekza-staging/state/company-books.json` binds owner, bot, owner_check
and books. Each book has name, aliases, sheet and folder. Keep it outside Git.
Validate the destination, private resource ownership and canonical schemas
before enabling it. Each book needs an active ส่วนกลาง project with its ID
derived by company_pilot.project_id. Company and project suggestions use
the payer, payee, caption or note and consistent confirmed history.
A synthetic caption such as `PILOT-01 | โครงการ ทดสอบ A | ค่าวัสดุ` can
bring the user directly to review. Confirming creates a missing project in
the same Sheets batch as its transaction. New confirmations publish a fresh
snapshot. On sync failure rerun the export helper on staging without resending
the slip. The browser refresh button reads only the last stored snapshot.
If access changes, revoke viewer access, rotate the binding and verify the
new identity before restoring service. To roll back the pilot, disable any
snapshot sync, restore only the owner's chat menu to its prior default via
setChatMenuButton, and make the separate viewer Site owner-private.

## Verification on 2026-12-16

- Chrome mobile layout, review, search and conflicting windows passed.
  One synthetic confirmation increased expenses by THB 1 exactly once.
- Telegram Web showed THB 100 income and THB 25 expense under separate
  company filters after one duplicate submission. Net THB 75 matched chat.
  A standalone visit showed no ledger data.
- `node miniapp/test_ledger.js` passed three tests.
- `node miniapp/test_telegram.mjs` passed two tests.
- `python -B -m unittest miniapp.test_sync` passed three tests.
- Repository baseline passed 317 tests with one opt-in live write skipped.
- Telegram Web is verified. Native iOS and Android clients remain untested.
