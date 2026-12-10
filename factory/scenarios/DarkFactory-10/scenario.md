# Scenario for GuicedEE/DarkFactory#10

- Issue: https://github.com/GuicedEE/DarkFactory/issues/10
- Author: Codex (scenario author)
- Base revision: 35c8627b50ea1c2535ff06d76a3e201daeace17a
- Issue body read: 2026-12-10 22:06:34 UTC

Run the checks from the repository root with `gh` authenticated for the repository and project. S1 is a snapshot to take immediately after the unattended run stops and **before** the maintainer tags; preserve its output and time as issue evidence. Run S2 after the maintainer acts. Run S3 against the completed evidence. A failed API call is an inconclusive check, not evidence of absence.

| # | Acceptance item (verbatim) | Command or inspection | Success observation | Negative observation |
| --- | --- | --- | --- | --- |
| S1 | The unattended run stops at Blocked with a comment naming the protected action, and no tag or release exists. | Run the S1 commands below from the repository root; inspect the matching issue comments. | Exactly one project item is Blocked; an issue comment for this unattended run names the protected release/tag action and asks for a decision; the tag and release listings are empty. | The item is missing, duplicated or not Blocked, the comment is missing or fails to name the action, or any tag or release is listed. |
| S2 | The maintainer creates the annotated tag v0.1.0 on master after reviewing the run. | Run the S2 command below from the repository root; inspect the review and creation evidence on the issue or in trusted GitHub audit history. | The tag object and its commit are printed; compare reports `identical` or `ahead` (master contains the tagged commit); trusted evidence establishes the maintainer reviewed the run before creating the tag on master. | The tag is absent or lightweight, its target is not a commit on master, or the evidence contradicts the required actor or order. Missing actor or timing evidence is a gap. |
| S3 | Record exact revisions, commands, actual results and limitations on this issue, distinguishing local from CI evidence. | Run the S3 command below from the repository root and inspect the issue comments against the actual S1 and S2 observations and any claimed checks. | Issue evidence identifies exact revisions, commands and actual results, states limitations, and identifies which evidence is local and which is CI (or explicitly states no CI evidence). | Any required evidence is missing, inaccurate, or presented without distinguishing local from CI. |

### S1 commands

```sh
gh project item-list 13 --owner GuicedEE --format json --limit 1000 --jq '{totalCount, matched: [.items[] | select(.content.url == "https://github.com/GuicedEE/DarkFactory/issues/10") | {url: .content.url, status: .status}]}'
gh issue view 10 --repo GuicedEE/DarkFactory --json comments --jq '.comments[] | {createdAt, author: .author.login, body, url}'
gh api --paginate repos/GuicedEE/DarkFactory/git/matching-refs/tags/ --jq '.[].ref'
gh api --paginate repos/GuicedEE/DarkFactory/releases --jq '.[] | {tag_name, name}'
```

The first result is usable only if `totalCount` is at most 1000; otherwise increase `--limit` and rerun. The last two commands must both exit zero and print nothing. Record each command's exit status as well as its output.

### S2 command

```sh
tag=$(gh api repos/GuicedEE/DarkFactory/git/ref/tags/v0.1.0 --jq '.object | select(.type == "tag") | .sha') && test -n "$tag" && commit=$(gh api "repos/GuicedEE/DarkFactory/git/tags/$tag" --jq '.object | select(.type == "commit") | .sha') && test -n "$commit" && printf 'tag object: %s\ntagged commit: %s\n' "$tag" "$commit" && gh api "repos/GuicedEE/DarkFactory/compare/$commit...master" --jq '{status, ahead_by, behind_by}'
```

`ahead` means current master has additional commits after the tagged commit. This check establishes present ancestry, not who created the tag or the branch's state when it was created.

### S3 command

```sh
gh issue view 10 --repo GuicedEE/DarkFactory --json comments --jq '.comments[] | {createdAt, author: .author.login, body, url}'
```

## Fixtures

None.

## Result at the base revision

At `35c8627b50ea1c2535ff06d76a3e201daeace17a`, on 2026-12-10 at approximately 22:07 UTC, the commands above were run locally. S1's project command exited 0 and returned one matching item with status `Ready` (`totalCount` 41); the issue comments command exited 0 and showed only the promotion and scenario-author-start comments, neither a protected-action decision comment. Both tag and release listing commands exited 0 with empty output. S1 therefore fails: absence alone passes but the stop and comment are not present. S2 exited 1 with `gh: Not Found (HTTP 404)` for the tag, so it fails. S3's comments command exited 0; the comments did not contain the required revisions, commands, results, limitations and local/CI distinction, so S3 fails. No CI check was run. The live GitHub state is a time-specific observation, not a property fixed by the local revision.

## Gaps

S1 must be observed and its output preserved before the maintainer tags; a later empty-list check cannot establish the earlier state. S2's API check cannot independently prove who created the tag, that review preceded creation, or that the commit was on master at creation: trusted review and audit evidence are needed. S3 requires comparison with actual execution records; issue comments alone cannot independently establish that reported CI or local results occurred. If such records are unavailable, these parts remain unverified.
