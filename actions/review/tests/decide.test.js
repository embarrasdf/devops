const assert = require('node:assert/strict');
const { test } = require('node:test');
const { decide, parseCommand } = require('../decide/decide.js');

const OWNER = { login: 'embarrasdf', type: 'Organization' };
const ALEX = { login: 'alex', type: 'User' };
const RENOVATE = { login: 'renovate[bot]', type: 'Bot' };
const BOT = { login: 'embarrassdf-bot[bot]', type: 'Bot' };
const CODE = '<!-- embarrasdf-code-review -->';
const DEPENDENCIES = '<!-- embarrasdf-dependency-review -->';
const lockfile = (sha) => ({ filename: 'core/gradle.lockfile', status: 'modified', sha });

function run({
  author = ALEX, sender = author, draft = false, state = 'open', headRepo = 'embarrasdf/palette', headSha = 'abc',
  files = [{ filename: 'src/A.kt', status: 'modified', sha: '1' }], comments = [], runs = [], comment,
  afterCi = !comment, members = ['alex'], permission = 'write',
} = {}) {
  const listFiles = () => {};
  const listComments = () => {};
  const github = {
    paginate: async (method) => (method === listFiles ? files : comments),
    rest: {
      pulls: {
        listFiles,
        get: async () => ({
          data: {
            number: 7, state, draft, user: author, labels: [], base: { sha: 'base' },
            head: { sha: headSha, ref: 'topic', repo: { full_name: headRepo } },
          },
        }),
      },
      issues: { listComments },
      repos: { getCollaboratorPermissionLevel: async () => ({ data: { permission } }) },
      actions: { listWorkflowRunsForRepo: async () => ({ data: { workflow_runs: runs } }) },
    },
  };
  const payload = comment
    ? { repository: { owner: OWNER }, issue: { number: 7, pull_request: {} }, comment: { body: comment, user: sender } }
    : { repository: { owner: OWNER }, pull_request: { number: 7, head: { sha: 'abc' } }, sender };
  const context = { repo: { owner: 'embarrasdf', repo: 'palette' }, runId: 99, eventName: comment ? 'issue_comment' : 'pull_request', payload };
  return decide({
    github, context, afterCi, ciWorkflow: 'CI', botLogin: BOT.login, isMember: async (login) => members.includes(login),
  });
}

test('parses commands', () => {
  assert.deepEqual(parseCommand('/review'), { dependencies: false, request: '' });
  assert.deepEqual(parseCommand('/review look at A.kt\nplease '), { dependencies: false, request: 'look at A.kt\nplease' });
  assert.deepEqual(parseCommand('/dependency-review'), { dependencies: true, request: '' });
  for (const body of ['/reviewer', 'please /review', '/review-this', '']) assert.equal(parseCommand(body), null);
});

test("reviews a person's pull request once", async () => {
  const first = await run();
  assert.equal(first.run, true);
  assert.equal(first.kind, 'code');
  assert.equal(first['ci-run-id'], '99');
  const comments = [{ user: BOT, body: `${CODE}\nreview` }];
  assert.equal((await run({ comments })).run, false);
  assert.equal((await run({ comments, comment: '/review again' })).run, true);
});

test("a person's comment with the marker doesn't count as a review", async () => {
  assert.equal((await run({ comments: [{ user: ALEX, body: CODE }] })).run, true);
});

test('reviews Renovate again only when dependency files change', async () => {
  const first = await run({ author: RENOVATE, files: [lockfile('1')] });
  assert.equal(first.kind, 'dependencies');
  const comments = [{ user: BOT, body: `${DEPENDENCIES}\n<!-- fingerprint: ${first.fingerprint} -->` }];
  // A fix the review committed starts CI as embarrassdf-bot, with the same dependency files.
  assert.equal((await run({ author: RENOVATE, sender: BOT, files: [lockfile('1')], comments })).run, false);
  assert.equal((await run({ author: RENOVATE, files: [lockfile('2')], comments })).run, true);
  assert.equal((await run({ author: RENOVATE })).run, false);
});

test("/dependency-review works on a person's pull request", async () => {
  const result = await run({ comment: '/dependency-review' });
  assert.equal(result.kind, 'dependencies');
  assert.equal(result['ci-run-id'], '');
});

test('refuses people without access, forks, drafts and closed pull requests', async () => {
  assert.equal((await run({ members: [] })).run, false);
  assert.equal((await run({ permission: 'read' })).run, false);
  assert.equal((await run({ author: { login: 'other[bot]', type: 'Bot' } })).run, false);
  assert.equal((await run({ comment: '/review', sender: { login: 'mallory', type: 'User' } })).run, false);
  assert.equal((await run({ headRepo: 'mallory/palette' })).run, false);
  assert.equal((await run({ draft: true })).run, false);
  assert.equal((await run({ draft: true, comment: '/review' })).run, true);
  assert.equal((await run({ state: 'closed' })).run, false);
  assert.equal((await run({ headSha: 'newer' })).run, false);
});

test('a draft marked ready is reviewed when CI has finished', async () => {
  const ci = (status, conclusion) => [{ id: 5, name: 'CI', status, conclusion }];
  assert.equal((await run({ afterCi: false })).run, false);
  assert.equal((await run({ afterCi: false, runs: ci('in_progress', null) })).run, false);
  assert.equal((await run({ afterCi: false, runs: ci('completed', 'cancelled') })).run, false);
  assert.equal((await run({ afterCi: false, runs: ci('completed', 'failure') }))['ci-run-id'], '5');
});
