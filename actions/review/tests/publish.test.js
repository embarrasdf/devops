const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { test } = require('node:test');
const { hunkLines, main, parseFindings, placeComments, setVerdictLabel, summary } = require('../publish/publish.js');

const PATCH = '@@ -1,2 +1,3 @@\n a\n+b\n c\n@@ -10,2 +11,2 @@ fun x()\n-old\n+new\n d\n\\ No newline at end of file';
const FILES = [{ filename: 'src/A.kt', patch: PATCH }, { filename: 'logo.png' }];
const env = {
  KIND: 'code', HEAD_SHA: 'abcdef123456', RUN_URL: 'https://run', REPO_URL: 'https://repo', FINGERPRINT: 'f00',
};
const text = { review: '## Code review\n', unplaced: [], problems: '', patch: '', commit: '', agent: 'Claude', env };

test('finds the lines a patch shows', () => {
  assert.deepEqual(hunkLines(PATCH).map((lines) => [...lines]), [[1, 2, 3], [11, 12]]);
  assert.deepEqual(hunkLines(undefined), []);
});

test('keeps only well-formed findings', () => {
  const comment = { path: 'src/A.kt', line: 2, body: 'x' };
  const parsed = parseFindings(JSON.stringify({ verdict: 'merge it', comments: [comment, { path: 'a' }, null, { ...comment, line: '2' }] }));
  assert.equal(parsed.verdict, null);
  assert.deepEqual(parsed.comments, [{ ...comment, startLine: null }]);
  assert.equal(parseFindings('').valid, false);
  assert.deepEqual(parseFindings('null').comments, []);
});

test('places comments only on lines in the diff', () => {
  const comment = (line, startLine = null, file = 'src/A.kt') => ({ path: file, line, startLine, body: 'x' });
  const { placed, unplaced } = placeComments(
    [comment(2), comment(3, 1), comment(12, 2), comment(7), comment(1, null, 'logo.png'), comment(1, null, 'B.kt')], FILES,
  );
  assert.deepEqual(placed.map(({ line, start_line }) => [line, start_line]), [[2, undefined], [3, 1], [12, undefined]]);
  assert.equal(unplaced.length, 3);
});

test('writes the summary for each outcome', () => {
  assert.match(summary({ ...text, outcome: 'none' }), /Reviewed abcdef1 by Claude.*`\/review`/s);
  assert.match(summary({ ...text, outcome: 'committed', commit: '1234567890' }), /Committed \[1234567\]\(https:\/\/repo\/commit\/1234567890\)/);
  const refused = summary({ ...text, outcome: 'refused', problems: 'no', patch: '+```\n+x' });
  assert.match(refused, /break the review policy/);
  assert.match(refused, /````diff\n\+```\n\+x\n````/);
  assert.match(summary({ ...text, outcome: 'conflict' }), /no longer apply/);
});

test('replaces only its own verdict label', async () => {
  const calls = [];
  const github = {
    rest: {
      issues: {
        get: async () => ({ data: { labels: [{ name: 'deps: hold' }, { name: 'bug' }] } }),
        removeLabel: async ({ name }) => calls.push(['remove', name]),
        addLabels: async ({ labels }) => calls.push(['add', ...labels]),
      },
    },
  };
  await setVerdictLabel({ github, owner: 'o', repo: 'r', number: 1, verdict: 'accept' });
  assert.deepEqual(calls, [['remove', 'deps: hold'], ['add', 'deps: accept']]);
});

test('moves line comments to the summary when GitHub refuses them', async () => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'review-'));
  fs.writeFileSync(`${dir}/review.md`, '## Code review');
  fs.writeFileSync(`${dir}/findings.json`, JSON.stringify({ comments: [{ path: 'src/A.kt', line: 2, body: 'Broken.' }] }));
  const outputs = {};
  let event;
  await main({
    github: {
      paginate: async () => FILES,
      rest: { pulls: { listFiles() {}, createReview: async (review) => { event = review.event; throw new Error('422'); } } },
    },
    context: { repo: { owner: 'o', repo: 'r' } },
    core: { warning() {}, setOutput: (name, value) => { outputs[name] = value; } },
    env: { ...env, PR: '1', REVIEW_DIR: dir, RUNNER_TEMP: dir, AGENT_NAME: 'Claude', OUTCOME: 'committed', COMMIT: '1234567' },
  });
  assert.equal(event, 'COMMENT');
  assert.match(fs.readFileSync(outputs.body, 'utf8'), /`src\/A.kt:2`: Broken\./);
  assert.match(fs.readFileSync(outputs['unpushed-body'], 'utf8'), /no longer apply/);
});
