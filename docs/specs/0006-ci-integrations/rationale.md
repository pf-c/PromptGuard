# 0006. CI Integrations Rationale

## Context

PromptGuard now supports deterministic test execution, assertion scoring, local SQLite run history, baseline regression comparison, and JSON/HTML/JUnit XML report generation. To fulfill Phase 6 of the roadmap in `AGENTS.md`, engineering teams need first class support for running PromptGuard inside GitHub Actions and GitLab CI.

Three constraints shape the design. First, `AGENTS.md` requires CI execution to work with local SQLite persistence and downloadable database artifacts, with no hosted PromptGuard service. Second, CI runs often use shallow or detached HEAD checkouts where `git rev-parse` returns `HEAD` instead of a branch name, and untrusted model outputs must not leak into logs or inject workflow commands. Third, CI integrations must work reliably on pull requests (including forks with restricted permissions) without failing the test run if summary formatting encounters a filesystem error.

## Options considered

### Option 1: Environment detection, native CI summaries and annotations, and artifact based starter workflows

PromptGuard detects GitHub Actions and GitLab CI from standard environment variables (`GITHUB_ACTIONS`, `GITLAB_CI`), emits native stdout workflow annotations and local Markdown summaries (`$GITHUB_STEP_SUMMARY` and `ci-summary.md`), and provides copyable starter YAML templates that pass `.promptguard/promptguard.db` between runs via downloadable CI artifacts (basis: `AGENTS.md` CI artifact requirement and GitHub Actions workflow commands).

**Pros**:
- Requires zero extra API tokens (`GITHUB_TOKEN` write scope or `GITLAB_TOKEN`) in the Python package.
- Works safely on fork pull requests and air gapped runners.
- Reuses existing `RunRecord`, `ComparisonResult`, and `junit_report.py` outputs.

**Cons**:
- Does not post comments directly onto pull request or merge request threads without an external CLI step (`gh` or `glab`).
- Cross run SQLite baseline comparison depends on starter workflow artifact download steps.

### Option 2: Direct PR and MR comment posting via provider REST APIs

In addition to environment detection, `github.py` and `gitlab.py` use `httpx` to call the GitHub Issues/PR Comments API and GitLab Merge Request Notes API to post and update regression summary comments directly.

**Pros**:
- Places regression summaries directly inside PR and MR conversation threads.

**Cons**:
- Requires `GITHUB_TOKEN` (`pull-requests: write`) or `GITLAB_TOKEN` (`api` scope), which breaks on public fork pull requests.
- Introduces network failure modes, rate limits, and comment deduplication state into `promptguard run`.

### Option 3: Environment detection and metadata extraction only

`github.py` and `gitlab.py` only parse CI environment variables for `RunMetadata`, leaving all summary formatting and annotations to shell scripts in starter YAML files.

**Pros**:
- Minimal Python code in `src/promptguard/integrations/`.

**Cons**:
- Forces every user to duplicate fragile Markdown formatting, escaping, and redaction logic in YAML shell scripts.
- Fails to deliver native GitHub annotations (`::error::` / `::warning::`) out of the box.

## Rationale

Option 1 fits PromptGuard's core constraints best. By writing native `$GITHUB_STEP_SUMMARY` Markdown, GitHub workflow commands, and GitLab `ci-summary.md` plus JUnit XML reports, PromptGuard gives engineers immediate visibility in both CI UIs without requiring write tokens or network calls from the evaluation CLI (basis: `AGENTS.md` security and local CI principles).

Keeping the Python package free of PR/MR comment API calls avoids token permission failures on fork pull requests and keeps `promptguard run` deterministic and offline capable once provider evaluation finishes. If a team later wants inline PR comments, they can pipe the generated `ci-summary.md` into `gh pr comment` in their workflow YAML without changing PromptGuard core code.

## References

**Project sources**:
- `AGENTS.md`: Phase 6 CI integrations, SQLite artifact persistence, and security requirements
- `docs/specs/0005-persistence-and-reporting/index.md`: `RunRecord`, `ComparisonResult`, `ReportGenerator`, and `--store-responses` redaction contract

**Practices & standards**:
- Escaping untrusted strings in GitHub Actions workflow commands to prevent log and command injection
- Downloading main branch artifacts as baselines with graceful fallback on first runs

**Links**:
- GitHub Actions Workflow Commands & Job Summaries: https://docs.github.com/en/actions/writing-workflows/choosing-what-your-workflow-does/workflow-commands-for-github-actions
- GitHub Actions Environment Variables Reference: https://docs.github.com/en/actions/reference/variables-reference
- GitLab CI Predefined Variables: https://docs.gitlab.com/ee/ci/variables/predefined_variables.html
- GitLab CI JUnit Test Report Integration: https://docs.gitlab.com/ee/ci/yaml/artifacts_reports.html#artifactsreportsjunit
