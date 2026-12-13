# Issue #190 — UCI-format LoRA experiment

This experiment is restricted to producing exactly one UCI move. It does not train
strategy, Elo, Passkey answers, production behavior, or the arena roster.

## Dataset v2 — Elimination Chess

The local generator uses the Arena's EliminationBoard and explicit variant
reconstruction via board_for_variant. It creates 600 self-authored CC0-1.0 examples
(500 train, 50 validation, 50 test), with independent seeded game groups,
global board-layout and side-to-move deduplication, and bounded playouts.
The full FEN preserves en passant even when standard check legality would hide
a variant-legal capture. Legal move lists are complete for the Arena variant;
terminal positions are excluded. The label is a seeded legal move, not an
engine-best move. Each split includes check and king-capture opportunities.

The v2 manifest binds exact dataset bytes, SHA-256, generator and rules source
hashes, variant, prompt schema, split seeds and the superseded v1 digest.
The historical v1 remains in Git history, not as a second live dataset.
V2 is local and unpublished. The small validation/test splits are not proof
of statistical independence or generalization.

The logical chat contract uci-elimination-messages-v1 provides a system
instruction, user JSON with variant/FEN/complete legal_moves, and an assistant
message containing exactly the target UCI move. The backend must apply the
pinned tokenizer's supported chat template and reject truncation, not silently
drop input moves or the target.

There is one configuration and one separate adapter name per model:
SmolLM2-360M-Instruct, Qwen2-0.5B-Instruct, and Qwen2.5-0.5B-Instruct.
Configurations bind dataset ID, SHA-256, variant and prompt schema. The original
LoRA parameters and 4-bit option are candidates, not verified backend support.
Training is disabled; model_revision and tokenizer_revision are intentionally
null until separately approved preflight pins immutable upstream revisions,
checks actual licenses (expected Apache-2.0), tokenizer template, sequence
length and backend resources. These fields are a source contract, not an
implemented training gate; #450 must enforce them before execution.

## Publication boundary

HF publication is OFF. A later authorized stage must qualify a repository-scoped
Trusted Publisher for an existing approved dataset repository, main and a
dedicated trusted workflow, with immutable version paths, a narrow file
allowlist, conflict-safe commit and SHA-256 readback. No upload or OIDC from PRs
or forks, no weights/checkpoints/secrets, no paid fallback and no HF Jobs.
This change implements neither the publisher nor a training backend.

## Required execution evidence

For each model, record a baseline and an adapter A/B report on the immutable test
split: exact-single-UCI rate, legal-move rate, extra-text rate, empty rate, and
latency. Record both raw generation and the runner/GBNF constrained path separately.
Do not report a constrained parser extraction as raw-model behavior. Do not publish
base weights or adapters without license, size, and owner approval.

## Current status

Dataset and configuration preparation only. No base weights, adapter, inference result, production
change, roster change, or deployment is included in this commit.
