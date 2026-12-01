# devops

Shared build infrastructure for the embarrasdf Kotlin Multiplatform repos.

## CI workflows

Repos keep only their triggers and call these reusable workflows; the header of
each shows the call.

| Workflow | Jobs |
| --- | --- |
| [`ci.yml`](.github/workflows/ci.yml) | Linux and iOS tests, Paparazzi screenshot tests, formatting, static analysis, dependency locks |
| [`dependency-review.yml`](.github/workflows/dependency-review.yml) | Claude's review of a pull request's dependency changes |
| [`publish.yml`](.github/workflows/publish.yml) | Maven Central, GitHub release |
| [`build-apps.yml`](.github/workflows/build-apps.yml) | Android, iOS, web and desktop builds of one app |
| [`deploy-pages.yml`](.github/workflows/deploy-pages.yml) | Builds one app's web app and deploys it to GitHub Pages |
| [`firebase-distribute.yml`](.github/workflows/firebase-distribute.yml) | Firebase App Distribution of one app |
| [`firebase-test-lab.yml`](.github/workflows/firebase-test-lab.yml) | Instrumented tests, benchmarks, baseline profiles |
| [`format.yml`](.github/workflows/format.yml) | Formatting on its own |

Every job starts with [`actions/gradle-setup`](actions/gradle-setup), which
checks out the repo and sets up the JDK from `toolchain/versions.env`, Gradle
and the CI `gradle.properties`. The Gradle commands are the shared tasks from
[gradle-plugins](https://github.com/embarrasdf/gradle-plugins#ci-tasks), such
as `embarrasdfTest`.

A repo with several apps keeps each in its own folder, such as `apps/foo`, with
`androidApp`, `iosApp`, `webApp` and `desktopApp` modules inside, and calls
`build-apps.yml` and `firebase-distribute.yml` once per app with its `app-dir`.

Repos extend the shared Renovate config in
[`renovate/default.json5`](renovate/default.json5).

### Dependency changes

A repo that sets `embarrasdf.dependencyLocking=true` in its `gradle.properties`
commits Gradle lockfiles (see
[gradle-plugins](https://github.com/embarrasdf/gradle-plugins#dependency-locking)),
so a bump that moves any version, direct or transitive, shows in its pull
request. CI's Dependency Locks job
([`actions/dependency-locks`](actions/dependency-locks)) runs
`embarrasdfWriteLocks`. On a pull request from the repo, it commits lockfiles
that changed, as the embarrassdf-bot GitHub App, whose push starts a new CI
run. Renovate can't write them, since the hosted app doesn't run Gradle.
Elsewhere, a change fails the job. When the locks are current, it comments with
what moved against the base branch, including declared versions that now
resolve higher, and uploads the `dependency-report` artifact.

[`dependency-review.yml`](.github/workflows/dependency-review.yml) then has
Claude review the changes with the `dependency-review` skill from
embarrasdf/harness: release notes for every version in range, the code they
affect, and a recommendation, in one comment. Where the bump needs code
changes, Claude makes them, and they're committed to the pull request branch,
where CI builds and tests them. It runs in a job after CI on pull requests from
the repo, and when someone comments `/dependency-review`, optionally with a
request. Only pull requests by Renovate or an authorized person are reviewed,
and only when whoever started it is authorized: on an organization's repo, an
active member with write access; on a personal repo, its owner. The header of
the workflow has the details.

A review never takes another run's artifacts: they can come from a pull
request's code, and the review runs with credentials. After CI it reads the
report from its own run; on a comment it writes the report itself with
[`actions/dependency-report`](actions/dependency-report), which needs only git.
embarrasdf/harness's `github-workflows` skill and hook hold every workflow to
that rule.

What Claude can do is limited at each step:

- It authenticates to Anthropic with workload identity federation, so no
  Anthropic credential is stored in GitHub, and only this workflow, run from
  devops's `main` for an embarrasdf repo, can get a token.
- It runs no build, so code from a pull request or a new dependency never
  runs next to it, and it can't push.
- The guardrails in embarrasdf/harness's `dependency-review-ci` plugin limit
  what it may edit to code under `src/`, and the publish job checks its
  changes against them again before committing. A separate job without
  Claude commits and posts the summary comment.
- Its GitHub token is the workflow's, with `pull-requests: write`, for
  inline comments, a review, `deps: ` labels and the description of pull
  requests a person opened. The same guardrails limit it to the pull request
  under review: no merging, closing or retargeting, and no edits to
  Renovate's title and description. To let it approve, turn on "Allow GitHub
  Actions to create and approve pull requests" for the organization or repo.
  Its approvals then count like anyone's, so leave that off if you want every
  merge to have your review.
- embarrassdf-bot has no Workflows permission, so its token can't change
  `.github/workflows/`.

Setup, once per owner:

1. Create the embarrassdf-bot GitHub App with repository permissions Contents
   (read and write), Pull requests (read and write) and Metadata (read), and
   organization permission Members (read). Leave Workflows off. Install it on
   the repos, including embarrasdf/harness.
2. Add its client ID as the `EMBARRASSDF_BOT_CLIENT_ID` variable, and its
   private key as the `EMBARRASSDF_BOT_PRIVATE_KEY` secret: organization ones
   limited to the repos that use them, or repository ones on a personal
   account.
3. In the [Claude Console](https://platform.claude.com/settings/workload-identity-federation),
   set up workload identity federation for GitHub Actions: a workspace for the
   reviews, with a spend limit, and a service account in it. Add a federation
   rule with the issuer `https://token.actions.githubusercontent.com` that
   matches:
   - subject prefix `repo:embarrasdf/*`;
   - claim `repository_owner_id` `291523596` (embarrasdf's ID, which a renamed
     or new organization can't take over);
   - claim `job_workflow_ref`
     `embarrasdf/devops/.github/workflows/dependency-review.yml@refs/heads/main`,
     so other workflows in the repos, and other owners calling this public
     workflow, get nothing.

   Give it the `workspace:inference` scope if the reviews work with it, else
   `workspace:developer`. Add the rule's and the organization's IDs as the
   `ANTHROPIC_FEDERATION_RULE_ID` and `ANTHROPIC_ORGANIZATION_ID` variables,
   and `ANTHROPIC_WORKSPACE_ID` if the rule doesn't name one workspace. Reviews
   are billed to that workspace through the API, not to a Claude subscription.
4. In each repo, pass `embarrassdf-bot-private-key` to `ci.yml`, add the
   review job after it, and the comment workflow, both from the header of
   `dependency-review.yml`. The callers need the `actions: read` and
   `id-token: write` permissions.

Any workflow in a repo that can read the App's key can use it, including one on
a branch. Before anyone else gets write access to such a repo, move the key to
an environment limited to the default branch, used only by
`dependency-review.yml`'s jobs, and require code owner review of `.github/`.

## Build images

Two kinds of Docker image, both in GitHub Container Registry (GHCR):

| Image | Contents | Used by | Rebuilt |
| --- | --- | --- | --- |
| `ghcr.io/embarrasdf/kmp-toolchain` (public) | JDK, Android SDK, git-lfs | Everything below | When `toolchain/` changes on `main`, monthly, or by hand |
| `ghcr.io/embarrasdf/<name>-workspace` | The toolchain, plus the dependencies, Kotlin/Native, Kotlin npm tooling and Gradle build cache from building a set of repos side by side | Cloud sessions | By the private repo that lists the repos (embarrasdf/workspace) |

Workspace images are built on top of the toolchain image, so a session gets the
same JDK and SDK its caches were made with.

`kmp-toolchain` is public: it holds only open-source tools and Google's Android
SDK, so any repo, under any owner, can build on it and cloud sessions can pull
it without a token. GitHub has no API for package visibility, so after the first
build, open the package's settings and choose **Change visibility → Public**.
Workspace images stay private, since they hold compiled private code.

### Changing toolchain versions

Edit [`toolchain/versions.env`](toolchain/versions.env) and merge to `main`.
Cloud sessions and workspace images get their versions from there.
Renovate keeps the JDK and git-lfs lines current.

### Workspace images

A workspace image is built from a list of repos kept in a private repo (for
embarrasdf, `embarrasdf/workspace`), so private repo names stay private. That
repo calls the reusable [`workspace-image.yml`](.github/workflows/workspace-image.yml)
with its list file, the image name, and credentials that can clone the repos;
the header of that workflow shows the call. It clones the repos side by side
with [`actions/clone-repos`](actions/clone-repos) and builds with
[`actions/workspace-image`](actions/workspace-image).

Each line of a list is a repo, optionally followed by the Gradle tasks that
fill its caches. Without tasks, the build runs `embarrasdfWarmCaches` from
[gradle-plugins](https://github.com/embarrasdf/gradle-plugins#ci-tasks), which
builds the repo's apps and compiles everything its CI tests, without running
the tests. A repo on a gradle-plugins release without that task needs its tasks
listed.

Each build starts from the previous image's caches, so only what changed
downloads or compiles, and drops the caches of Gradle versions no repo's
wrapper uses any more. Dependencies no repo uses linger, though; when the
image has grown, run a build with `fresh: true`, which starts from empty
caches and compiles every repo from scratch. The caller passes it through,
for example from a `workflow_dispatch` input.

Cloud sessions also record how setup went: see
`/var/log/cloud-setup.status` and `/var/log/cloud-setup.log` (described in the
header of `cloud/setup.sh`).

The repo is public, so any repo can use its workflows and actions.

## Cloud sessions (Claude Code on the web)

Sessions can't boot from a custom image, so [`cloud/setup.sh`](cloud/setup.sh)
pulls workspace images and copies their contents onto the session VM; the
environment then snapshots the result for later sessions. A cloud environment's
own setup script sets `WORKSPACES` and runs it, so the same installer serves any
workspace. The header of `cloud/setup.sh` covers the registry token.

Workspace images can also carry Claude Code plugin marketplaces, such as
`embarrasdf/harness`, through the `claude-marketplaces` input of
`workspace-image.yml`, in a layer only workspace images get. `cloud/setup.sh`
enables all their plugins in Claude Code's user settings, so they apply in
every session, including one with several repos, where no repo's own
`.claude/` is read. A marketplace change reaches sessions when the workspace
image is rebuilt. Claude Code specifics stay in `cloud/setup.sh`, out of the
toolchain.

Claude Code's Bash tool doesn't read the shell profile, so `cloud/setup.sh`
also adds a SessionStart hook to those settings that puts the toolchain's
`/opt/jdk/bin` and Android platform-tools first on its PATH.

## Files

```
toolchain/
  versions.env              every toolchain version
  install-toolchain.sh      installs them (runs in the image build)
  Dockerfile                kmp-toolchain
  session/                  copied into cloud sessions by cloud/setup.sh
    apply.sh                  installs the toolchain and caches on a session VM
    central-mirror.init.gradle.kts   sends Maven Central traffic to Google's mirror
actions/gradle-setup/       checkout, JDK, Gradle and CI gradle.properties for every job
actions/app-info/           names and Gradle paths for an app folder
actions/release-notes/      tester-facing release notes
actions/format/             fixes and checks formatting
actions/screenshot-tests/   verifies Paparazzi screenshots and commits new ones
actions/commit/             commits from CI jobs, rebasing onto concurrent pushes
actions/dependency-locks/   keeps Gradle lockfiles current and reports what moved
  report.py
actions/dependency-report/  the same report without Gradle, for runs with secrets
actions/workspace-image/    builds and pushes a workspace image
  Dockerfile, warm.sh
actions/clone-repos/        clones a workspace list side by side
.github/workflows/
  ci.yml, publish.yml, build-apps.yml, deploy-pages.yml, firebase-distribute.yml,
  firebase-test-lab.yml, format.yml, dependency-review.yml
                            reusable: CI for the repos
  build-toolchain.yml       builds kmp-toolchain
  workspace-image.yml       reusable: workspace repos call this to build their image
cloud/setup.sh              installs workspace images on a cloud session VM
renovate/default.json5      shared Renovate config
```
