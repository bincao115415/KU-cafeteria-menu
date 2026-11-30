# Bilingual menu parsing and publication

**Goal:** Parse the current KU Korean/English menus without duplicating translated lines, preserve both lunch options, and publish the week of 2026-11-30 to Notion.

**Architecture:** Filter language within each menu content cell after removing prices, origin notes and other non-menu text. If usable Korean dish lines exist, pass only those lines downstream; otherwise retain the existing input. Handle the three-cell continuation row produced by the cafeteria's lunch rowspan. Keep the translation source-preservation check and publication success criteria unchanged.

**Source:** https://www.korea.ac.kr/ko/506/subview.do, retrieved 2026-11-30. The regression fixture contains the original Monday lunch and dinner rows, including the second lunch option.

1. Add regression tests for the actual bilingual HTML, lunch continuation rows, Korean-only menus, mixed-script dish names, English-only cells and cell-local filtering. Confirm the bilingual/continuation tests fail against the current parser.
2. Apply the smallest parser change and run all tests and Ruff. Verify all five current menu pages locally, then use GitHub's configured API key for a full dry-run without Notion writes.
3. Commit the fix, merge it into `main`, push, and wait for GitHub CI.
4. Run the production workflow and verify its published meal counts, returned Notion summary URL and persisted `done` state for 2026-11-30. Read the resulting Notion page if an authenticated surface is available.

## Local verification

- Six regression cases failed against the old parser, including the actual bilingual dinner and missing second lunch option.
- All 164 tests pass after the fix; Ruff passes.
- All five official menu pages were fetched and parsed for the week starting 2026-11-30. Monday's Sanhak lunch B is retained and its repeated English line is excluded.
- The local environment does not contain `DEEPSEEK_API_KEY`; full model execution uses the existing GitHub Actions secrets instead. No local production run or Notion write was attempted.
