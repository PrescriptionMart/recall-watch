// Recall Lookup health check.
//
// Uses the live page the way an agent does on a call and checks the chain:
//   1. FDA's recall database is answering and still adding recalls.
//   2. The saved copy of FDA's data on the live site is current and complete.
//   3. The news watch on the live site is fresh.
//   4. The live site is serving what is in this repository.
//   5. The page loads its data with no errors.
//   6. Searching works: a real recall picked from FDA today is found by
//      recall number, drug name and NDC, and its lot number is reported as
//      listed when typed in the lot box.
//
// Exits 1 if anything fails. Writes health-report.md for the issue body and
// the GitHub job summary.
//
// Env: SITE_URL (default: the live site), CHROME_PATH, REPO_DIR (for
// comparing against the repo; default: this script's repo), NO_WAIT=1 to
// skip the deploy-in-progress wait.

const { chromium } = require('playwright-core');
const fs = require('fs');
const { execFileSync } = require('child_process');
const path = require('path');

const SITE = (process.env.SITE_URL || 'https://prescriptionmart.github.io/recall-watch/').replace(/\/?$/, '/');
const REPO = process.env.REPO_DIR || path.resolve(__dirname, '..', '..');
const CHROME = process.env.CHROME_PATH || '/usr/bin/google-chrome';
const FDA = 'https://api.fda.gov/drug/enforcement.json';
const SINCE = '20190101';

const results = [];
function rec(name, ok, detail, level) {
  results.push({ name, ok, detail: detail || '', level: ok ? 'ok' : (level || 'fail') });
  console.log((ok ? 'PASS ' : (level === 'warn' ? 'WARN ' : 'FAIL ')) + name + (detail ? '  -> ' + detail : ''));
}
const sleep = ms => new Promise(r => setTimeout(r, ms));

async function get(url, attempts = 3) {
  let last;
  for (let i = 0; i < attempts; i++) {
    if (i) await sleep(5000 * i);
    try {
      const r = await fetch(url, { cache: 'no-store', headers: { 'User-Agent': 'RecallWatch-HealthCheck/1.0' } });
      if (r.status === 429 || r.status >= 500) { last = new Error('HTTP ' + r.status); continue; }
      return r;
    } catch (e) { last = e; }
  }
  throw last;
}
const ageDays = s => (Date.now() - Date.UTC(+s.slice(0, 4), +s.slice(4, 6) - 1, +s.slice(6, 8))) / 86400000;

(async () => {
  let fdaExport = null, fdaTotal = null, sample = null, candidates = [];

  // 1. FDA database, and a real recall to search for
  try {
    const d = await (await get(FDA + '?search=report_date:[' + SINCE + '+TO+29991231]&sort=report_date:desc&limit=25')).json();
    fdaTotal = d.meta.results.total;
    const newest = d.results[0].report_date, age = Math.floor(ageDays(newest));
    rec('FDA recall database is answering and current', age <= 21,
      'newest recall posted ' + newest.slice(4, 6) + '/' + newest.slice(6) + '/' + newest.slice(0, 4) + ', ' + age + ' days ago' +
      (age > 21 ? '. FDA normally posts weekly; if this persists, FDA has stalled, not the tool' : ''));
    // Pick a recent recall with a plain lot number and an NDC, so every kind of search gets tested.
    candidates = d.results;
    fdaExport = JSON.parse(await (await get('https://api.fda.gov/download.json')).text()).results.drug.enforcement.export_date;
  } catch (e) { rec('FDA recall database is answering and current', false, 'could not reach FDA: ' + e.message); }

  // 2, 3 and 4. Saved FDA copy, news watch, live site matches repo
  async function liveState() {
    const html = await (await get(SITE + '?hc=' + Date.now())).text();
    const alerts = await (await get(SITE + 'alerts.json?hc=' + Date.now())).json();
    const recalls = await (await get(SITE + 'recalls.json?hc=' + Date.now())).json();
    let checked = null;
    try { checked = await (await get(SITE + 'checked.json?hc=' + Date.now())).json(); } catch (e) {}
    let early = null;
    try { early = await (await get(SITE + 'early.json?hc=' + Date.now())).json(); } catch (e) {}
    let updates = null;
    try { updates = await (await get(SITE + 'updates.json?hc=' + Date.now())).json(); } catch (e) {}
    return { html, alerts, recalls, checked, early, updates };
  }
  let live;
  try {
    live = await liveState();
    const lagDays = fdaExport ? (Date.parse(fdaExport) - Date.parse(live.recalls.exported)) / 86400000 : 0;
    const cut = live.recalls.rows.filter(r => /\.\.\.$/.test(r[6] || '')).length;
    rec('Saved lot lists are complete (none cut short)', cut === 0, cut ? cut + ' recalls have a lot list ending in "...", which can turn a recalled lot green' : 'no lot list cut short');
    rec('Saved copy of FDA data is current', lagDays <= 2,
      'built from FDA export of ' + live.recalls.exported + (fdaExport ? ', FDA latest export ' + fdaExport : '') +
      (lagDays > 2 ? '. The scheduled job has not picked up FDA\'s latest data' : ''));
    if (fdaTotal != null) {
      const diff = Math.abs(fdaTotal - live.recalls.rows.length);
      rec('Saved copy has every FDA drug recall since 2019', diff <= 25 || lagDays > 0,
        live.recalls.rows.length + ' saved, FDA reports ' + fdaTotal + (lagDays > 0 ? ' (FDA has newer data, counts will differ until the next refresh)' : ''));
    }
    if (live.checked) {
      const ch = (Date.now() - new Date(live.checked.checked).getTime()) / 3600000;
      // The outside clock starts the data job every 2 hours, so 8 hours means about 3 missed runs in a row:
      // most likely the clock's GitHub key expired or Cloudflare stopped (see .github/clock/worker.js).
      rec('Page checked FDA in the last 8 hours', ch <= 8, 'last checked ' + ch.toFixed(1) + ' hours ago' +
        (ch > 8 ? '. The data job has missed about 3 runs in a row. Check the outside clock in Cloudflare (recall-watch-clock): its GitHub key may have expired. Meanwhile run "Refresh FDA recall data and news" by hand' : ''));
    } else rec('Page checked FDA in the last 8 hours', false, 'checked.json is missing from the live site');
    const hrs = (Date.now() - new Date(live.alerts.updated).getTime()) / 3600000;
    rec('News watch is fresh', hrs <= 30, 'last updated ' + hrs.toFixed(1) + ' hours ago, ' + live.alerts.items.length + ' stories on file' +
      (hrs > 30 ? '. The scheduled news job has not published in over a day' : ''));
    if (live.early) {
      const eh = (Date.now() - new Date(live.early.checked).getTime()) / 3600000;
      const waiting = live.early.notices.filter(n => !(n.fda || []).length).length;
      rec('California early notices checked in the last day', eh <= 30 && live.early.notices.length > 0,
        'last checked ' + eh.toFixed(1) + ' hours ago, ' + live.early.notices.length + ' notices in the last 180 days, ' + waiting + ' not yet in FDA\'s data' +
        (eh > 30 ? '. The California step of the data job is failing; check its log (California\'s site may have changed)' : ''));
    } else rec('California early notices checked in the last day', false, 'early.json is missing from the live site');
    if (live.updates) {
      const uh = (Date.now() - new Date(live.updates.checked).getTime()) / 3600000;
      rec('FDA update tracking ran in the last day', uh <= 30,
        'last ran ' + uh.toFixed(1) + ' hours ago, ' + live.updates.updates.length + ' updates on file since ' + live.updates.since +
        (uh > 30 ? '. The "Record FDA\'s updates to existing recalls" step of the data job is failing; check its log' : ''));
    } else rec('FDA update tracking ran in the last day', false, 'updates.json is missing from the live site');
  } catch (e) { rec('Live site data loads', false, 'could not load the live site: ' + e.message); }

  // Compare against the repo's latest version at the moment of checking, not
  // the copy this job started with: the scheduled job publishes all day.
  function latest(name) {
    try {
      execFileSync('git', ['-C', REPO, 'fetch', '-q', '--depth=1', 'origin', 'main'], { stdio: 'ignore' });
      return execFileSync('git', ['-C', REPO, 'show', 'FETCH_HEAD:' + name], { maxBuffer: 64 * 1024 * 1024 }).toString();
    } catch (e) { return fs.readFileSync(path.join(REPO, name), 'utf8'); }
  }
  if (live && fs.existsSync(path.join(REPO, 'index.html')) && fs.existsSync(path.join(REPO, 'recalls.json'))) {
    const same = s => s.html === latest('index.html') &&
      s.alerts.updated >= JSON.parse(latest('alerts.json')).updated &&
      s.recalls.exported >= JSON.parse(latest('recalls.json')).exported;
    let ok = same(live);
    if (!ok && !process.env.NO_WAIT) {
      console.log('live site differs from the repo, waiting 4 minutes for any deploy in progress');
      await sleep(240000);
      try { live = await liveState(); ok = same(live); } catch (e) {}
    }
    rec('Live site is serving the latest version', ok, ok ? '' :
      'the live page or its data is behind the repository. A publish step failed; the next scheduled run should republish it');
  }

  // 5 and 6. The page itself, searched like an agent would
  let browser;
  try {
    browser = await chromium.launch({ executablePath: CHROME, headless: true });
    const ctx = await browser.newContext({ viewport: { width: 1200, height: 900 } });
    // Fetch everything through Node so the check runs the same behind a proxy.
    await ctx.route('**/*', async route => {
      try {
        const r = await get(route.request().url(), 2);
        const body = Buffer.from(await r.arrayBuffer());
        const headers = {};
        r.headers.forEach((v, k) => { if (!/^(content-encoding|content-length|transfer-encoding)$/i.test(k)) headers[k] = v; });
        await route.fulfill({ status: r.status, headers, body });
      } catch (e) { await route.abort(); }
    });
    const page = await ctx.newPage();
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.goto(SITE + '?hc=' + Date.now());
    await page.waitForFunction(() => /Checked with FDA|FDA data current to/.test(document.getElementById('asof').textContent) ||
      /straight to FDA/.test(document.getElementById('count').textContent), null, { timeout: 120000 });
    const asof = await page.textContent('#asof'), links = await page.locator('#summary .quick').count();
    rec('Page loads the saved FDA data without errors', !errors.length && /Checked with FDA/.test(asof) && links === 3,
      errors.length ? errors.join('; ') : asof + ', ' + links + ' summary links');

    // Pick a recent recall the saved copy has (FDA's live search can be days ahead of the weekly file the page
    // copies), with a plain lot number and an NDC, so every kind of search gets tested.
    const saved = new Set(live ? live.recalls.rows.map(r => r[0]) : []);
    const pool = candidates.filter(r => /^[DFZ]-\d{4}-\d{4}$/.test(r.recall_number || '') && saved.has(r.recall_number));
    sample = pool.find(r => /\d/.test(r.code_info || '') && ((r.openfda || {}).package_ndc || []).length) || pool[0] || null;
    if (!sample && candidates.length) rec('Search checks have a recall to test', false, 'none of FDA\'s 25 newest recalls are in the saved copy');
    if (sample) {
      // Only result rows count: the "no match" message repeats what was typed.
      const search = async (q, lot) => {
        await page.fill('#q', q); await page.fill('#lot', lot || '');
        await page.waitForTimeout(400);
        return (await page.locator('.row').allInnerTexts()).join('\n');
      };
      const num = sample.recall_number;
      let text = await search(num);
      rec('Search by recall number finds it', text.includes(num), num);
      const o = sample.openfda || {};
      const word = ((o.generic_name || [])[0] || (o.brand_name || [])[0] || sample.product_description.split(/[ ,]/)[0]).split(/[ ,]/)[0];
      text = await search(word);
      rec('Search by drug name finds it', text.includes(num), '"' + word + '"');
      const ndc = (o.package_ndc || [])[0];
      if (ndc) {
        text = await search(ndc);
        rec('Search by NDC finds it', text.includes(num), ndc);
      }
      // Split the lot list the same way the page does, and pick a real lot-like code (letters and digits, or 5+ digits), not a date.
      const lot = (sample.code_info || '').split(/[\s,;:\/()\[\]{}"'&*+=|]+/).map(t => t.replace(/^[.#-]+|[.#-]+$/g, ''))
        .find(t => /^[A-Z0-9-]{4,20}$/i.test(t) && /\d/.test(t) && (/[A-Z]/i.test(t) || t.replace(/-/g, '').length >= 5) && !/^(?:lot|exp)/i.test(t));
      if (lot) {
        text = await search(word, lot);
        rec('Lot number check says the lot is part of the recall', /is part of this recall/.test(text) && text.includes(num) && (await page.locator('.verdict.hit').count()) === 1, 'lot ' + lot + ' on ' + num);
      }
    }
  } catch (e) {
    rec('Page end-to-end check', false, e.message.split('\n')[0]);
  } finally { if (browser) await browser.close(); }

  const fails = results.filter(r => r.level === 'fail'), warns = results.filter(r => r.level === 'warn');
  const md = [
    '## Recall Lookup health check: ' + (fails.length ? 'PROBLEM FOUND' : 'all good'),
    '',
    'Checked ' + new Date().toUTCString() + ' against ' + SITE,
    '',
    '| Check | Result | Detail |', '|---|---|---|',
    ...results.map(r => '| ' + r.name + ' | ' + (r.level === 'ok' ? 'OK' : r.level === 'warn' ? 'Warning' : '**FAILED**') +
      ' | ' + r.detail.replace(/\|/g, '/') + ' |'),
  ].join('\n') + '\n';
  fs.writeFileSync('health-report.md', md);
  if (process.env.GITHUB_STEP_SUMMARY) fs.appendFileSync(process.env.GITHUB_STEP_SUMMARY, md);
  console.log('\n' + (fails.length ? fails.length + ' failed' : 'all checks passed') + (warns.length ? ', ' + warns.length + ' warning(s)' : ''));
  process.exit(fails.length ? 1 : 0);
})();
