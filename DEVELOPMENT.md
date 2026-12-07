# Wearable development workflow

## Product and project map

The wearable helps Anthony follow through on everyday life. He wears it undocked and reviews it after docking. A dock session can connect related recordings to surface decisions, distinguish Anthony's commitments from other people's, and prepare evidence-linked drafts or plans. Uncertain details should be marked **Needs check**. The local dashboard remains usable when Hermes is offline.

The XIAO ESP32-S3 Sense captures audio to microSD and uploads it over local Wi-Fi to Windows intake using signed HTTPS. Intake acknowledges durable segments. The worker stitches, transcribes, and labels speech. After-dock review produces evidence-linked items for the local inbox. Use the [PC runbook](outputs/README.md), [firmware runbook](outputs/firmware/README.md), and [firmware bench checks](outputs/firmware/BENCH-1.4.md) for component details. Keep the existing dashboard design language and hardware requirements unless an assignment explicitly changes them.

## Roles

| Role | Responsibility |
| --- | --- |
| Anthony | Product direction, merge and deployment approval, physical acceptance tests |
| GrokBot Software Engineer | Technical lead and independent reviewer. Recommends priorities, prepares implementation prompts, recommends Codex reasoning levels, and chooses the implementer |
| GrokBot Hardware Engineer | Hardware and electronics decisions |
| Codex | Primary wearable development environment. Implements, maintains architecture and project knowledge, and verifies and integrates external contributions |
| Hermes coding agent | Bounded implementation, including Python fixes, small UI changes, utilities, documentation, tests, and routine maintenance |
| AI ecosystem manager | Hermes configuration and supporting infrastructure |

Hermes coding assignments are separate from the wearable's optional Hermes approval integration.

Check the Hermes approval card against the intended `main` commit before starting wearable work. Editable files are capped at 12,000 bytes each. `dashboard.py`, `app.js`, `style.css`, `worker.py`, `storage.py`, `intake.py`, and `review_inbox.py` stay with Codex.

An owner acceptance test is UTF-8 Python up to 4 KiB. Its cwd is `/work`, the read-only fixture root. Only the task's approved writable files are present, at their repo-relative paths, regardless of which checks are selected. `sys.path` includes `/work` and the parent directories of scoped Python files. Use an assertion that fails on the base and passes on the candidate. Import and syntax errors are test errors and do not establish a failing baseline.

## Hand off work when it helps

Use the existing issue, PR, or assignment channel. One implementer owns a deliverable at a time. Before starting, check existing assignments and open PRs for overlap. A bounded subtask can go to Hermes when its file boundaries and acceptance tests are clear. Keep coupled changes together when splitting them would introduce integration or sequencing risk. Routine work can stay with its assigned implementer through completion.

An outgoing handoff should include:

- Objective, implementer, and branch or base SHA.
- Relevant paths, scope boundaries, and any overlapping assignments.
- Acceptance criteria, synthetic fixtures, and prohibited actions or private inputs.
- Requested return evidence and, for Codex, GrokBot's reasoning-level recommendation if supplied.

A return handoff should include:

- Branch, commit or PR, changed paths, and decisions that affect integration.
- Exact test commands, pass/fail evidence, and checks that remain outstanding.
- Dependencies, migrations, deployment ordering, or compatibility concerns.

Codex compares returned changes with the original requirements, inspects the diff and actual evidence, and reruns focused checks when needed. Resolve discrepancies with engineering evidence and record decisions that future agents need. Use the existing branch and PR practice. Adopt shared naming, ownership, approval, and verification conventions when finalized.

## Verified checkpoint · December 7, 2026, 2:02 AM ET

- Merged main is `e33ce46fcc00b792140e035a4b33cebcf4f3f039` (PR #17). The day workspace redesign is pending review. It adds read-time conversations, Home approval cards, and a Diagnostics drawer with no SQLite schema changes.
- The live PC runs `ec73b049b2678d6bd82229f94e2740dc1ea7b212`, deployed December 7, 2026, at 1:17 AM ET with `work/deploy_wearable.py`. All four scheduled tasks passed verification and rollback was unnecessary.
- The current deployment gate is Anthony's confirmation that the Board A bench test is complete and explicit authorization to deploy. Deploy compatible PC services before any optional 1.4.1 flash. Keep live Hermes task saving gated.
- Preserve the existing roadmap toward reliable day-long capture and a trustworthy local dock-session review. Phone verification on Anthony's iPhone and physical docking acceptance remain owner-led checks.

Update this checkpoint when a merge, deployment, or acceptance result changes what the next implementer should do. Keep detailed test evidence in the associated PR or runbook.
