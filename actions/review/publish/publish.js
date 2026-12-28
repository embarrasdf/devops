// Posts an agent's review: comments on lines, a verdict label, and the text of the summary comment.
// The agent only wrote files, so what reaches GitHub is decided here, whichever agent it was.

const fs = require('fs');

const VERDICTS = ['accept', 'accept with follow-ups', 'update code', 'hold', 'reject'];
const LABEL_PREFIX = 'deps: ';
const MAX_COMMENTS = 30;
const MAX_COMMENT_LENGTH = 6000;

// The new-side line numbers each hunk of a file's patch shows, as a list of sets: a comment can only
// go on those, and a range has to stay within one hunk.
function hunkLines(patch) {
  const hunks = [];
  let line = 0;
  for (const text of (patch ?? '').split('\n')) {
    const header = /^@@ -\d+(?:,\d+)? \+(\d+)/.exec(text);
    if (header) {
      line = Number(header[1]);
      hunks.push(new Set());
    } else if (hunks.length && (text.startsWith('+') || text.startsWith(' '))) {
      hunks[hunks.length - 1].add(line);
      line += 1;
    }
  }
  return hunks;
}

// The findings file, with anything malformed left out.
function parseFindings(text) {
  let data;
  try {
    data = JSON.parse(text);
  } catch {
    return { verdict: null, comments: [], valid: false };
  }
  const comments = (Array.isArray(data?.comments) ? data.comments : [])
    .filter((c) => typeof c?.path === 'string' && Number.isInteger(c.line) && typeof c.body === 'string' && c.body.trim())
    .slice(0, MAX_COMMENTS)
    .map((c) => ({
      path: c.path,
      line: c.line,
      startLine: Number.isInteger(c.start_line) && c.start_line < c.line ? c.start_line : null,
      body: c.body.slice(0, MAX_COMMENT_LENGTH),
    }));
  return { verdict: VERDICTS.includes(data?.verdict) ? data.verdict : null, comments, valid: true };
}

// Splits comments into ones GitHub will accept on the diff and the rest.
function placeComments(comments, files) {
  const hunksByPath = new Map(files.map((file) => [file.filename, hunkLines(file.patch)]));
  const placed = [];
  const unplaced = [];
  for (const comment of comments) {
    const hunk = (hunksByPath.get(comment.path) ?? []).find((lines) => lines.has(comment.line));
    if (!hunk) {
      unplaced.push(comment);
      continue;
    }
    const range = comment.startLine !== null && hunk.has(comment.startLine)
      ? { start_line: comment.startLine, start_side: 'RIGHT' }
      : {};
    placed.push({ path: comment.path, line: comment.line, side: 'RIGHT', body: comment.body, ...range });
  }
  return { placed, unplaced };
}

const fence = (language, text) => {
  // Longer than any run of backticks inside, so the text can't close the block.
  const longest = Math.max(2, ...[...text.matchAll(/`+/g)].map((match) => match[0].length));
  const ticks = '`'.repeat(longest + 1);
  return `${ticks}${language}\n${text}\n${ticks}`;
};

// The summary comment. outcome: none, committed, refused or conflict.
function summary({ review, unplaced, outcome, problems, patch, commit, agent, env }) {
  const parts = [review.trim()];
  if (unplaced.length) {
    parts.push('### Comments on other lines', unplaced.map((c) => `- \`${c.path}:${c.line}\`: ${c.body}`).join('\n'));
  }
  if (outcome === 'committed') {
    parts.push(`**Committed [${commit.slice(0, 7)}](${env.REPO_URL}/commit/${commit})** with the changes above. CI builds and tests it.`);
  } else if (outcome === 'refused' || outcome === 'conflict') {
    parts.push(
      outcome === 'refused'
        ? "**The changes above weren't committed:** they break the review policy."
        : "**The changes above weren't committed:** they no longer apply.",
      fence('text', problems.slice(0, 4000).trim()),
      `<details><summary>The proposed changes</summary>\n\n${fence('diff', patch.slice(0, 30000))}\n\n</details>`,
    );
  }
  const command = env.KIND === 'dependencies' ? '/dependency-review' : '/review';
  parts.push(
    `<sub>Reviewed ${env.HEAD_SHA.slice(0, 7)} by ${agent}. [Workflow run](${env.RUN_URL}). `
    + `Comment \`${command}\`, optionally with a request, to review again.</sub>\n`
    + `<!-- fingerprint: ${env.FINGERPRINT} -->`,
  );
  return `${parts.join('\n\n')}\n`;
}

async function setVerdictLabel({ github, owner, repo, number, verdict }) {
  const label = `${LABEL_PREFIX}${verdict}`;
  const { data: pr } = await github.rest.issues.get({ owner, repo, issue_number: number });
  const names = pr.labels.map((l) => l.name);
  for (const name of names.filter((n) => n.startsWith(LABEL_PREFIX) && n !== label)) {
    await github.rest.issues.removeLabel({ owner, repo, issue_number: number, name });
  }
  if (!names.includes(label)) await github.rest.issues.addLabels({ owner, repo, issue_number: number, labels: [label] });
}

async function main({ github, context, core, env }) {
  const { owner, repo } = context.repo;
  const number = Number(env.PR);
  const read = (file) => (file && fs.existsSync(file) ? fs.readFileSync(file, 'utf8') : '');

  const review = read(`${env.REVIEW_DIR}/review.md`);
  if (!review.trim()) throw new Error('The review is empty.');
  const findings = parseFindings(read(`${env.REVIEW_DIR}/findings.json`));
  if (!findings.valid) core.warning("findings.json is missing or isn't valid JSON, so there are no comments on lines.");

  const files = await github.paginate(github.rest.pulls.listFiles, { owner, repo, pull_number: number, per_page: 100 });
  let { placed, unplaced } = placeComments(findings.comments, files);
  if (placed.length) {
    try {
      // Always a plain comment: an agent's review never approves a pull request or blocks it.
      await github.rest.pulls.createReview({
        owner, repo, pull_number: number, commit_id: env.HEAD_SHA, event: 'COMMENT',
        body: 'Comments on specific lines. The summary is in a separate comment.', comments: placed,
      });
    } catch (error) {
      core.warning(`Commenting on lines failed, so the comments are in the summary: ${error.message}`);
      unplaced = findings.comments;
    }
  }

  if (env.KIND === 'dependencies' && findings.verdict) {
    await setVerdictLabel({ github, owner, repo, number, verdict: findings.verdict });
  }

  const text = {
    review, unplaced, env, agent: env.AGENT_NAME, commit: env.COMMIT,
    problems: read(env.PROBLEMS), patch: read(`${env.REVIEW_DIR}/changes.patch`),
  };
  const write = (output, outcome) => {
    const file = `${env.RUNNER_TEMP}/${output}.md`;
    fs.writeFileSync(file, summary({ ...text, outcome }));
    core.setOutput(output, file);
  };
  write('body', env.OUTCOME || 'none');
  // The push comes after the comment, and replaces it with this one if it fails.
  if (env.OUTCOME === 'committed') write('unpushed-body', 'conflict');
}

module.exports = { hunkLines, main, parseFindings, placeComments, setVerdictLabel, summary };
