# Verify: PromptGuard Foundation Architecture · spec 0001 · updated 2026-11-26
_Steps derived from spec 0001 acceptance criteria. `/check verify` runs these; `/test` locks the durable ones._

## Commands
- [ ] `uv run pytest` → all unit tests pass (23 passed) → AC-1, AC-2, AC-3, AC-4, AC-5
- [ ] `uv run ruff check src tests` → zero lint errors → AC-1
- [ ] `uv run pyrefly check src tests` → zero type errors → AC-1
- [ ] `uv run promptguard validate <valid.yaml>` → prints valid suite summary and exits 0 → AC-1, AC-5
- [ ] `uv run promptguard validate <invalid.yaml>` → prints exact field path and exits 2 → AC-1, AC-5
- [ ] `uv run promptguard validate <anthropic-seed.yaml>` → prints unsupported seed warning and exits 0 → AC-4
- [ ] `uv run promptguard validate <anthropic-high-temp.yaml>` → prints temperature range error and exits 2 → AC-4
- [ ] `uv run promptguard run <valid.yaml>` → validates suite and exits 3 (Phase 3 not yet available) → AC-5

## Acceptance-criteria coverage
- AC-1 covered by YAML loader, duplicate key check, and strict Pydantic v2 validation tests
- AC-2 covered by 14 variant discriminated union assertion validation tests
- AC-3 covered by hierarchical parameter merge precedence test (`test_case > provider > defaults`)
- AC-4 covered by provider capability warning and error checks (`seed` and `temperature`)
- AC-5 covered by CLI `validate` and `run` exit code and output tests
