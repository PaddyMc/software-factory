<!-- factory:begin -->
## Software factory

This repository uses the [software factory](https://github.com/PaddyMc/software-factory). `factory run <plan>` takes each task contract in a plan to its own pull request: planner → builder → reviewer → verifier agents work in a sandboxed worktree, and a PR is opened only when every gate passes. Without `land:`, merging the PR is the human approval.

- **Work** is a task contract (8-key fenced YAML) in the plans that `.factory/config.yaml` points at. Write plans with `/plan-workstream` (Codex: `$plan-workstream`) and check them with `factory validate-plan`.
- **State** lives on each maintainer's local board, never in the plans: `factory sync`, `factory status [--refresh]`, `factory top`, `factory web`, `factory show <task>`.
- **Review** a factory PR with `/review-task <task>` (Codex: `$review-task <task>`). The `factory-ops` skill answers questions about operating the factory.
- **Land** with `factory land` when `land:` is configured: it merges ready PRs into the trunk while the trunk is green. `factory promote` opens the promotion PR into the release branch, and merging that promotion PR is the human approval.
- **Merge** stacked PRs bottom-up, and run `factory status --refresh` after each merge.
- The **knowledge crew** keeps the repository wiki; **tasks can't edit it**. When `wiki:` is configured, the ingester and linter maintain pages on the `factory-wiki` standing branch with `factory wiki ingest` and `factory wiki lint`; a wiki reviewer and a human-reviewed PR approve them. Task agents read only the base commit's index and role page, and `wiki_untouched` rejects task changes under the wiki.
- Agents never commit to your checkout, push, merge, or see secrets.
<!-- factory:end -->
