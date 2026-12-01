"""Deterministic Jinja2 HTML report renderer for PromptGuard runs."""

from __future__ import annotations

from jinja2 import Environment, select_autoescape

from promptguard.reporting.comparison import ComparisonResult
from promptguard.storage.repository import REDACTED_FAILURE_REASON, RunRecord

_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>PromptGuard Report - {{ run.suite_name }}</title>
  <style>
    :root {
      color-scheme: light;
      font-family: system-ui, -apple-system, sans-serif;
    }
    body {
      margin: 2rem auto;
      max-width: 1120px;
      padding: 0 1rem;
      color: #1f2937;
      background: #f9fafb;
    }
    h1, h2 { margin-bottom: 0.5rem; color: #111827; }
    .meta {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
      gap: 0.75rem;
      margin: 1rem 0 1.5rem;
    }
    .card {
      background: #ffffff;
      border: 1px solid #e5e7eb;
      border-radius: 6px;
      padding: 0.75rem 1rem;
    }
    .label {
      font-size: 0.75rem;
      text-transform: uppercase;
      color: #6b7280;
      letter-spacing: 0.04em;
    }
    .value {
      font-size: 1.1rem;
      font-weight: 600;
      margin-top: 0.25rem;
      word-break: break-all;
    }
    table {
      width: 100%;
      border-collapse: collapse;
      background: #ffffff;
      border: 1px solid #e5e7eb;
      border-radius: 6px;
      overflow: hidden;
      margin-bottom: 1.5rem;
    }
    th, td {
      text-align: left;
      padding: 0.6rem 0.75rem;
      border-bottom: 1px solid #e5e7eb;
      font-size: 0.9rem;
      vertical-align: top;
    }
    th { background: #f3f4f6; font-weight: 600; color: #374151; }
    .badge {
      display: inline-block;
      padding: 0.15rem 0.5rem;
      border-radius: 9999px;
      font-size: 0.75rem;
      font-weight: 600;
    }
    .status-PASS { background: #dcfce7; color: #166534; }
    .status-FAIL { background: #fee2e2; color: #991b1b; }
    .status-FLAKY { background: #fef3c7; color: #92400e; }
    .status-ERROR { background: #fecaca; color: #7f1d1d; }
    .status-SKIPPED { background: #e5e7eb; color: #4b5563; }
    .banner-regression {
      background: #fee2e2;
      border: 1px solid #fca5a5;
      color: #991b1b;
      padding: 0.75rem 1rem;
      border-radius: 6px;
      margin-bottom: 1rem;
      font-weight: 600;
    }
    .banner-ok {
      background: #dcfce7;
      border: 1px solid #86efac;
      color: #166534;
      padding: 0.75rem 1rem;
      border-radius: 6px;
      margin-bottom: 1rem;
      font-weight: 600;
    }
    pre {
      background: #f3f4f6;
      padding: 0.5rem;
      border-radius: 4px;
      white-space: pre-wrap;
      word-break: break-word;
      font-size: 0.8rem;
      margin: 0.25rem 0 0;
    }
    ul { margin: 0.25rem 0; padding-left: 1.25rem; }
  </style>
</head>
<body>
  <h1>PromptGuard Report: {{ run.suite_name }}</h1>
  <p>
    Run ID: <code>{{ run.id }}</code> ·
    Started: {{ run.started_at.isoformat() }} ·
    Finished: {{ run.finished_at.isoformat() }}
  </p>

  <div class="meta">
    <div class="card">
      <div class="label">Pass Rate</div>
      <div class="value">
        {{ "%.1f"|format(run.pass_rate * 100) }}%
        ({{ run.passed_count + run.flaky_count }}/{{ run.total_tests }})
      </div>
    </div>
    <div class="card">
      <div class="label">Average Score</div>
      <div class="value">{{ "%.3f"|format(run.average_score) }}</div>
    </div>
    <div class="card">
      <div class="label">Duration</div>
      <div class="value">{{ "%.1f"|format(run.duration_ms) }} ms</div>
    </div>
    <div class="card">
      <div class="label">Tokens (In / Out)</div>
      <div class="value">{{ run.total_input_tokens }} / {{ run.total_output_tokens }}</div>
    </div>
    <div class="card">
      <div class="label">Counts (P/F/Fl/E/S)</div>
      <div class="value">
        {{ run.passed_count }} / {{ run.failed_count }} /
        {{ run.flaky_count }} / {{ run.error_count }} / {{ run.skipped_count }}
      </div>
    </div>
    <div class="card">
      <div class="label">Response Storage</div>
      <div class="value">{{ "Enabled" if run.store_responses else "Redacted" }}</div>
    </div>
  </div>

  {% if run.git_commit or run.git_branch %}
  <p>
    Git: <code>{{ run.git_branch or "unknown" }}</code> @
    <code>{{ run.git_commit or "unknown" }}</code>
  </p>
  {% endif %}

  {% if comparison %}
  <h2>Baseline Comparison (vs <code>{{ comparison.baseline_run_id }}</code>)</h2>
  {% if comparison.regression_detected %}
  <div class="banner-regression">Regression detected against baseline.</div>
  {% else %}
  <div class="banner-ok">No regression detected against baseline.</div>
  {% endif %}
  {% if not comparison.compatible %}
  <p><strong>Compatibility warning:</strong> {{ comparison.incompatibility_reason }}</p>
  {% endif %}
  <table>
    <thead>
      <tr>
        <th>Pass Rate Delta</th>
        <th>Average Score Delta</th>
        <th>Latency Delta (ms)</th>
        <th>Input Tokens Delta</th>
        <th>Output Tokens Delta</th>
        <th>Flaky Rate Delta</th>
      </tr>
    </thead>
    <tbody>
      <tr>
        <td>{{ "%+.3f"|format(comparison.pass_rate_delta) }}</td>
        <td>{{ "%+.3f"|format(comparison.average_score_delta) }}</td>
        <td>{{ "%+.1f"|format(comparison.latency_delta_ms) }}</td>
        <td>{{ "%+d"|format(comparison.input_tokens_delta) }}</td>
        <td>{{ "%+d"|format(comparison.output_tokens_delta) }}</td>
        <td>{{ "%+.3f"|format(comparison.flaky_rate_delta) }}</td>
      </tr>
    </tbody>
  </table>
  {% if comparison.new_failures %}
  <p>
    <strong>New failures:</strong>
    {% for t, p in comparison.new_failures -%}
      <code>{{ t }}@{{ p }}</code>{% if not loop.last %}, {% endif %}
    {%- endfor %}
  </p>
  {% endif %}
  {% if comparison.recovered_tests %}
  <p>
    <strong>Recovered tests:</strong>
    {% for t, p in comparison.recovered_tests -%}
      <code>{{ t }}@{{ p }}</code>{% if not loop.last %}, {% endif %}
    {%- endfor %}
  </p>
  {% endif %}
  {% if comparison.added_tests %}
  <p>
    <strong>Added tests:</strong>
    {% for t, p in comparison.added_tests -%}
      <code>{{ t }}@{{ p }}</code>{% if not loop.last %}, {% endif %}
    {%- endfor %}
  </p>
  {% endif %}
  {% if comparison.removed_tests %}
  <p>
    <strong>Removed tests:</strong>
    {% for t, p in comparison.removed_tests -%}
      <code>{{ t }}@{{ p }}</code>{% if not loop.last %}, {% endif %}
    {%- endfor %}
  </p>
  {% endif %}
  {% endif %}

  <h2>Test Results</h2>
  <table>
    <thead>
      <tr>
        <th>Test ID</th>
        <th>Provider</th>
        <th>Model</th>
        <th>Status</th>
        <th>Score</th>
        <th>Attempts</th>
        <th>Duration (ms)</th>
        <th>Details</th>
      </tr>
    </thead>
    <tbody>
      {% for item in test_results %}
      <tr>
        <td><code>{{ item.test_id }}</code></td>
        <td>{{ item.provider_id }}</td>
        <td>{{ item.model }}</td>
        <td><span class="badge status-{{ item.status }}">{{ item.status }}</span></td>
        <td>{{ "%.3f"|format(item.score) if item.score is not none else "-" }}</td>
        <td>{{ item.attempts|length }}</td>
        <td>{{ "%.1f"|format(item.duration_ms) }}</td>
        <td>
          {% if item.response_sha256 %}
          <div>
            SHA256: <code>{{ item.response_sha256[:12] }}</code>
            ({{ item.response_length }} chars)
          </div>
          {% endif %}
          {% if run.store_responses and item.final_response_text is not none %}
          <pre>{{ item.final_response_text }}</pre>
          {% endif %}
          {% for att in item.attempts %}
            {% if att.error_message %}
            <div>
              Attempt {{ att.attempt_number }} error ({{ att.error_type }}):
              {{ att.error_message }}
            </div>
            {% elif att.failure_reason %}
            <div>
              Attempt {{ att.attempt_number }} failure:
              {{ att.failure_reason if run.store_responses else redacted_msg }}
            </div>
            {% endif %}
          {% endfor %}
        </td>
      </tr>
      {% endfor %}
    </tbody>
  </table>
</body>
</html>
"""

_JINJA_ENV = Environment(
    autoescape=select_autoescape(enabled_extensions=("html", "xml"), default_for_string=True),
)
_COMPILED_TEMPLATE = _JINJA_ENV.from_string(_HTML_TEMPLATE)


def render_html_report(
    run: RunRecord,
    comparison: ComparisonResult | None = None,
) -> str:
    """Render a deterministic, autoescaped HTML report for a RunRecord."""
    sorted_results = sorted(run.test_results, key=lambda r: (r.test_id, r.provider_id))
    return _COMPILED_TEMPLATE.render(
        run=run,
        comparison=comparison,
        test_results=sorted_results,
        redacted_msg=REDACTED_FAILURE_REASON,
    )
