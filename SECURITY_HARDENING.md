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

## Additional safeguards from independent review
- Dropbox write operations require both `dry_run=false` and `authorize_mutation=true`; dry-run remains the default. This is an explicit per-call gate, not a substitute for identity/role authorization in multi-user deployments.
- `UNLIMITED_LABS_STATE_DIR` must resolve inside `UNLIMITED_LABS_WORKSPACE`; paths outside the workspace are rejected.
- Probe stdout/stderr are redirected to temporary files and only the final 8,000 bytes are returned, avoiding unbounded in-memory capture. Temporary disk consumption is not yet hard-capped and remains a deployment-level resource-control item.
- Git probes reject directories that are not inside a Git worktree.
