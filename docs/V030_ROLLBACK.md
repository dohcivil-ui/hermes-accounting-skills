# Lekza v0.3.0 cutover and rollback review

Reviewed 17 December 2026, Bangkok time. No Production changes were made.

## Evidence and decision

- The last deployed baseline is recorded as v0.2.0. Its annotated tag and
  the published prerelease v0.2.0-rc.12 both resolve to main commit
  `27f5480e26b3fc274d7fd5e5dfa063e8fcde482d`. The previous stable v0.1.0 lacks
  the transaction store and scheduled ledger. Do not deploy it over these data.
- The read-only Production inventory covered all 22 tracked runtime paths
  under the three accounting-related plugins and accounting skills. All 21
  other files matched the tag after CRLF normalization. Only line 32 of
  `skills/accounting/process-slip-pipeline/SKILL.md` differed. It addresses
  duplicate references. Replacing the line in memory reproduced the tag hash.
  The extra instruction requires respecting duplicate locks and forbids
  processing or saving handled events again. The candidate now says this
  explicitly. The existing tag keeps its original wording. Both runtimes
  passed replay before OCR, duplicate reference before Drive, identical
  input and concurrent single-row Sheets tests. A private review copy was
  reconstructed and matched against the full deployed file digest. Keep
  it outside the release archive. Do not overlay it on tagged code.
  Neither live company configuration nor a live data root was active.
- With separate owner approval, the [stable v0.2.0 Release](https://github.com/dohcivil-ui/hermes-accounting-skills/releases/tag/v0.2.0)
  was published at 17:50 Bangkok time from the unchanged tag. The prerelease
  remains separate. The downloaded ZIP passed CRC and SHA-256 verification.
  All 22 files matched both the manifest and the tagged Git blobs byte for byte.
  Record this URL, commit, artifact hash and recovery owner in the next release notes.
- The recovery archive `lekza-runtime-v0.2.0-27f5480.zip` contains only the tagged runtime files.
  Extract it into a new empty directory and verify all 22 paths with the
  per-file manifest. Reject missing, modified or additional runtime files.
  Never unpack over the active installation. The archive SHA-256 is
  `c95a798be6e4dbfaa0a1cbad9a5246d72a7c28864017b8b6de11dd145590a7da`.
  The SHA-256 of `SHA256SUMS` is
  `fb961c44b156136d705a59cdbef0e0e8b745d871c8cd98949470a2a78363d947`.
- Three clean runs of the unchanged v0.2.0 suite each passed 256 tests
  with one opt-in Google write skipped. A plain archive lacked the Git marker
  required by the checkout-path guard test. The candidate and prior SQLite
  stores opened an isolated copy containing pre- and post-change records.
  WAL backup integrity, reference and image uniqueness, retained company and
  project fields, delivered replay suppression, an uncertain send and daily
  ID preservation passed. A pre-change snapshot alone dropped the later row.
  This establishes storage compatibility only. Legacy reporting does not
  implement scoped corrections or multi-book routing.

## Before switching the bot

1. Verify the approved tag on main, the separate fallback Release, private
   owner, bot identity, TSK tenant, destination, book, Drive parent and OAuth
   refresh. Verify the dedicated viewer, origin, signing key and owner proof.
   Reject QA, pilot signatures and other accounts. Never reuse pilot credentials.
2. Inventory the old code, protected configuration, gateway, menu, webhook
   or polling mode, report schedules, delivery destination and viewer version.
   Record hashes, paths, permissions and time privately. Keep the old service
   available for recovery. Confirm its Google access independently.
3. Pause intake, scheduled sends and publishing. Drain writers, settle pending
   corrections and investigate uncertain external sends. Capture SQLite online
   backups of both state and delivery databases with integrity checks. Preserve
   Sheets, Drive file bindings, correction history and source images. Match
   IDs both ways, confirmed totals and delivery keys. Test restoration off-host.
4. Start only one consumer. Confirm owner-only access, TSK filters, a read-only
   balance query, latest signed snapshot and next Bangkok report slots. Keep
   writes closed on any discrepancy. Record smoke results and time.

## Recovery

1. On wrong ownership, duplicate posting, failed reconciliation, failed refresh
   or an unusable bot, stop the new consumer, writers, publisher and schedules.
   Preserve the failure state and take fresh verified backups before any restore.
2. For a viewer-only failure, disable its menu and sync or restore its own
   previous compatible version. Keep the audience and owner checks intact.
   Staging viewer v5 is a fallback only for the Staging viewer.
3. For a runtime failure, restore the approved previous stable tagged artifact
   and its matching protected configuration, menus and disabled schedule state.
   Leave the live ledger and files intact. Never attach the pilot book, copy
   a WAL database as a bare file or overwrite post-cutover rows with old data.
4. If any writes occurred, reconcile the delta and audit records on a copy
   first. Check file ID, parent and private tags, project, company, amount,
   transaction state and confirmed counts against Sheets. Preserve sent and
   unknown delivery keys. Do not replay unknown sends. Keep the accounting
   path paused if the previous runtime cannot safely represent a change.
5. Recheck identity, access denial, balances, duplicate guards, snapshot time
   and scheduled delivery state. Restore only previously enabled jobs after
   validating destinations. Record version, timestamps, data checks, smoke
   results, unresolved differences and the decision to reopen or remain paused.
