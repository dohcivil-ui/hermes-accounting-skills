# Lekza Master Roadmap

## Company pilot checkpoint — 2026-12-16

The G2 rollout is a separate acceptance track within this roadmap. It does
not establish completion of all the numbered phases below.

- Verified on Staging with synthetic data: Telegram slip review, one expense
  confirmation, SQLite/Sheets/Drive reconciliation, project totals, category
  follow-up and delivery of a Thai current-month PDF on request.
- Tested locally: income and expense across two projects, scheduled daily,
  weekly and month-end output, replay suppression and duplicate ID rejection.
- Verified the owner-only Telegram dashboard and both pilot filters against
  a signed staging snapshot. Audited corrections, the transfer hold and
  the daily cutoff have local regression coverage. Isolated Google correction,
  close, Telegram test delivery, PDF and browser snapshot checks passed.
  The Staging QA move survived a lost Drive response. The signed Telegram
  Web view retained verified totals during a mismatch and recovered on refresh.
  Check the QA button on a native phone before approving cutover.
- Verified separate staging books and folders, same-named projects, caption
  routing, confirmation, cross-company duplicate suppression, similarity
  warnings and dashboard refresh. Both company filters agree with chat totals.
- Verified all six main-chat shortcuts on Telegram Web, including PDF delivery.
  Check keyboard visibility and recovery with เมนู on native phone clients.
- Staging exposes contract values, lifetime results and PDF export. Verified
  a cancelled value preview and preservation of both company books. Confirmed
  create, value, close, reopen, archive, restore and empty-job deletion
  passed in a disposable Staging book.
- Keep synthetic records away from real accounts. Confirm project ownership,
  arrange durable Google authorization and test representative redacted slips.
- Daily delivery arrived once at 21:01 Bangkok on the pre-update build.
  Verify the updated daily cutoff on its next scheduled run. Sunday and
  month-end deliveries remain follow-up checks.
- Production routing, owner verification, signing keys and a dedicated
  Dashboard endpoint need a separate cutover review. Never reuse pilot
  bindings for the live bot.
- Review the full candidate and its rollback, then follow the release policy
  before any Production deployment. Preserve historical transactions on rollback.

## Roadmap gates

- Phase 0 establishes the approved Hostinger runtime snapshot as the baseline for the initial sync.
- From Phase 1 onward, Hostinger is the deployed runtime and the approved GitHub `main` branch is the code source of truth.
- The MVP delivery track required before the presentation is Phase 2 through Phase 8 inclusive. Phase 2–7 must be accepted before the Phase 8 demo is considered ready.
- Phase 9 and Phase 10 must not begin until Lekza Production is stable. Future-product work must not expand the MVP scope.

## Phase 0 — Stabilize Current Runtime

- Capture the Hostinger Managed Hermes snapshot.
- Sync the runtime source into GitHub.
- Establish and verify the source-of-truth baseline.

## Phase 1 — Project Foundation + Codex Workflow

- Establish `AGENTS.md` and foundation documentation.
- Use branch and pull-request review gates.
- Establish the baseline Test Harness.
- Treat Hostinger as the runtime environment.
- Treat GitHub as the code source of truth after the baseline sync is approved.

## Phase 2 — Accounting Core MVP

- Telegram buttons.
- AksonOCR integration.
- `Projects`, `Users`, and `Transactions` data flows.
- Per-user pending state.
- Confirm flow.
- Duplicate `reference_no` prevention.
- Google Drive slip upload.
- Populate `Transactions.slip_url`.
- Transactional save verification.

## Phase 3 — Project / Job Management

- Create and edit Job.
- Close Job.
- Reopen Job.
- Archive Job.
- Delete only a Job with no history.
- Maintain the `Project_Summary` sheet.
- Report Revenue, Expense, Profit, and Margin.

## Phase 4 — AI Assist

- Suggest the likely Job.
- Suggest an accounting category.
- Detect anomalies.
- Detect missing data.
- AI proposes; a person confirms.
- AI must never guess accounting numbers.

## Phase 5 — Job Closing + Reports

- Summarize income and expenses.
- Close Job.
- Generate a Job summary PDF.
- Preserve correct Thai text rendering.
- Embed a Thai font.
- Validate the rendered output before delivery.

## Phase 6 — Cost Meter

- Track OCR requests and credits.
- Track AI tokens.
- Calculate cost per slip.
- Calculate cost per Job.
- Report monthly cost.

## Phase 7 — Production Hardening

- Build the End-to-End Test Harness.
- Verify failure and retry behavior.
- Define rollback procedures.
- Automate secret scanning.
- Add a deployment smoke test.

## Phase 8 — Demo / Presentation

- Prepare a 5–10 minute demo.
- Demonstrate Telegram → OCR → Confirm → Drive → Sheets.
- Demonstrate Project Summary → Close Job → PDF.
- Present Architecture, Cost, and Business Value.

## Phase 9 — Productization

- Develop Hermes Contractor Thai — SME Starter.
- Create a Golden Template.
- Support customer configuration.
- Build an installer.
- Introduce provider adapters.
- Package the reusable Test Harness.
- Allow AI/OCR provider selection by budget.

This phase is locked until Lekza Production is stable.

## Phase 10 — AI Back Office (Future)

- Secretary Bot.
- Sales Documents Agent.
- Mail Agent.
- Document Agent.
- Task Bus / Orchestration.
- Google Drive Office.
- Email automation.

This phase is locked until Lekza Production is stable and Phase 9 has passed its own review gate.
