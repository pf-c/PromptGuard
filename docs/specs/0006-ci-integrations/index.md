# 0006. CI Integrations for GitHub Actions and GitLab CI

**Date**: 2026-12-02
**Status**: Accepted

## Summary

This specification defines Phase 6 CI integrations for PromptGuard across GitHub Actions and GitLab CI. It adds automatic CI environment detection, native workflow annotations, Markdown job summaries, and starter workflow templates that pass the SQLite history database between runs as downloadable artifacts. Teams get regression visibility directly in pull requests and merge requests without needing a hosted server or extra API tokens.

## Requirements

**User stories**:
- As a CI operator, I want PromptGuard to detect GitHub Actions and GitLab CI automatically and emit native summaries and annotations so that regressions are immediately visible in the pipeline UI.
- As a security engineer, I want CI summaries and annotations to respect `--store-responses` and escape untrusted text so that sensitive model outputs or workflow command injections cannot leak into build logs.
- As a developer, I want copyable starter workflows for GitHub Actions and GitLab CI plus a live CI workflow in this repository so that teams can adopt PromptGuard in CI quickly and verify every change automatically.

**Acceptance criteria**:
- **AC-1**: `detect_ci_environment` in `src/promptguard/integrations/base.py` inspects standard environment variables (`GITHUB_ACTIONS=true`, `GITLAB_CI=true`, treating empty strings as unset) or an explicit provider override (`"github"` or `"gitlab"`), and returns a frozen `CIEnvironment` dataclass containing `provider`, `commit_sha`, `branch`, `pr_or_mr_id`, `run_url` (formatted as `{server}/{repo}/actions/runs/{run_id}` for GitHub when all three variables are non empty), and `summary_path`, or `None` when not in CI.
- **AC-2**: `promptguard run` uses `detect_git_metadata()` first and falls back to `CIEnvironment.commit_sha` and `CIEnvironment.branch` whenever `detect_git_metadata()` returns `None` or `"HEAD"`, without changing the SQLite `runs` table schema.
- **AC-3**: GitHub Actions integration in `src/promptguard/integrations/github.py` formats a deterministic Markdown job summary from `RunRecord`, optional `ComparisonResult`, and optional `CIEnvironment` (showing `FAIL` in the status header when `strict_flaky=True` and `flaky_count > 0`, rendering `compatible` / `incompatibility_reason` and all comparison deltas, and sorting rows by `(test_id, provider_id)`), emits raw `::error title={title}::{msg}` workflow commands for `FAIL`, `ERROR`, `run.aborted`, or `regression_detected` with zero test failures, emits `::warning title={title}::{msg}` for `FLAKY` (upgrading to `::error` when `strict_flaky=True`), escapes workflow command delimiters (`%`, `\r`, `\n`, plus `:` and `,` in `title=`) and Markdown table characters (`|`, `<`, `>`, and newlines as `<br>`), and redacts `failure_reason` (`REDACTED_FAILURE_REASON`) and omits raw response text and assertion actuals unless `store_responses=True`.
- **AC-4**: GitLab CI integration in `src/promptguard/integrations/gitlab.py` formats a deterministic Markdown summary using the same redaction and escaping rules and overwrites a configurable summary file (defaulting to `<report_dir>/ci-summary.md`, `.promptguard/reports/ci-summary.md`, or `--ci-summary` if provided, creating parent directories first), pairing with `ReportGenerator` JUnit XML output for GitLab Merge Request test report widgets.
- **AC-5**: `promptguard run` supports `--ci` (`auto` | `github` | `gitlab` | `none`, default `auto`), `--no-ci` (fails with `ExitCode.CONFIG_ERROR` if combined with an explicit `--ci` other than `auto`), and `--ci-summary <path>`, validates CI flags before `SuiteRunner.run`, runs the active integration after persistence and comparison, and prints any returned warning messages to stderr while preserving the test suite `ExitCode` if writing a CI summary file raises `OSError`.
- **AC-6**: Starter CI templates exist at `examples/ci/github-actions.yml` and `examples/ci/gitlab-ci.yml` targeting Python 3.13, showing `uv` setup, downloading the latest `main` branch `.promptguard/promptguard.db` artifact as a baseline (tolerating a missing baseline on the first run and gating fork PRs without secrets), running `promptguard run` with `--report-dir`, and uploading the updated SQLite database and reports (`report.json`, `report.html`, `report.junit.xml`) as build artifacts (`when: always` in GitLab CI).
- **AC-7**: A live workflow at `.github/workflows/ci.yml` targets Python 3.13 and runs on pull requests and pushes to `main` to execute `uv run ruff check`, `uv run pyrefly check`, `uv run pytest` (with CI env vars cleared in CLI test fixtures so `--ci auto` does not pollute live job summaries), and a mocked PromptGuard self check suite via a local `http.server` and `OPENAI_BASE_URL` without requiring live LLM API keys.

## Decision

**Chosen option**: Option 1: Environment detection, native CI summaries and annotations, and artifact based starter workflows.

PromptGuard detects the CI environment automatically during `promptguard run`, writes native Markdown summaries and workflow annotations with zero extra API tokens, and provides artifact based starter templates for GitHub Actions and GitLab CI.

**Implementation skills**: `python-best-practices` (local, `.agents/skills/python-best-practices/`) · `python-pytest` (local, `.agents/skills/python-pytest/`)

## Rationale

Reasoning and options: see [rationale.md](rationale.md).

## Feature design

**Data model sketch**:
No SQLite tables or columns are added. All new structures are frozen in memory dataclasses in `src/promptguard/integrations/base.py`:

- `CIProvider = Literal["github", "gitlab"]`
- `CIMode = Literal["auto", "github", "gitlab", "none"]`
- `CIEnvironment` (`frozen=True, slots=True`):
  - `provider: CIProvider` (required)
  - `commit_sha: str | None` (nullable)
  - `branch: str | None` (nullable)
  - `pr_or_mr_id: str | None` (nullable)
  - `run_url: str | None` (nullable)
  - `summary_path: Path | None` (nullable)

**API surface**:

| Function / Option | Location | Key inputs | Key outputs | Auth | Key errors |
|---|---|---|---|---|---|
| `detect_ci_environment` | `integrations/base.py` | `mode: CIMode`, `environ: Mapping[str, str] \| None` | `CIEnvironment \| None` | None (local env) | `ConfigurationError` on invalid mode |
| `format_markdown_summary` | `integrations/base.py` | `run: RunRecord`, `comparison: ComparisonResult \| None`, `env: CIEnvironment \| None`, `strict_flaky: bool` | Deterministic Markdown `str` | None | None |
| `emit_github_integration` | `integrations/github.py` | `run: RunRecord`, `comparison: ComparisonResult \| None`, `env: CIEnvironment`, `strict_flaky: bool`, `stream: TextIO` | Writes raw `::error::` / `::warning::` lines, appends `summary_path`, returns `list[str]` warnings | None | Returns warning on `OSError` or missing `summary_path` |
| `emit_gitlab_integration` | `integrations/gitlab.py` | `run: RunRecord`, `comparison: ComparisonResult \| None`, `env: CIEnvironment`, `output_path: Path`, `strict_flaky: bool` | Overwrites Markdown summary file, returns `list[str]` warnings | None | Returns warning on `OSError` |
| `promptguard run` CLI flags | `cli.py` | `--ci auto\|github\|gitlab\|none`, `--no-ci`, `--ci-summary <path>` | Runs active CI integration after persistence | None | `ExitCode.CONFIG_ERROR` on invalid `--ci` or conflicting `--no-ci` |

**Value sourcing**:

| Action | Value produced / displayed | Source |
|---|---|---|
| CI detection | `provider` | CLI `--ci` / `--no-ci` override, else `GITHUB_ACTIONS=true` or `GITLAB_CI=true` (GitHub first if both set) |
| CI metadata | `commit_sha` | `detect_git_metadata()`, fallback to `GITHUB_SHA` or `CI_COMMIT_SHA` when `None` or `"HEAD"` |
| CI metadata | `branch` | `detect_git_metadata()`, fallback to `GITHUB_HEAD_REF` / `GITHUB_REF_NAME` (GitHub) or `CI_MERGE_REQUEST_SOURCE_BRANCH_NAME` / `CI_COMMIT_BRANCH` / `CI_COMMIT_REF_NAME` (GitLab) when `None` or `"HEAD"` |
| CI metadata | `pr_or_mr_id` | Parsed from `GITHUB_REF` (`refs/pull/<id>/merge`) or `CI_MERGE_REQUEST_IID` (non empty) |
| CI metadata | `run_url` | `f"{GITHUB_SERVER_URL.rstrip('/')}/{GITHUB_REPOSITORY}/actions/runs/{GITHUB_RUN_ID}"` (when all three non empty) or `CI_JOB_URL` |
| GitHub summary | `summary_path` | `GITHUB_STEP_SUMMARY` environment variable (`None` if unset or empty) |
| GitLab summary | `output_path` | CLI `--ci-summary`, else `<report_dir>/ci-summary.md` if `--report-dir` is set, else `.promptguard/reports/ci-summary.md` |
| Summary & annotations | Pass rate, score, counts, test statuses, redaction flag, `aborted` | `RunRecord` (`storage/repository.py`) |
| Summary deltas | `compatible`, `incompatibility_reason`, score/pass/latency/token/flaky deltas, `new_failures`, `recovered_tests`, `added_tests`, `removed_tests`, `regression_detected` | `ComparisonResult` (`reporting/comparison.py`) when baseline exists |
| Annotation & header status | Whether `FLAKY` emits `::error::` and marks summary status as `FAIL` | CLI `--strict-flaky` flag (default `False`) |

**Key invariants**:
- Untrusted model output, raw assertion actuals, and unredacted `failure_reason` strings are omitted (`REDACTED_FAILURE_REASON`) in CI annotations and Markdown summaries whenever `RunRecord.store_responses` is `False`.
- GitHub workflow commands write raw lines to `TextIO` (never via Rich `Console`), escaping `%` as `%25`, `\r` as `%0D`, and `\n` as `%0A` in messages, plus `:` as `%3A` and `,` as `%2C` in `title=` properties.
- Markdown table cells replace `\r\n`, `\r`, and `\n` with `<br>`, escape `|` as `\|`, and escape `<` and `>` as `&lt;` and `&gt;`.
- Empty strings in CI environment variables are normalized to `None` before fallback resolution.
- Failing to write `$GITHUB_STEP_SUMMARY` or `ci-summary.md` never alters the process `ExitCode` determined by `determine_exit_code()`.
- All summary output is deterministic with no wall clock `generated_at` timestamps, and test rows are sorted by `(test_id, provider_id)`.

**Security model**:
- Read only local execution: PromptGuard reads predefined CI environment variables and writes only to local files (`$GITHUB_STEP_SUMMARY` or the local report directory) and `stdout`. No `GITHUB_TOKEN` or `GITLAB_TOKEN` is required by the Python package.
- Starter templates use minimum permissions (`contents: read`, `actions: read` for downloading baseline artifacts).
- Fork pull requests without provider API secrets are gated in `examples/ci/github-actions.yml` (`github.event.pull_request.head.repo.full_name == github.repository`) so they do not fail with `ExitCode.PROVIDER_ERROR` (`3`).

**Configuration required**:
- `GITHUB_ACTIONS`, `GITHUB_SHA`, `GITHUB_REF_NAME`, `GITHUB_HEAD_REF`, `GITHUB_REF`, `GITHUB_STEP_SUMMARY`, `GITHUB_SERVER_URL`, `GITHUB_REPOSITORY`, `GITHUB_RUN_ID`: standard GitHub Actions variables (read only, automatically set by runner).
- `GITLAB_CI`, `CI_COMMIT_SHA`, `CI_COMMIT_BRANCH`, `CI_COMMIT_REF_NAME`, `CI_MERGE_REQUEST_SOURCE_BRANCH_NAME`, `CI_MERGE_REQUEST_IID`, `CI_JOB_URL`: standard GitLab CI variables (read only, automatically set by runner).

**Critical test scenarios**:
- Happy path (GitHub): `promptguard run` with `GITHUB_ACTIONS=true` and `GITHUB_STEP_SUMMARY` set emits `::error::` for `FAIL`, `::warning::` for `FLAKY`, appends escaped Markdown summary, and uses `GITHUB_SHA` when `git` returns `HEAD`, verifies **AC-1**, **AC-2**, **AC-3**, **AC-5**.
- Happy path (GitLab): `promptguard run` with `GITLAB_CI=true` writes `ci-summary.md` alongside `report.junit.xml` when `--report-dir` is passed, verifies **AC-1**, **AC-4**, **AC-5**.
- Security / escaping: a failing test with `store_responses=False` and `::error::` / `\n` / `|` characters in `test_id` or `failure_reason` omits raw responses and escapes command delimiters and Markdown, verifies **AC-3**, **AC-4**.
- Failure case: unwritable `GITHUB_STEP_SUMMARY` path logs a warning to stderr and still exits with the suite's `ExitCode`, verifies **AC-5**.
- Strict flaky & opt out: `--strict-flaky` upgrades `FLAKY` GitHub annotations to `::error::`, and `--no-ci` suppresses CI annotations and summary writes even when `GITHUB_ACTIONS=true`, verifies **AC-3**, **AC-5**.
- Templates & live CI: starter templates in `examples/ci/` and `.github/workflows/ci.yml` parse as valid YAML with expected artifact and check steps, verifies **AC-6**, **AC-7**.

## Build plan

Ordered using a Tracer Bullet approach (end to end thin slice through detection, formatting, and CLI first, then provider emitters, templates, and tests):

1. Implement `CIEnvironment`, `detect_ci_environment`, Markdown escaping, and `format_markdown_summary` in `src/promptguard/integrations/base.py`, satisfies **AC-1**, **AC-3**, **AC-4**.
2. Implement `emit_github_integration` in `src/promptguard/integrations/github.py` and `emit_gitlab_integration` in `src/promptguard/integrations/gitlab.py` and export them from `src/promptguard/integrations/__init__.py`, satisfies **AC-3**, **AC-4**.
3. Wire `--ci`, `--no-ci`, `--ci-summary`, upfront CI flag validation, CI git metadata fallback, and non fatal CI summary warning printing into `promptguard run` in `src/promptguard/cli.py`, satisfies **AC-2**, **AC-5**.
4. Add starter CI workflow templates `examples/ci/github-actions.yml` and `examples/ci/gitlab-ci.yml` targeting Python 3.13 with SQLite artifact download and upload, satisfies **AC-6**.
5. Add `.github/workflows/ci.yml` targeting Python 3.13 and running Ruff, Pyrefly, pytest, and a local `http.server` mocked PromptGuard self check suite, satisfies **AC-7**.
6. Add unit and integration tests in `tests/unit/test_integrations.py` and `tests/integration/test_ci_cli.py` (and isolate CI env vars in existing CLI test fixtures) covering detection, escaping, redaction, error handling, and YAML template validation, satisfies **AC-1**, **AC-2**, **AC-3**, **AC-4**, **AC-5**, **AC-6**, **AC-7**.

## Consequences

**Positive**:
- Zero extra token or permission setup needed for teams to see PromptGuard summaries and failure annotations in GitHub Actions and GitLab CI.
- Reuses Phase 5 SQLite storage, `compare_runs`, and `ReportGenerator` JUnit XML output without duplicating report logic.
- Protects sensitive model outputs by respecting `--store-responses` and escaping workflow command injection vectors.

**Negative / tradeoffs**:
- No automatic pull request or merge request comment posting in this phase; teams wanting inline PR comments must add a separate workflow step using `ci-summary.md` and `gh` or `glab`.
- GitHub Actions artifact download across branches requires `gh run download` (or `actions/download-artifact` with `github-token` and `run-id`) in the starter template, which may skip baseline comparison on first runs or external fork PRs.

**Neutral**:
- `detect_git_metadata()` remains unchanged for local runs; CI environment variables only act as fallbacks when git returns `None` or `"HEAD"`.
