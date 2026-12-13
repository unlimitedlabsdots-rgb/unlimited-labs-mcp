# Security hardening — RUN-EXEC-017

## Changes
- `qa_probe` now accepts only fixed `probe_id` values: `pytest`, `compileall`, `git_status`, and `git_diff_check`.
- The optional `cwd` must resolve to an existing directory inside `UNLIMITED_LABS_WORKSPACE`.
- `project_snapshot` writes unique, create-only evidence files using `O_EXCL`; existing snapshots are not overwritten.
- Dropbox shared-link creation fails closed until explicit visibility settings and the effective returned visibility can be verified.

## Client migration
Old:
```json
{"command":["python3","-m","pytest","-q"],"cwd":"/workspace","destructive":false}
```

New:
```json
{"probe_id":"pytest","cwd":"/workspace"}
```

Only the four documented probe IDs are accepted. Arbitrary command arguments are intentionally unsupported.

## Operational impact
- Consumers relying on `qa_probe(command=...)` must migrate.
- Consumers relying on `dropbox_call(operation="shared_link", dry_run=false)` will receive a fail-closed error until the visibility implementation is completed and tested.
- `project_snapshot` returns a unique snapshot path on each call; downstream tooling must use the returned path rather than assume a fixed filename.

## Validation
GitHub Actions workflow run 49094899472 completed successfully, including `pytest -q` and `python scripts/continuity_check.py`.
See PR #1: https://github.com/unlimitedlabsdots-rgb/unlimited-labs-mcp/pull/1

## Remaining security work
- Review subprocess output and environment resource limits.
- Add a second independent code review.
- Complete Dropbox visibility behavior with explicit settings and response verification.
- Test client migration and MCP schema compatibility.
- Do not merge or deploy until these gates are satisfied.

## Follow-up — RUN-005 Dropbox mutation authorization

- `dropbox_call` keeps read operations available without mutation approval.
- `create_folder` and `create_text` remain dry-run by default; real writes require the separately configured `UNLIMITED_LABS_DROPBOX_WRITE_APPROVAL` environment value and an exact matching `approval_token`.
- `shared_link` is blocked at the MCP boundary as well as in the adapter until explicit visibility and effective permissions can be verified.
- The approval value is not committed to the repository. Never place a real token in source, tests, CI logs, or issue comments.
- Regression tests cover missing approval, mismatched approval, approved adapter dispatch, and fail-closed shared links.
- This is a second authorization gate, not a substitute for route/path allowlists, Dropbox permission checks, or human approval for production-impacting operations.
