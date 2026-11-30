# Serialized menu publication and retry recovery

**Goal:** Prevent overlapping scheduled/manual menu runs from racing on Git state or creating duplicate weekly summaries.

**Architecture:** Serialize the entire weekly workflow with one repository-wide concurrency group and no cancellation of the running publisher. Checkout the branch's latest commit after a queued run starts. Keep meal upserts, reuse an existing exact-title weekly child page under the configured Notion parent, and return a failing CLI exit code if state/cache cannot be pushed.

**Tech stack:** Python, pytest/respx, PyYAML for workflow configuration tests, GitHub Actions, Notion API.

1. Add regression tests for workflow serialization/latest-branch checkout, rejected state pushes, and summary reuse with pagination and read failures. Verify the tests fail against the old implementation.
2. Implement the workflow settings, summary lookup and state-sync error propagation. Preserve existing summary content and the previous menu-completeness checks.
3. Run the full suite and Ruff; merge and push to `main` and wait for CI.
4. Trigger two normal workflow runs close together for the already published week. Check they finish without overlap and skip publication using the current `done` state. Do not reset production state or create a test menu.

Sources:
- https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency
- https://github.com/actions/checkout
- https://developers.notion.com/reference/get-block-children
- https://developers.notion.com/reference/retrieve-a-page

## Local verification

- Ten regression cases failed against the old workflow/publisher/orchestrator behavior.
- All 175 tests pass with the fix; Ruff passes.
- A real local bare Git repository and two clones reproduce rejection of a stale runner's push and verify that the remote successful state remains intact.
- HTTP tests verify that a repeated successful publication updates its two existing meal rows and returns the same summary URL with exactly one summary creation. Additional cases cover a match on the second page of results and a denied lookup without creating a page.
