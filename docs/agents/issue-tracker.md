# Issue tracker: GitHub

Issues and specs for this repository live in GitHub Issues. Use the `gh` CLI for issue operations and infer the repository from `git remote -v`.

## Conventions

- Create: `gh issue create --title "..." --body-file <file>`.
- Read: `gh issue view <number> --comments`.
- List: `gh issue list --state open --json number,title,body,labels,comments`.
- Comment: `gh issue comment <number> --body "..."`.
- Label: `gh issue edit <number> --add-label "..."`.
- Close: `gh issue close <number> --comment "..."`.

## Pull requests as a triage surface

**PRs as a request surface: no.**

## Skill routing

When a skill says “publish to the issue tracker”, create a GitHub Issue. When it says “fetch the relevant ticket”, read the referenced GitHub Issue including comments and labels.

## Wayfinding

A wayfinding map is one GitHub Issue with child issues. Prefer GitHub sub-issues and native issue dependencies; if unavailable, use a task list plus `Part of #<map>` and `Blocked by: #<issue>` text. Claim work by assigning the issue before modifying the repository.
