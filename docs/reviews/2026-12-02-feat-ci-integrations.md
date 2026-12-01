# Review, feat/ci-integrations, 2026-12-02

**Reviewed by**: Antigravity review subagent (author model not specified)
**Scope**: 17 files (8 modified + 9 untracked), branch `feat/ci-integrations` vs `main` (`8d169bd5f60129285d2bd61c4d76a78521c4f626`)
**Verdict**: Changes requested

## Summary
This branch delivers Phase 6 CI integrations for PromptGuard (`src/promptguard/integrations/`), `--ci` / `--no-ci` / `--ci-summary` CLI wiring with git metadata fallback, starter workflow templates (`examples/ci/`), a live GitHub Actions workflow (`.github/workflows/ci.yml`), and unit/integration tests. The core Python integration layer is clean, deterministic, properly decoupled from core execution/storage modules, escapes workflow command injection vectors and Markdown table cells, respects `--store-responses` redaction, and passes `ruff check`, `pyrefly check`, and all 212 pytest tests. However, three major issues should be fixed before merge: the GitLab starter template shares a mutable `pull-push` cache across branches (breaking baseline isolation on protected `main` and polluting baselines across MRs), the live GitHub self-check omits `NO_PROXY` for loopback traffic (reproduced as a 400 failure with `HTTP_PROXY` active) and invokes bare `python` with a blind `sleep 1`, and several new error/security/CLI branches lack test coverage.

## Major

### 🟠 GitLab starter template shares a mutable `pull-push` cache instead of downloading `main`'s baseline artifact, `examples/ci/gitlab-ci.yml:10-15`
**Problem**: `examples/ci/gitlab-ci.yml` configures `cache:` with `key: "promptguard-db-$CI_DEFAULT_BRANCH"`, `paths: [.uv-cache/, .promptguard/promptguard.db]`, and `policy: pull-push`. It does not download the latest `$CI_DEFAULT_BRANCH` job artifact as the baseline.
**Why it matters**: Under GitLab's default protected-branch cache isolation, unprotected merge request branches cannot read caches written by protected `main`, so MR pipelines never receive a baseline for regression detection. Conversely, if cache splitting is disabled or `main` is unprotected, `policy: pull-push` pushes unmerged MR run histories into the shared `main` cache key and creates last-writer-wins races across concurrent MRs, diverging from Spec 0006 **AC-6**.
**Suggested fix**: Keep `.uv-cache/` in `cache:` (or separate cache per ref) and download `.promptguard/promptguard.db` from the latest `$CI_DEFAULT_BRANCH` successful job artifact via the GitLab Jobs API (`$CI_API_V4_URL/projects/$CI_PROJECT_ID/jobs/artifacts/$CI_DEFAULT_BRANCH/raw/.promptguard/promptguard.db?job=promptguard` with `JOB-TOKEN: $CI_JOB_TOKEN`, using Python `urllib.request` since `python:3.13-slim` omits `curl`, and tolerating 404 on first runs).

### 🟠 Live CI self-check omits `NO_PROXY` for loopback traffic, invokes bare `python`, and relies on `sleep 1`, `.github/workflows/ci.yml:38-107`
**Problem**: The mocked PromptGuard self-check step sets `OPENAI_BASE_URL: http://127.0.0.1:18080/v1` without `NO_PROXY=127.0.0.1,localhost`, launches the mock server via bare `python - <<'PY' &` (`.github/workflows/ci.yml:43`) using single-threaded `HTTPServer` rather than `uv run --no-sync python`, and waits a fixed `sleep 1` (`.github/workflows/ci.yml:104`).
**Why it matters**: Running `OpenAIAdapter` against a local `http.server` in an environment with `HTTP_PROXY` set reproduces `ProviderInvalidRequestError: Error code: 400` because `httpx` routes `127.0.0.1` through the proxy unless `NO_PROXY` excludes loopback hosts. In addition, `astral-sh/setup-uv@v5` installs Python for `uv` without guaranteeing a global `python` symlink on `PATH` across runners/containers, and `sleep 1` races slow Python cold starts.
**Suggested fix**: Add `NO_PROXY: 127.0.0.1,localhost` and `no_proxy: 127.0.0.1,localhost` to the step `env:`, start `ThreadingHTTPServer` with `uv run --no-sync python`, and poll `127.0.0.1:18080` readiness in a short loop before invoking `promptguard run`.

### 🟠 Missing test coverage for `ERROR`/`SKIPPED` details, multi-attempt flaky extraction, command injection escaping, and CLI `--ci` options, `tests/unit/test_integrations.py`, `tests/integration/test_ci_cli.py`
**Problem**: Several branching, error-handling, and security-relevant paths introduced in this change are not exercised by tests:
1. `extract_test_failure_detail` (`src/promptguard/integrations/base.py:153-186`), `resolve_ci_status` (`src/promptguard/integrations/base.py:137-150`), and `emit_github_integration` (`src/promptguard/integrations/github.py:53-81`): `ERROR` status (including `sanitize_error_message` on `error_message` and `::error title=ERROR%3A ...::...`), `SKIPPED` status, `run.error_count > 0`, `store_responses=True` fallback when `attempt.failure_reason is None` (lines 174-181) and secret scrubbing inside `failure_reason` (line 173), `FLAKY` with `[FAIL, PASS]` attempts (testing `reversed()` lookup rather than a single `FAIL` attempt), and suppression of the summary-level `Regression Detected` error when `failed_count > 0` or `error_count > 0`.
2. Workflow command injection in `emit_github_integration`: no test passes `::error::`, `\r\n`, `,`, or `:` inside `test_id`, `provider_id`, `suite_name`, or `failure_reason` (`store_responses=True`) directly through `emit_github_integration`.
3. CLI and detection branches: explicit `--ci github`, `--ci gitlab`, `--ci none` (`src/promptguard/cli.py:224-226`), default GitLab summary path `.promptguard/reports/ci-summary.md` (`src/promptguard/cli.py:500`), stderr `"CI warning:"` on GitLab `OSError` (`src/promptguard/cli.py:510-511`), preserving non-`"HEAD"` git commit/branch (`src/promptguard/cli.py:432-435`), `detect_ci_environment("gitlab", ...)`, and `CI_MERGE_REQUEST_SOURCE_BRANCH_NAME` / `CI_COMMIT_REF_NAME` fallback.
**Why it matters**: With pytest configured as the test gate, untested error paths, security escaping paths, and CLI options can silently regress without detection.
**Suggested fix**: Add unit tests in `tests/unit/test_integrations.py` and CLI integration tests in `tests/integration/test_ci_cli.py` covering `ERROR`/`SKIPPED` handling, `[FAIL, PASS]` flaky attempts, workflow command injection characters in `emit_github_integration`, explicit `--ci` modes, GitLab default summary path and stderr warning emission, and preservation of real git metadata.

## Minor

### 🟡 `env.run_url` is interpolated unescaped into Markdown summaries, `src/promptguard/integrations/base.py:213-214`
**Problem**: `format_markdown_summary` escapes `suite_name`, `id`, `branch`, `commit`, `pr_or_mr_id`, and `incompatibility_reason` with `_escape_markdown_inline(...)`, but line 214 interpolates `{env.run_url}` raw.
**Why it matters**: Unexpected `<`, `>`, or newline characters in `CI_JOB_URL`, `GITHUB_SERVER_URL`/`GITHUB_REPOSITORY`, or a caller-provided `CIEnvironment.run_url` can break Markdown structure or inject raw HTML tags.
**Suggested fix**: Format the field with `_escape_markdown_inline(env.run_url)`.

### 🟡 GitHub starter template downloads `main`'s reports alongside `promptguard.db`, `examples/ci/github-actions.yml:48-53`
**Problem**: `actions/upload-artifact@v4` uploads `.promptguard/promptguard.db` together with `.promptguard/reports/*` into `promptguard-history`, and `gh run download` extracts the entire artifact into `.promptguard` without `--pattern promptguard.db`.
**Why it matters**: If a PR run fails early with `ExitCode.CONFIG_ERROR` (`2`) or `ExitCode.PROVIDER_ERROR` (`3`) before `ReportGenerator` writes new files, the `if: always()` upload step (`.github/workflows` starter line 66) re-uploads `main`'s stale report files as the failing PR's reports.
**Suggested fix**: Add `--pattern promptguard.db` to the `gh run download` command in `examples/ci/github-actions.yml`.

### 🟡 Edge-case handling in `extract_test_failure_detail` and `format_markdown_summary`, `src/promptguard/integrations/base.py:153-186, 205-206`
**Problem**: Two small edge cases affect direct callers of `base.py`:
1. A synthetic `TestResultRecord` with `status="ERROR"`, `attempts=()`, and `store_responses=False` falls through lines 164-185 and returns `REDACTED_FAILURE_REASON` instead of `"ProviderError"`.
2. Line 205-206 (`run.git_branch or ...`) treats a stored `"HEAD"` branch string as valid rather than falling back to `env.branch`.
**Why it matters**: Direct library callers passing detached-HEAD `RunRecord` objects or synthetic empty-attempt `ERROR` records receive misleading summary details.
**Suggested fix**: Return `"ProviderError"` when `test_result.status == "ERROR"` before the final `not store_responses` check in `extract_test_failure_detail`, and treat `"HEAD"` as unset in `format_markdown_summary` before falling back to `env.branch` / `env.commit_sha`.

### 🟡 Missing unit tests for summary metadata rendering and file append/overwrite behavior, `tests/unit/test_integrations.py:160-389`
**Problem**: `format_markdown_summary` is never asserted against non-null `CIEnvironment` metadata (`pr_or_mr_id`, `run_url`, branch/commit fallback), `recovered_tests`/`added_tests`/`removed_tests`, or `score=None` (`"n/a"`). Additionally, `emit_github_integration` is not tested appending to a pre-existing `GITHUB_STEP_SUMMARY` file, and `emit_gitlab_integration` is not tested overwriting a pre-existing `ci-summary.md` file.
**Why it matters**: File-mode regressions (such as overwriting `$GITHUB_STEP_SUMMARY` instead of appending) or `None` formatting bugs would not be caught.
**Suggested fix**: Extend `tests/unit/test_integrations.py` with assertions for `CIEnvironment` summary metadata, all comparison list sections, `score=None`, GitHub summary append preservation, and GitLab summary overwrite behavior.

## Nits
- ⚪ `src/promptguard/integrations/github.py:86-90`, when `regression_detected` triggers with `failed_count == 0` and `error_count == 0` due to a `PASS`→`SKIPPED` transition (`new_failures` non-empty while `average_score_delta == 0.0`), the annotation message reports only the score delta rather than mentioning `new_failures`.
- ⚪ `tests/unit/test_cli.py:19`, `tests/integration/test_runner.py:37`, `tests/integration/test_persistence_reporting_cli.py:27`, `_isolate_ci_env` is copy-pasted across three test modules and deletes only 3 CI env vars instead of the full GitHub/GitLab env var set cleared in `tests/integration/test_ci_cli.py:44-62`.
- ⚪ `src/promptguard/integrations/base.py:120-135`, `escape_markdown_cell` does not escape literal backslashes (`\`), so values ending in `\` or containing `\|` can interfere with Markdown table column pipes, and `_escape_markdown_inline` does not escape backticks inside inline code spans.
- ⚪ `docs/scope/scope.md:7-9`, whitespace padding changed slightly on the three existing `done` table rows.

## Strengths
- Clean module boundaries matching `AGENTS.md`: `integrations/` consumes `RunRecord` and `ComparisonResult` without touching `core/`, `providers/`, `execution/`, or `storage/` schemas.
- Careful separation between Rich console output and raw GitHub workflow commands (`stream=sys.stdout`), with proper property/message percent-encoding (`%`, `\r`, `\n`, `:`, `,`) and Rich `escape()` on stderr CI warnings.
- Deterministic summary generation (sorted by `(test_id, provider_id)`, no wall-clock timestamps) that enforces `--store-responses` redaction and preserves the test suite `ExitCode` on `OSError`.
- Proactive CI environment isolation in existing CLI test suites so running `pytest` inside GitHub Actions does not trigger `--ci auto` or pollute live job summaries.

## Test coverage
- Executed `uv run --no-sync ruff check`, `uv run --no-sync pyrefly check`, and `uv run --no-sync pytest -q`: all checks passed (`212 passed in 84.42s`, `0 errors` in Pyrefly).
- Covered: `detect_ci_environment` (empty-string normalization, GitHub precedence, GitLab variables, invalid/none mode), `format_markdown_summary` (determinism, row sorting, redaction, Markdown cell escaping, strict-flaky header), `emit_github_integration` (`FLAKY` warning/error upgrade, `aborted`, zero-failure `regression_detected`, missing `GITHUB_STEP_SUMMARY` warning, `OSError` exit-code preservation), `emit_gitlab_integration` (write + `OSError` warning), CLI flags (`--no-ci`, conflicting `--no-ci --ci`, invalid `--ci`, `--strict-flaky`, `--report-dir`, `--ci-summary`, git `"HEAD"` fallback), and YAML validity of all three workflow files.
- Untested: `ERROR` and `SKIPPED` failure details, multi-attempt `[FAIL, PASS]` flaky detail extraction, `failure_reason=None` assertion fallback, secret scrubbing in `extract_test_failure_detail`, workflow command injection inputs on `emit_github_integration`, explicit `--ci github|gitlab|none` CLI flags, GitLab default `.promptguard/reports/ci-summary.md` path and CLI `OSError` warning, preserving non-`"HEAD"` git metadata, `CIEnvironment` summary metadata rendering, and append/overwrite file semantics.
