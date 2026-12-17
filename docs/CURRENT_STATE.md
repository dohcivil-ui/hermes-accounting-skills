# Current State

## Mobile layout and rollback checks on 2026-12-17

Telegram Staging viewer v6 uses the QA fixture date consistently for
the header and all period filters. The normal viewer retains Bangkok time.
The isolated viewer passed width checks at 360, 390 and 430 CSS pixels.
Telegram Web showed the two confirmed QA rows, the correction history,
the closed job amounts and zero in the original company. The normal
Dashboard remained separate and agreed with the bot after the update.
This does not verify a native phone session.

The [rollback review](V030_ROLLBACK.md) records the read-only inventory,
the reviewed duplicate-lock reminder, the verified recovery archive and
the synthetic SQLite drill. Production remains unchanged. The owner approved
the [stable v0.2.0 fallback](https://github.com/dohcivil-ui/hermes-accounting-skills/releases/tag/v0.2.0).
All 22 files downloaded from the release matched the existing tag.

## Staging checks on 2026-12-17

Six runtime files from 13bb96a were installed after both SQLite backups
passed integrity checks. The two books were unchanged and the signed
snapshot was accepted. Isolated daily, Sunday, month-end, missed-day and
cutoff race runs passed with replay suppression. Telegram reconnected
after restart and the expense shortcut returned the intended company.
The WebUI logged a handler startup timeout. The terminal and workspace
were accessible again. In Telegram Web, the monthly expense agreed with
the signed Dashboard. The company filters isolated the confirmed row and
the combined view counted it once. All three schedules were enabled.
Check the scheduled delivery and native Telegram separately.

The separate Personal grant can now read both pilot books and the existing
Drive resources after Picker selection. Both folders allow uploads. The
temporary Picker key was removed. SQLite, the two books and the original
app's private Drive tag agreed. The Personal app received the matching
private tag only for the confirmed file after identity and parent checks.
Unmatched files were left alone.

Staging now uses the Personal grant with the adapter from 482851e.
After restart, the scheduled reader refreshed the grant and read both
books. The isolated replay, missed-day, cutoff, PDF and reconciliation
checks passed again. The WebUI logged another handler startup timeout,
but the Telegram expense shortcut returned a fresh reply. Reopening an
expired Mini App session through Dashboard restored access. A signed
export at 16:55 Bangkok matched the reply and isolated the two companies.
The actual 21:00 delivery and native mobile check remain open.
Production is unchanged.

## Staging reconciliation on 2026-12-16

The daily job scheduled at 21:00 Bangkok was delivered once at 21:01.
Telegram Web, the delivery ledger and scheduler status agreed. This run
predated the update below. The new cutoff logic still needs a scheduled run.

Staging now runs the correction and reconciliation changes. Both SQLite
backups passed integrity checks before installation. Nine runtime files
matched the expected previous revision and were backed up. Both pilot books
retained their Projects and Transactions ranges. After restart, the owner
chat and signed Dashboard showed the same expenses without QA rows.

An isolated Staging run with synthetic input and real Google APIs lost
the Drive response after a move. Reads were blocked until resume completed.
One expense remained, the original file ID was retained, both audit events
were unique and a second confirmation was refused. Telegram Web opened
the owner-only QA view on viewer version 5. The source had no counted rows.
The destination showed the income, expense, Thai correction history and
closed result. A signed QA warning retained the last good totals and time.
Refreshing after a valid publication cleared it. Native phone testing is
still outstanding.

The installed runner passed isolated daily, Sunday and month-end checks
with a capture sender, including suppression on replay. A missed-day
simulation carried a late 2,500 THB item exactly once outside current totals.
Staging still uses its existing Google grant. The Personal client could
not read metadata for either pilot folder or the three existing files.
Keep the existing grant until access and private file tags are verified.

## Candidate review on 2026-12-16

An isolated Staging QA book exercised create, customer, value, close,
archive, restore, reopen, loss, overpayment, empty-project deletion and
confirmation replay. Eleven actions and two synthetic transactions were
verified. Neither pilot book's Projects or Transactions range changed.
The active schedules and simulated calendar gates were checked. Actual
scheduled delivery is a separate check. Manual PDFs do not prove it.

The initial PR checks used test doubles for Google. Three consecutive
runs each passed 344 repository tests with one live write skipped, four
Mini App export tests and eight Node tests. All Worker builds matched.
The correction test used real SQLite, simulated Sheets and Drive, Telegram
rendering, signed-view input fixtures and extraction from a locally generated
Thai PDF. The changes are still under review.

An isolated follow-up used a separate Personal client, two new Google
Sheets books and two Drive folders. A local controller with synthetic OCR
confirmed an expense in Alpha, then moved it to Beta and changed the
project and category. Both audits matched. Repeated confirmation was
rejected. Drive retained the original file ID. Readback showed zero active
rows in Alpha and two in Beta. Closing Beta with a 100,000 contract, 60,000
received and 70,000 spent yielded -10,000 cash, 40,000 outstanding and
+30,000 against recorded costs. This is not a final profit estimate.

The Staging bot delivered the generated caption and PDF once to its
private owner chat via a QA sender. Telegram Web showed the same totals
and the downloaded PDF matched byte for byte. Chrome rendered the Mini
App from an isolated readback snapshot. This did not exercise the deployed
correction handler, hosted sync or native phone. No pilot slot was replaced.
The new client's Drive folder list contained only the two QA folders.
Keep the current Staging authorization until existing file access and
reconciliation have been verified with the replacement client.

## Staging verification on 2026-12-16

The v0.3.0 staging candidate adds project management and contract values.
Backed up code, both books' Projects and Transactions ranges and the SQLite
database before installation. SQLite integrity passed. Both books now have
Project_Summary and Project_Audit. Projects and Transactions matched their
pre-install snapshots. Signed export succeeded. After the staging restart,
Telegram Web opened a synthetic value preview, cancelled it and showed the
value still unset on reopening. The historical project had no delete action.
The owner received a project PDF and the chat summary agreed with Dashboard.

Three consecutive runs after integrating the existing PDF vendor loader each
passed 334 repository tests, four export tests and seven Node tests. One
opt-in live Google write was skipped each time. Each Worker build matched
the Telegram pilot deployment. The full close, restore and deletion paths
were exercised with test doubles. No existing job was closed or deleted.
Keep this candidate on Staging pending the outstanding checks in ROADMAP.md.

### Earlier company checks

At the end of the pilot check, the two synthetic entries described below
were removed from the active books. A private SQLite backup passed integrity
checks and both transaction sheets were backed up and compared before any
changes. Only the matched rows were cleared. SQLite retains both IDs as
cancelled for duplicate protection. The remaining confirmed record matched
its backup, Drive folder, and sheet link. The refreshed Telegram dashboard
agreed with both books separately and together. Test project definitions and
historical test files were preserved.

Two owner-only staging spreadsheets and two private slip folders are active.
Each book has a general project and company-scoped project IDs. The same
synthetic project name in both books resulted in independent balances.
The legacy shared workbook and its history were left in place and excluded
from the company dashboard and reports. SQLite holds the shared staging
duplicate index. No production resources were changed.

On Telegram Web, two synthetic images with captions went straight to review.
After confirmation the first book showed THB 100 income. Resending its image
under the second company triggered a duplicate response. The second image
had a similar layout and different details. It raised a warning, then recorded
THB 25 expense after review. The bot query and Dashboard both returned two
confirmed entries, net THB 75. Each company filter showed one entry.
The signed snapshot excludes party names, original references and attachments.
The read endpoint checks Telegram signature, freshness and owner identity.
The standalone browser prototype still uses only local data.

The private staging bot now displays a persistent Telegram reply keyboard
below the chat input. Start opens it for the pilot owner. After reloading
Telegram Web all six buttons were still visible. Clients control keyboard
visibility. Dashboard remains available.
All six buttons were clicked in Telegram Web. The slip button showed attachment
instructions. Recent entries, monthly income, monthly expenses and projects
agreed with the two confirmed synthetic entries. The new Thai monthly PDF
opened with one entry per company, THB 100 in, THB 25 out and THB 75 net.
The SQLite counts were unchanged before and after the six checks, with no
saves in progress. The reply keyboard has not been verified on a native phone.

The staging slip bridge parses Thai month names and Buddhist or Gregorian
years. Missing or conflicting dates offer two explicit Bangkok date choices
and manual input. A pending draft advanced to company selection after date
recovery without confirmation.

Staging now matches normalized bank display names and private aliases against
the two books. It proposes direction from the matched side of the transfer,
then uses the caption, OCR note and consistent confirmed partner history.
General and Other are review defaults for missing project and category.
The owner can change either independently. An existing draft reached review
in Telegram Web without a duplicate or confirmation. Both directions were
checked for both books without live writes. Local tests passed 326 of 327,
with the opt-in Google write skipped.

Hermes cron jobs are active for 21:00 daily, Sunday 21:10 and the last
calendar day at 21:20 Bangkok time. The monthly wrapper runs on days 28–31
and the report gate checks the actual last day. A daily off-hours run initially
lacked the bot credential. The wrappers now use the existing local bot setting
if absent. An off-hours daily retry passed. Scheduled delivery at the target
times still needs observation. Google OAuth remains in Testing.

Before the Start and date changes, 319 of 320 tests passed with the live Google test skipped.
The six company integration tests passed again on the staging host before
activation. The separate Mini App suite passed ten tests.

### Earlier shared-ledger check

The private Telegram test account submitted one synthetic expense, reviewed the
extracted amount, date, reference, parties, project and category, then confirmed
once. The SQLite record, Transactions row, Drive object and slip URL matched.
All three stores showed a single copy for this test. No duplicate live request
was issued. Monthly reporting changed from zero to one expense.

After a staging-only update and restart, the current-month PDF opened in
Telegram with Thai labels and the correct totals. A project query and category
follow-up agreed with the PDF. This check preceded activation of pre-OCR
duplicate suppression and the two staging books.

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
