// Writes the agent's inputs that come from GitHub to .review/, and its prompt.

const fs = require('fs');

const promptFor = (kind) => `Review the pull request described in .review/pull-request.json.

Read .review/harness/ci/review/instructions/common.md, then
.review/harness/ci/review/instructions/${kind === 'dependencies' ? 'dependencies' : 'code'}.md, and follow them.
`;

async function main({ github, context, env }) {
  const { owner, repo } = context.repo;
  const { data: pr } = await github.rest.pulls.get({ owner, repo, pull_number: Number(env.PR) });

  let ci = null;
  if (env.CI_RUN_ID) {
    const run_id = Number(env.CI_RUN_ID);
    const { data: run } = await github.rest.actions.getWorkflowRun({ owner, repo, run_id });
    const jobs = await github.paginate(github.rest.actions.listJobsForWorkflowRun, { owner, repo, run_id });
    // Jobs still running, such as this review's own, have no conclusion yet.
    ci = { url: run.html_url, jobs: jobs.map(({ name, status, conclusion }) => ({ name, status, conclusion })) };
  }

  fs.writeFileSync('.review/pull-request.json', JSON.stringify({
    repository: `${owner}/${repo}`,
    number: pr.number,
    url: pr.html_url,
    title: pr.title,
    author: pr.user.login,
    body: pr.body,
    base: pr.base.ref,
    base_sha: env.MERGE_BASE,
    head_sha: env.HEAD_SHA,
    ci,
  }, null, 2));
  if (env.REQUEST) fs.writeFileSync('.review/request.md', `${env.REQUEST}\n`);
  fs.writeFileSync('.review/prompt.md', promptFor(env.KIND));
}

module.exports = { main, promptFor };
