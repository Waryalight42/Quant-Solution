# Contributing to Quant Solution

## One-time setup on each computer

1. Sign in to GitHub using your own account.
2. Install Git and use your own Git credential manager or SSH key. Never share tokens or passwords.
3. Clone the repository and open the cloned folder in Codex.

```sh
git clone https://github.com/Waryalight42/Quant-Solution.git
cd Quant-Solution
git status
git remote -v
```

Configure your own commit name/email locally if needed; use your GitHub-provided no-reply address if you want to keep your email private.

## Reproducing a change

Use the [developer checks](docs/development.md) and include the exact
profiles, commands, failures and skips in your handoff. Add a minimal
invented regression example with a documented answer. Keep third-party
notices current and document unverified dependencies separately. Use the
[security reporting guidance](SECURITY.md) for sensitive problems.
Follow the [code of conduct](CODE_OF_CONDUCT.md).

## Daily workflow

1. Agree on a GitHub issue and assign one developer as its owner. If both developers need to change the same area, agree on the interface or split the work first.
2. Start from the latest main:

```sh
git switch main
git pull --ff-only origin main
git switch -c work/short-task-name
```

Prefer an issue-numbered branch, e.g. `work/12-risk-module`. Two people should not edit the same branch unless they explicitly coordinate.

3. Tell Codex which issue to implement and ask it to follow README.md.
4. Inspect the diff and run project-appropriate checks before committing:

```sh
git status
git diff
git add path/to/intended-file
git diff --cached
git commit -m "Implement short task description"
git push -u origin HEAD
```

5. Open a pull request into `main`, link the issue, complete the PR checklist and request the other developer's review. Resolve review feedback on the feature branch.
6. Merge only after review and successful applicable checks. Squash is the recommended merge method for a task with multiple incremental commits.
7. Sync each local checkout after merge:

```sh
git switch main
git pull --ff-only origin main
```

If there are divergent commits, merge conflicts or local edits, stop and inspect them. Do not reset or force-push.

## Handoffs

Use GitHub issues for tasks, pull requests for implementation status, and CONTRIBUTING.md for durable shared decisions. Complete the PR's handoff section whenever the other developer needs to continue a partially complete task. A draft PR is appropriate for work in progress.

## Merge policy

- No direct pushes to main after the repository's initial setup.
- One reviewer: the other developer. Keep review responsibilities separate when possible.
- Confirm tests and check for sensitive data before merging.
- Do not merge your own unreviewed change merely because an AI agent says it is ready.
- Repository rules may depend on the GitHub plan; the working agreement applies even when server-side enforcement is unavailable.

## Codex task prompt

```
Read README.md and CONTRIBUTING.md. Inspect the current Git branch,
working tree, and relevant issue/PR. Work only on the assigned task.
Keep changes scoped, run the applicable checks, and leave a reviewable
handoff with actual results, risks, and next steps. Do not merge to main.
```
