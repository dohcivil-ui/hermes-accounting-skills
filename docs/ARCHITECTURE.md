# Architecture

## Staging Google grant

The Staging adapter supports one optional owner-only file at
/data/lekza-staging/state/google-personal.json. It binds the complete
client and refresh credential to the Staging bot and configured base sheet.
Production ignores this file. A present but invalid file blocks fallback.
Keep the original environment unchanged until verification. Check both
pilot books, Drive parents and private transaction tags before activating
the file with an atomic rename. Restart the Staging gateway so cached
clients take the new grant. To roll back, move only the grant out of this
path and restart Staging. Never copy grants into the workspace or Git.

## Single-company release candidate

The live path is opt-in. It has not been installed by merging or building
the candidate. Legacy Production without live bindings retains the existing
controller. A live state directory or LEKZA_LIVE_COMPANY requests company
routing. Invalid owner, bot, ledger or book bindings stop the operation.
Keep the live bot private to its one Telegram owner at the gateway too.

Each deployment serves exactly one book (TSK or TRM). Isolate the bot,
Google grant, folder, spreadsheet, database, signing key, viewer database
and scheduler in separate deployments. Never copy another book's state
or its credentials. Mount a fresh /data volume per container.
The live state directory is /data/lekza-live/state. Its company-books.json
has scope live-v1, bot, owner, owner_check, watch_names and a books mapping
with only the selected company. The watched names identify the other company's bank aliases
for manual review and do not authorize opening its book. Use a nonempty
array of names for watch_names. Optional aliases and bank_names must also
be arrays of valid names. Hold transfers between known accounts even when
both accounts belong to one company. Reject failed Live identity checks
before handing commands or text to the general assistant. Set the live
company and tenant to the same code. Set LIVE_COMPANY on the viewer to
that code (absent means legacy TSK). Both bot tokens must identify the same bot.
Use transactions.db and deliveries.db under that directory. Verify the
intended book, Drive parent, bot identity and ownership against the
deployment inventory separately before activation.

The publisher reads dashboard-origin.txt beside mini-dashboard-signing.key.
Install the exact HTTPS origin without a trailing slash before updating
Staging. The live publisher checks LEKZA_LIVE_DASHBOARD_SHA256 and rejects
the pilot origin. Build a separate viewer with LEKZA_LIVE_BOT_USERNAME
and node miniapp/build.mjs <new-output-directory> --live. Bind LIVE_DB
with the viewer schema, LIVE_BOT_ID, LIVE_VERIFY_KEY and LIVE_OWNER_CHECK.
The owner digest uses SHA-256 over lekza-live-v1/<bot-id>/<owner-id>.
Check that external users, the pilot signer and QA requests are rejected.
Back up the original deployment and verify the rollback tag before cutover.
Do not restore an older ledger over newly confirmed records.

## Owner-only Staging adjustments

The chat controller previews changes for five minutes. Only the owner can
confirm a correction. It preserves the original transaction ID, reference,
amount, date and direction. Each book batches the row, Project_Audit and
Project_Summary. Cross-book changes mark the original row deleted before
moving the tagged Drive object and activating its destination row. No Google
transaction spans both books. SQLite slip_changes fences reporting during
recovery. Use `/job resume` to reconcile the original ticket after an
interruption. Never resubmit the receipt. If identity checks fail, reconcile
the audit, file parent and both books manually before continuing. Keep the
books exclusive to this writer. Refresh the read-only Mini App after changes.

Company reports, project close, PDF and Dashboard compare confirmed IDs
in both directions against the owner's SQLite ledger. The company, project,
date, direction, category and exact satang must match. A discrepancy blocks
publication and close. The recovery writer checks all other rows while
verifying the moving row against its original hash and audit ticket.
Deploy the reader, company routing, job service and exporter together.
Legacy single-book
rows without a company or pilot project are outside that comparison. On read
failure a signed warning updates the status of the last verified snapshot.
If the publisher cannot reach the viewer, the chat warning and displayed
snapshot time are the remaining indicators. The QA table is independent.

Daily scheduled text uses the Bangkok cutoff and a persisted chunk list.
The frozen message and a set of eligible transaction ID hashes are stored
atomically. A row first visible after a completed snapshot appears in the
next daily note even if the write started before cutoff. Older messages
without an ID set use the time-based fallback until the first new snapshot.
The last fully delivered frozen daily message for that destination defines
the previous cutoff. Without such a message the fallback is yesterday at
21:00. Confirmed items from missed dates and subsequent late confirmations
are listed outside today's totals. A partial send does not advance the cutoff.
Late rows are a separate note. Older single-book rows without confirmation
times retain their legacy date behavior. Weekly and monthly totals use slip
dates. OCR metrics count attempted upload and extraction HTTP calls for a
successful ingress. Optional LEKZA_OCR_UPLOAD_THB and LEKZA_OCR_EXTRACT_THB
rates produce an estimate only. Unconfigured pricing stays unknown.

Company slips request the bank reference, amount, transfer date, payer,
payee and memo together using AksonOCR-2.0. After the reference check,
one further request can fill missing or invalid fields. An explicit empty
memo is optional. Recheck duplicate references after enrichment. Recovery
uses the saved result without a fresh call. Only the field names, credit
values, estimate flags and remaining gaps accompany the existing meter.
Receipts prefer creditCost, then usage credits. Without either, successful
jobs show an estimate at 0.25 credits per page (one page assumed for images).
Timeout charges stay unknown. Old receipts have no retroactive breakdown.

## Runtime layout

```text
/data/skills/accounting  <- repository skills/accounting
/data/plugins            <- repository plugins
```

## Slip flow

```text
Telegram image
  -> accounting-slip-bridge pre_gateway_dispatch hook
  -> durable tenant/message and tenant/SHA-256 ingress claim
  -> AksonOCR /api/v1/key-extract for company slips, /api/v2/upload for legacy flows
  -> exact reference guard and perceptual duplicate-candidate check
  -> durable TransactionFlow state created from the existing OCR result
  -> Hermes rewrite with parsed fields and confidence
  -> accounting-transaction-buttons durable Telegram callbacks
  -> user confirmation
  -> Google Drive upload and Google Sheets append adapters
```

`accounting-slip-bridge` is the single OCR owner. `TransactionFlow` accepts an
existing OCR result and does not contain an OCR client or make network calls.

`telegram-clarify-pretty` patches the loaded Telegram adapter lazily. It preserves Hermes callback data (`cl:<id>:<index>`) and falls back to the stock `send_clarify` implementation if the patch cannot complete.

## Components

- `skills/accounting/process-slip-pipeline/scripts/process_slip.py`: command-line AksonOCR adapter used by the image trigger.
- `plugins/accounting-slip-bridge`: gateway hook that selects Telegram media, calls AksonOCR, and rewrites the agent input.
- `plugins/accounting-slip-bridge/ocr_ingress.py`: SQLite-backed pre-OCR
  message/content ledger, OCR claim lease, sanitized result recovery, and
  perceptual duplicate-candidate signals.
- `plugins/accounting-slip-bridge/transaction_flow.py`: SQLite-backed pending state, authorized state transitions, and durable Drive/Sheets checkpoints.
- `plugins/accounting-slip-bridge/google_adapters.py`: production Google REST adapters and the restart-safe save coordinator.
- `plugins/accounting-slip-bridge/telegram_wiring.py`: state-derived Telegram prompts and strict callback identities; it owns no OCR or session state.
- `plugins/accounting-transaction-buttons`: lazy Telegram adapter patch that routes Lekza callbacks and manual text to the durable controller while delegating all unrelated callbacks to Hermes.
- `plugins/telegram-clarify-pretty`: presentation layer for Telegram clarification buttons.
- Other accounting skills: confirmation, CRUD, multi-user context, reporting, and conversational policy.

## Scheduled reporting

`skills/accounting/scheduled-project-report/scripts/run_report.py` is the cron
entrypoint for daily, weekly, monthly and reconcile jobs. Its reporting module reads
the frozen `Projects` and `Transactions` schemas through a read-only Sheets
adapter, calculates all calendar periods in `Asia/Bangkok`, renders Telegram
text plus the required HTML/PDF artifacts, and coordinates delivery through a
SQLite ledger stored outside source control. Monthly PDFs are archived beneath
an environment-configured external root and use an environment-configured
embedded Thai font.

Report runtime paths use layout-aware source boundaries. A local checkout
rejects the resolved repository root and every descendant. The Hostinger
layout rejects `/data/skills` and `/data/plugins` and every descendant while
allowing persistent data beneath `/data/lekza-production`.

The ledger identity includes report type, reporting period, Telegram
destination, artifact/message type, and chunk index. States are
`pending -> delivering -> delivered`. Telegram has no server-side idempotency
key, so an item whose external call has started but has an unknown outcome
remains `delivering` and is not replayed automatically; this prevents duplicate
chunks or attachments and requires operator reconciliation for that rare
ambiguous outcome.

Authorized Telegram users can also request a current-month PDF on demand. This
path reuses the read-only Sheets reader, monthly aggregation, artifact builder,
and Thai PDF renderer, but bypasses schedule gates and delivers only a transient
PDF. Its ledger namespace includes the inbound Telegram message identity, so a
message replay cannot duplicate the PDF or collide with scheduled month-end
delivery and archive identities.

### Closed periods in v0.3.7

Weekly and monthly delivery freezes the project aggregates and chunk limit
in the external delivery ledger. The ledger contains sensitive project and
payee totals and requires the same protection as the book. Each edition
belongs to one destination and period. A daily reconciliation reads the
verified book once and compares closed weeks and months. It ignores empty
project additions, project renames, row order and money formatting. A changed total, count,
project allocation, expense category or top-two payee breakdown creates a numbered
edition. A write transaction checks the previous edition before reserving
another number. Telegram delivery happens outside SQLite transactions.

An unfinished set resumes from the saved aggregate before any newer version.
The existing delivery claims protect each chunk and attachment. An unknown
outcome blocks that set pending review. Original monthly PDFs remain in place.
A private history request recomputes confirmed data with no writes to the
book. A callback replay can only resume its own unchanged request.

## Trust boundaries

- `LEKZA_RUNTIME_ENV` is mandatory and accepts only `production` or `staging`.
  Unknown, empty, and misspelled modes fail before integration side effects.
- `AKSONOCR_API_KEY` and integration IDs come from the runtime environment.
- Real slips and transaction rows belong to runtime storage, not this repository.
- Writes require confirmation from the correct Telegram user.
- Staging OCR requires the incoming Telegram bot, chat, and user identities to
  match explicit staging allowlists before any media download or OCR request.

## Durable transaction state

Phase A stores transaction state in SQLite through
`LEKZA_TRANSACTION_STATE_DB`. The configured path must be an absolute runtime
data path outside source control. Approved upload/cache roots come from
`LEKZA_ALLOWED_UPLOAD_ROOTS`; `LEKZA_MAX_SLIP_BYTES` optionally sets the maximum
source size.

Phase D staging additionally requires an explicit `LEKZA_STAGING_DATA_ROOT`.
The SQLite DB and every upload/cache root must resolve beneath that external
staging root and outside the repository, `/data/plugins`, and
`/data/skills/accounting`.

The operation identity is a UUID `transaction_id`. The tenant-scoped normalized
`reference_no` is the business duplicate key. Every transition checks
`transaction_id`, `platform`, `chat_id`, and `telegram_user_id`, then uses the
stored `version` for optimistic concurrency control.

Supported durable states are:

```text
waiting_project -> waiting_user -> waiting_type -> waiting_category
-> waiting_review -> confirmed_intent -> drive_pending -> drive_uploaded
-> sheets_pending -> confirmed

active external state -> failed -> retry state
interactive state -> cancelled
```

If AksonOCR returns no labeled bank reference, the handoff still creates the
transaction using `transaction_id` as its durable identity. The row explicitly
sets `needs_reference` and Telegram requires authorized manual reference input
before project selection continues. Missing-reference rows are excluded from
the active tenant/reference uniqueness index until a validated reference is
stored atomically. Confirmation and the first external save checkpoint both
fail closed while `needs_reference` is set or the reference is empty.

Only required parsed OCR fields and confidence are persisted. Raw OCR text,
provider responses, API credentials, and customer-sensitive diagnostic data are
not stored by this module. Source images must resolve beneath an approved root,
must not be symlinks, and must pass image type, extension, and size validation.

Before AksonOCR, the ingress ledger checks a hash of the Telegram bot, tenant,
chat, actor, and message identity, then reserves the tenant-scoped SHA-256 of
the validated source bytes under an atomic SQLite claim. Replayed messages,
byte-identical files, concurrent workers, and restarts recover that ledger
entry without another OCR call. Sanitized parsed fields and confidence are
persisted before the transaction handoff, allowing a completed OCR result to
resume after a crash without retaining raw provider text. A claimed entry that
expires before an OCR result is durable is treated as ambiguous and fails
closed rather than spending another OCR request automatically.

The source SHA-256 is also unique on active transaction rows as defense in
depth. A normalized perceptual fingerprint is never a rejection key. It becomes
a duplicate-candidate signal only when combined with reference similarity or
matching amount, date, and counterparty evidence. Candidate transactions remain
distinct and the Telegram review prompt warns the user before confirmation.

Phase B adds production Drive/Sheets adapters without registering Telegram
callbacks or changing OCR ownership. Drive pre-generates and durably reserves a
file ID before upload. Sheets validates all frozen headers and appends the row
with `batchUpdate` only while holding the SQLite single-writer claim.

## Frozen Google Sheets schemas

Column names and order are exact. Adapters fail closed when any header differs.

```text
Transactions: transaction_id, reference_no, date, payer, payee, project_id,
project, type, category, amount, note, confidence, submitted_by, drive_file_id,
slip_url, status, created_at, confirmed_at

Projects: project_id, project_name, customer, status, start_date, created_by,
created_at

Users: telegram_user_id, name, frequent_projects, frequent_keywords,
last_actions, created_at, updated_at
```

`transaction_id` is the external idempotency identity. A Drive retry reuses the
reserved file ID and a Sheets retry recovers the existing row from column A.

Production Python dependencies are pinned in repository-root `requirements.txt`.
Install them on Hostinger with `python3 -m pip install --requirement requirements.txt`.

Sheets duplicate prevention does not rely on developer metadata uniqueness.
The save coordinator atomically persists a transaction-scoped lease owner and
expiry, then commits before any Google request. Only the current owner may scan
or append, and the owner is revalidated immediately before append with enough
remaining lease time to exceed the HTTP timeout. A crashed worker leaves a
short-lived lease; after expiry, its replacement takes ownership and searches
column A for `transaction_id` before deciding whether to append. Leases are per
transaction, so unrelated transactions do not wait for each other's network I/O.

## Telegram callback identity

Phase C callback data is `lk:<transaction-uuid-hex>:<base36-version>:<action>`;
project selections add a deterministic 12-character project token. Payloads are
strictly parsed and remain within Telegram's 64-byte limit. The full transaction
UUID is the callback identity and the durable row version rejects stale buttons.

The Telegram adapter is patched lazily after it is loaded. Every prompt is
rendered from SQLite, and manual input is located by actor and durable entry
mode, so callbacks and manual-entry steps survive process restarts. Confirm and
Retry call the production save coordinator, whose Drive reservation and Sheets
lease make external retries idempotent. OCR remains owned only by
`accounting-slip-bridge`.

After the existing AksonOCR success branch returns parsed fields,
`accounting-slip-bridge` hands that result to the button plugin. A hash of the
Telegram chat, actor, and stable inbound message ID is the durable handoff key,
so replay after restart recovers the same transaction even if the local media
cache path changes. An atomic SQLite
lease records `pending`/`delivering`/`delivered`, owner, expiry, attempt count,
and the delivered Telegram `message_id`. The lease transaction commits before
Telegram network I/O and an expired worker can be replaced after restart. A
delivered prompt is not normally sent again. Prompt delivery metadata does not
increment the callback version.

Telegram provides no true idempotency key. If Telegram accepts a prompt and the
worker crashes before persisting its `message_id`, lease takeover deliberately
uses at-least-once delivery and may rarely produce a duplicate. This favors
recovering a visible prompt over permanently suppressing it.

The button plugin validates that Hermes exposes callable
`_handle_callback_query` and `_handle_text_message` handlers before changing the
adapter class. An incompatible adapter is left untouched and emits an explicit
diagnostic. Company mode reserves `job:` and `hist:` alongside `lk:`. Other callbacks
follow the existing Hermes delegation and owner checks.
