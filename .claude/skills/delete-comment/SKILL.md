---
name: delete-comment
description: Use when asked to audit, remove or review source comments in Irish Rail Nabber.
---

# Audit source comments

1. Read the comment and the code it refers to. Skip applied migrations, generated and vendored files, fixtures, licence headers, shebangs and tool directives. Preserve Rust doc comments that supply GraphQL field descriptions.
2. Delete tautologies and stale comments. If a comment excuses an implementation shortcut, delete it and check for a GitHub issue. With authority to file issues, file one per distinct shortcut and group related trivial cases.
3. Keep a decision inline if it fits in one or two lines and applies only there. Add longer or shared decisions to the relevant ADR under `docs/adr/`. Leave a one-line `ADR-NNNN` pointer where readers need it.
4. Install the comment-check dependencies pinned in .github/workflows/ci.yml into a local Python environment if needed. Stage new source files so Git can see them, then run `python3 scripts/check-comments.py --write-baseline` and review the baseline diff. Review SQL and scripts embedded in strings by hand. The checker counts source-language comments. Counts must drop with removed comments. New files start at zero and a new comment needs a visible baseline increase in the same PR. Check the result with `python3 scripts/check-comments.py`.
5. Check the diff for behaviour changes and run the relevant local checks. Report the four category counts, the comment lines shed and any remaining cleanup.
