// Recall Lookup's outside clock. Runs on Cloudflare (Worker "recall-watch-clock").
//
// GitHub's own scheduler runs only some of the scheduled jobs, often hours late.
// This Worker asks GitHub to start the jobs on time instead. It only starts jobs:
// it reads no data and stores nothing. The schedules in the workflow files stay
// as a backup in case this clock stops.
//
// Needs one secret on the Worker, GITHUB_TOKEN: a fine-grained GitHub token
// limited to PrescriptionMart/recall-watch with "Actions: Read and write".
// The token expires; when it does, these requests fail and the daily health
// check reports the data job falling behind.
//
// Cloudflare cron times are UTC.
const REPO = 'PrescriptionMart/recall-watch';
const JOBS = {
  '7 */2 * * *': 'alerts.yml',   // FDA data, news and California notices, every 2 hours
  '37 12 * * *': 'health.yml',   // health check, 6:37 am Central standard time
};

async function start(workflow, env) {
  if (!env.GITHUB_TOKEN) throw new Error('GITHUB_TOKEN secret is not set on this Worker');
  const url = `https://api.github.com/repos/${REPO}/actions/workflows/${workflow}/dispatches`;
  for (let attempt = 1; attempt <= 3; attempt++) {
    const r = await fetch(url, {
      method: 'POST',
      headers: {
        'Authorization': `Bearer ${env.GITHUB_TOKEN}`,
        'Accept': 'application/vnd.github+json',
        'X-GitHub-Api-Version': '2022-11-28',
        'User-Agent': 'PrescriptionMart-RecallWatch-Clock/1.0',
        'Content-Type': 'application/json',
      },
      body: JSON.stringify({ ref: 'main' }),
    });
    if (r.status === 204) { console.log(`started ${workflow}`); return; }
    const text = (await r.text()).slice(0, 300);
    console.log(`attempt ${attempt}: GitHub answered ${r.status} for ${workflow}: ${text}`);
    // 401/403/404 mean the token is wrong or expired; retrying will not help.
    if (r.status < 500 && r.status !== 429) throw new Error(`GitHub refused to start ${workflow} (${r.status})`);
    await new Promise(res => setTimeout(res, attempt * 20000));
  }
  throw new Error(`GitHub did not start ${workflow} after 3 tries`);
}

export default {
  async scheduled(event, env, ctx) {
    // Any other schedule (such as a one-time extra time added to run it now)
    // starts the data job.
    const workflow = JOBS[event.cron] || 'alerts.yml';
    await start(workflow, env);
  },
  // No web page: visiting the Worker's address does nothing.
  async fetch() { return new Response('Not found', { status: 404 }); },
};
