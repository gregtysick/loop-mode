# Roadmap and verification

## Phase 1 — Native-first Codex workflow

Scoped internal functional qualification has been completed: native activation, automatic continuation, real blocker detection, supported same-goal pause/correction/resume and verified completion. Owner or host intervention may be needed. Practical efficiency remains unproven.

This public edition is a newly written overview and design reference, not the private workflow implementation or raw qualification evidence.

## Phase 2 — Loop Monitor

Proposed: local read-only status, timeline, usage and evidence checkpoints, floating window, and suspected-stall alerts. Validate observation before adding automation. See [monitor design](monitor-design.md).

## Phase 3 — Intervention and recovery

Proposed: qualify supported native pause/resume, remove redundant checks, and resume eligible work after verified correction and authority. No independent replacement engine.

## Phase 4 — Additional runtimes

Qualify Hermes and other native surfaces separately. A shared thin router can select runtime-specific workflows.

## Publication

Documentation-first portfolio project. Executable monitor, public skill package, supported versions, installation, licensing and distribution are not finalized. No raw private logs or operational records are included. Public visibility alone does not grant an open-source license.
