# Rationale: 0001. PromptGuard Foundation Architecture and Test Suite Schema

## Context

Evaluating applications powered by language models presents unique challenges because model completions can be non deterministic while regression testing requires complete reproducibility. PromptGuard addresses this challenge by applying deterministic assertions such as exact string matches, regular expressions, and schema validation against model completions.

Without a rigorous foundational schema, test definitions risk inconsistency across providers and execution environments. In addition, configuration errors must be identified immediately before triggering network calls or consuming provider tokens. The Phase 1 foundation ensures that test suites are strictly validated on disk and that all execution entities have explicit, strongly typed boundaries.

## Options considered

### Option 1: Pydantic v2 Discriminated Unions with Typer CLI

Use Pydantic version two to define all configuration models with discriminated unions for assertions, coupled with a Typer command line interface.

**Pros**:
- High validation speed and strong static type guarantees.
- Discriminated unions provide precise and informative syntax error messages for YAML test authors.
- Clean integration with Typer and Rich for terminal diagnostics.

**Cons**:
- Requires explicit model definitions for all assertion types upfront.

### Option 2: Generic Python Dictionaries with Dynamic Validation

Parse YAML into raw Python dictionaries and execute ad hoc assertion verification at runtime during execution.

**Pros**:
- Minimal initial boilerplate.
- Easy to add experimental assertion keys without changing models.

**Cons**:
- Fails late during test execution rather than failing fast during suite loading.
- Poor developer ergonomics and confusing error messages.
- Violates the core PromptGuard principle that configuration errors must be caught before API execution.

## References

- Project rules: AGENTS.md (Phase 1 Foundation and Technology Stack)
- Pydantic v2 Documentation: Discriminated Unions (https://docs.pydantic.dev/latest/concepts/unions/)
- Typer Documentation: Subcommands and CLI Building (https://typer.tiangolo.com/)
