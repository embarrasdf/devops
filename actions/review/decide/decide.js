// Decides whether to review a pull request, and which kind of review it gets. The header of
// .github/workflows/review.yml has the rules. Runs no agent.

const crypto = require('crypto');

const MARKERS = {
  code: '<!-- embarrasdf-code-review -->',
  dependencies: '<!-- embarrasdf-dependency-review -->',
};
const DEPENDENCY_FILE =
  /(^|\/)(buildscript-)?gradle\.lockfile$|(^|\/)libs\.versions\.toml$|(^|\/)gradle-wrapper\.properties$/;
const RENOVATE = 'renovate[bot]';

// "/review" or "/dependency-review", with an optional request after it.
function parseCommand(body) {
  const match = /^\/(review|dependency-review)(?:\s+([\s\S]*))?$/.exec(body.trim());
  if (!match) return null;
  return { dependencies: match[1] === 'dependency-review', request: (match[2] ?? '').trim() };
}

// Returns { run: false, reason } or { run: true, ...outputs }.
// isMember(login) says whether a user is an active member of the organization.
async function decide({ github, context, afterCi, ciWorkflow, botLogin, isMember }) {
  const { owner, repo } = context.repo;
  const skip = (reason) => ({ run: false, reason });

  async function isAuthorized(user) {
    if (user.type === 'Bot') return false;
    const repoOwner = context.payload.repository.owner;
    if (repoOwner.type !== 'Organization') return user.login === repoOwner.login;
    if (!(await isMember(user.login))) return false;
    const { data } = await github.rest.repos.getCollaboratorPermissionLevel({ owner, repo, username: user.login });
    return ['admin', 'write'].includes(data.permission);
  }
  const isRenovate = (user) => user.type === 'Bot' && user.login === RENOVATE;
  const isTrustedBot = (user) => isRenovate(user) || (user.type === 'Bot' && user.login === botLogin);

  let number;
  let requester;
  let command = null;
  if (context.eventName === 'pull_request') {
    number = context.payload.pull_request.number;
    requester = context.payload.sender;
  } else if (context.eventName === 'issue_comment') {
    if (!context.payload.issue.pull_request) return skip('the comment is not on a pull request');
    command = parseCommand(context.payload.comment.body);
    if (!command) return skip('the comment is not a review command');
    number = context.payload.issue.number;
    requester = context.payload.comment.user;
  } else {
    return skip(`${context.eventName} events aren't supported`);
  }

  const { data: pr } = await github.rest.pulls.get({ owner, repo, pull_number: number });
  if (pr.state !== 'open') return skip(`#${number} is ${pr.state}`);
  if (pr.head.repo?.full_name !== `${owner}/${repo}`) return skip(`#${number} is from a fork`);
  if (pr.draft && !command) return skip(`#${number} is a draft`);
  if (!isRenovate(pr.user) && !(await isAuthorized(pr.user))) {
    return skip(`${pr.user.login}, who opened #${number}, isn't authorized`);
  }
  if (!isTrustedBot(requester) && !(await isAuthorized(requester))) {
    return skip(`${requester.login} isn't authorized`);
  }

  // A job after CI reads that run's results. Otherwise, find CI's latest run on the commit.
  let ciRunId = '';
  if (afterCi) {
    if (context.payload.pull_request?.head.sha !== pr.head.sha) {
      return skip(`#${number} has new commits since this run started`);
    }
    ciRunId = String(context.runId);
  } else {
    const { data } = await github.rest.actions.listWorkflowRunsForRepo({
      owner, repo, head_sha: pr.head.sha, event: 'pull_request', per_page: 50,
    });
    const run = data.workflow_runs.find((r) => r.name === ciWorkflow && r.conclusion !== 'cancelled');
    if (!command) {
      if (!run) return skip(`${ciWorkflow} didn't run on ${pr.head.sha}`);
      if (run.status !== 'completed') return skip(`${ciWorkflow} is still running, and its review job covers this`);
    }
    if (run) ciRunId = String(run.id);
  }

  const kind = (command?.dependencies || isRenovate(pr.user)) ? 'dependencies' : 'code';
  const files = await github.paginate(github.rest.pulls.listFiles, { owner, repo, pull_number: number, per_page: 100 });
  const dependencyFiles = files.filter((file) => DEPENDENCY_FILE.test(file.filename));
  if (kind === 'dependencies' && !command && !dependencyFiles.length) {
    return skip(`#${number} doesn't change Gradle dependencies`);
  }
  const fingerprint = crypto.createHash('sha256')
    .update(dependencyFiles.map((file) => `${file.filename}:${file.status}:${file.sha}`).sort().join('\n'))
    .digest('hex').slice(0, 16);

  if (!command) {
    const comments = await github.paginate(github.rest.issues.listComments, { owner, repo, issue_number: number, per_page: 100 });
    const previous = comments.find((c) => c.user.type === 'Bot' && c.body.includes(MARKERS[kind]));
    if (previous && kind === 'code') return skip(`#${number} was already reviewed; comment /review for another`);
    if (previous?.body.includes(`<!-- fingerprint: ${fingerprint} -->`)) {
      return skip(`#${number} was already reviewed with these dependency files`);
    }
  }

  return {
    run: true,
    pr: String(number),
    kind,
    marker: MARKERS[kind],
    'head-sha': pr.head.sha,
    'head-ref': pr.head.ref,
    'base-sha': pr.base.sha,
    'ci-run-id': ciRunId,
    fingerprint,
    request: command?.request ?? '',
    requester: requester.login,
  };
}

// The membership check, with the embarrassdf-bot App's token (Members: read).
function memberCheck({ org, token, apiUrl }) {
  return async (login) => {
    const response = await fetch(`${apiUrl}/orgs/${org}/memberships/${encodeURIComponent(login)}`, {
      headers: { Authorization: `Bearer ${token}`, Accept: 'application/vnd.github+json' },
    });
    if (response.status === 404) return false;
    if (!response.ok) throw new Error(`Checking ${login}'s membership of ${org} failed: ${response.status}`);
    return (await response.json()).state === 'active';
  };
}

async function main({ github, context, core, env }) {
  const result = await decide({
    github,
    context,
    afterCi: env.AFTER_CI === 'true',
    ciWorkflow: env.CI_WORKFLOW,
    botLogin: env.BOT_LOGIN,
    isMember: memberCheck({ org: context.repo.owner, token: env.BOT_TOKEN, apiUrl: context.apiUrl }),
  });
  if (!result.run) {
    core.setOutput('run', 'false');
    core.notice(`No review: ${result.reason}.`);
    return;
  }
  for (const [name, value] of Object.entries(result)) core.setOutput(name, String(value));
  await core.summary.addRaw(
    `Reviewing #${result.pr} (${result.kind}) at ${result['head-sha']}, started by ${result.requester}.`,
  ).write();
}

module.exports = { decide, main, parseCommand };
