// Recall Watch health check.
//
// Runs the live page the way Courtney uses it and checks the whole chain:
//   1. FDA's recall database is answering and still adding recalls.
//   2. The news watch file on the live site is fresh.
//   3. The live site is serving what is in this repository.
//   4. The page loads, finishes its check, and shows no errors.
//   5. Every recall FDA has for the watch list in the last 180 days is on
//      the board (except IV and infusion products, which the page hides),
//      found by asking FDA directly, separately from the page.
//   6. Nothing is hidden as IV without explicit IV wording, and nothing
//      hidden as compounded is an FDA-approved product, each judged by a
//      separate rule from the page's, so a filter mistake cannot hide
//      recalls patients call about without anyone noticing.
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
const ymd = d => d.toISOString().slice(0, 10).replace(/-/g, '');
const ageDays = s => (Date.now() - Date.UTC(+s.slice(0, 4), +s.slice(4, 6) - 1, +s.slice(6, 8))) / 86400000;

// Same query the page makes: every drug recall posted in the window.
async function fdaAll(from, to) {
  let out = [];
  for (let skip = 0; skip <= 4000; skip += 1000) {
    const r = await get(FDA + '?search=report_date:[' + from + '+TO+' + to + ']&sort=report_date:desc&limit=1000' + (skip ? '&skip=' + skip : ''));
    if (r.status === 404) break;
    if (!r.ok) throw new Error('FDA returned HTTP ' + r.status);
    const d = await r.json();
    out = out.concat(d.results || []);
    if ((d.results || []).length < 1000 || d.meta.results.total <= skip + 1000) break;
  }
  return out;
}

(async () => {
  let pageSrc = '';

  // 1. FDA database
  try {
    const r = await get(FDA + '?sort=report_date:desc&limit=1');
    const newest = (await r.json()).results[0].report_date;
    const age = Math.floor(ageDays(newest));
    rec('FDA recall database is answering and current', age <= 21,
      'newest recall posted ' + newest.slice(4, 6) + '/' + newest.slice(6) + '/' + newest.slice(0, 4) + ', ' + age + ' days ago' +
      (age > 21 ? '. FDA normally posts weekly; if this persists, FDA has stalled, not the tool' : ''));
  } catch (e) { rec('FDA recall database is answering and current', false, 'could not reach FDA: ' + e.message); }

  // 2 and 3. News watch freshness, and live site matches the repo
  async function liveState() {
    const html = await (await get(SITE + '?hc=' + Date.now())).text();
    const alerts = await (await get(SITE + 'alerts.json?hc=' + Date.now())).json();
    return { html, alerts };
  }
  let live;
  try {
    live = await liveState();
    pageSrc = live.html;
    const hrs = (Date.now() - new Date(live.alerts.updated).getTime()) / 3600000;
    rec('News watch is fresh', hrs <= 30, 'last updated ' + hrs.toFixed(1) + ' hours ago, ' + live.alerts.items.length + ' stories on file' +
      (hrs > 30 ? '. The scheduled news job has not published in over a day' : ''));
    if (!live.alerts.items.length) rec('News watch has stories', false, 'the file is empty', 'warn');
  } catch (e) { rec('News watch is fresh', false, 'could not load the live site: ' + e.message); }

  // Compare against the repo's latest version at the moment of checking, not
  // the copy this job started with: the news job publishes newer news all day.
  function latest(name) {
    try {
      execFileSync('git', ['-C', REPO, 'fetch', '-q', '--depth=1', 'origin', 'main'], { stdio: 'ignore' });
      return execFileSync('git', ['-C', REPO, 'show', 'FETCH_HEAD:' + name]).toString();
    } catch (e) { return fs.readFileSync(path.join(REPO, name), 'utf8'); }
  }
  if (live && fs.existsSync(path.join(REPO, 'index.html')) && fs.existsSync(path.join(REPO, 'alerts.json'))) {
    // Page must match exactly; news may be newer than the repo but never older.
    const same = s => s.html === latest('index.html') &&
      s.alerts.updated >= JSON.parse(latest('alerts.json')).updated;
    let ok = same(live);
    if (!ok && !process.env.NO_WAIT) {          // a deploy may be mid-flight; give it a few minutes
      console.log('live site differs from the repo, waiting 4 minutes for any deploy in progress');
      await sleep(240000);
      try { live = await liveState(); pageSrc = live.html; ok = same(live); } catch (e) {}
    }
    rec('Live site is serving the latest version', ok, ok ? '' :
      'the live page or news file is behind the repository. A publish step failed; the next news run should republish it');
  }

  // 4 and 5. The page itself, end to end
  let browser;
  try {
    browser = await chromium.launch({ executablePath: CHROME, headless: true });
    const ctx = await browser.newContext({ viewport: { width: 1100, height: 900 } });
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
    await page.waitForFunction(() => !document.getElementById('checkBtn').disabled, null, { timeout: 120000 });
    const head = await page.textContent('#vhead'), meta = await page.textContent('#meta');
    rec('Page loads and finishes its check without errors', !errors.length && head !== 'Could not reach FDA',
      errors.length ? errors.join('; ') : 'banner: "' + head + '"');
    rec('Page reports no problems in its status line', !/failed|did not load|news watch last updated/i.test(meta), meta);

    // What FDA says should be on the board, asked independently of the page.
    const list = (await page.inputValue('#watchlist')).split('\n').map(s => s.trim()).filter(s => s.length > 1);
    const src = pageSrc || await page.content();
    const grab = n => { const m = src.match(new RegExp('var ' + n + ' = (/.*/[a-z]*);')); return m && eval(m[1]); };
    const IV = grab('IV_RE'), IVC = grab('IV_CAPS_RE'), SELF = grab('SELF_INJECT_RE');
    const isIV = t => IV && !SELF.test(t) && (IV.test(t) || IVC.test(t));
    const CMP = grab('COMPOUND_RE'), GLP = grab('GLP1_RE'), BRAND = grab('GLP1_BRAND_RE');
    const isComp = t => CMP && (CMP.test(t) || (GLP.test(t) && !BRAND.test(t)));
    const end = new Date(), from = ymd(new Date(end - 180 * 86400000)), to = ymd(end);
    const expected = new Map(), hiddenRecs = new Map(), compRecs = new Map();
    for (const r of await fdaAll(from, to)) {
      if (!r.recall_number || expected.has(r.recall_number)) continue;
      if (isIV(r.product_description || '')) { hiddenRecs.set(r.recall_number, r); continue; }
      if (isComp((r.product_description || '') + ' ' + (r.recalling_firm || ''))) { compRecs.set(r.recall_number, r); continue; }
      expected.set(r.recall_number, r);
    }
    const watchRe = list.map(t => new RegExp('(^|[^a-z0-9])' + t.toLowerCase().replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + '(?![a-z0-9])'));
    const watched = r => watchRe.some(x => x.test((r.product_description || '').toLowerCase()));
    const shownText = (await page.locator('.card .src').allTextContents()).join(' | ');
    const shown = new Set((shownText.match(/recall [A-Z]-\d{4}-\d{4}/g) || []).map(s => s.slice(7)));
    const missing = [...expected.keys()].filter(k => !shown.has(k));
    rec('Every FDA drug recall is on the page', !missing.length,
      expected.size + ' FDA drug recalls in the last 180 days after the IV and compounded filters, ' +
      (expected.size - missing.length) + ' shown' + (missing.length ? '. Missing: ' + missing.slice(0, 10).join(', ') : ''));
    // Watched drugs belong on the main board, not under Other.
    const mainText = (await page.locator('#results > .card .src, details.reviewed:not(.other) .card .src').allTextContents()).join(' | ');
    const onMain = new Set((mainText.match(/recall [A-Z]-\d{4}-\d{4}/g) || []).map(s => s.slice(7)));
    const misplaced = [...expected.values()].filter(r => watched(r) && !onMain.has(r.recall_number));
    rec('Watch-list recalls are on the main board', !misplaced.length,
      [...expected.values()].filter(watched).length + ' watch-list recalls' + (misplaced.length ? ', misplaced: ' + misplaced.slice(0, 5).map(r => r.recall_number).join(', ') : ', all on the main board'));
    const newest = [...expected.values()].filter(watched).sort((a, b) => b.report_date.localeCompare(a.report_date))[0];
    if (newest) rec('Newest watched recall is on the board', onMain.has(newest.recall_number),
      newest.recall_number + ', ' + newest.product_description.slice(0, 70) + ' (posted ' + newest.report_date + ')');
    const hiddenOnPage = +((meta.match(/(\d+) IV or infusion recall/) || [0, 0])[1]);
    rec('IV and infusion filter count matches', hiddenOnPage >= hiddenRecs.size,
      'page hid ' + hiddenOnPage + ', check counted ' + hiddenRecs.size + ' FDA records (the page also counts hidden news stories)', 'warn');
    // Independent rule: the route or container must say IV, not just a word
    // like "infusion" anywhere (it can be part of a company name).
    const EXPLICIT = /intravenous|\bi\.?v\.? (?:use|bag|push|solution|infusion|injection|only)|\b(?:im|sc) or iv\b|for (?:iv |intravenous )?infusion|infusion (?:bag|solution|container)|premix|piggyback|flexible container|viaflex|galaxy|\bin (?:\d+(?:\.\d+)?%\s*)?(?:dextrose|sodium chloride)/i;
    const doubtful = [...hiddenRecs.values()].filter(r => !EXPLICIT.test(r.product_description));
    rec('Nothing is wrongly hidden by the IV filter', !doubtful.length, doubtful.length
      ? 'hidden without clear IV wording, check these: ' + doubtful.slice(0, 5).map(r => r.recall_number + ' ' + r.product_description.slice(0, 60)).join('; ')
      : hiddenRecs.size + ' hidden, all clearly IV or infusion products');
    const compOnPage = +((meta.match(/(\d+) compounded recall/) || [0, 0])[1]);
    rec('Compounded filter count matches', compOnPage >= compRecs.size,
      'page hid ' + compOnPage + ', check counted ' + compRecs.size + ' FDA records (the page also counts hidden news stories)', 'warn');
    // Independent rule: FDA links approved products to its product label
    // database (the openfda field). Compounded products have no such link,
    // so a hidden record that has one, without compounding wording, is suspect.
    const approved = [...compRecs.values()].filter(r => r.openfda && Object.keys(r.openfda).length &&
      !/compound|outsourc|503\s?b/i.test(r.product_description + ' ' + r.recalling_firm));
    rec('Nothing hidden as compounded is an approved product', !approved.length, approved.length
      ? 'hidden as compounded but linked to an approved FDA product, check these: ' + approved.slice(0, 5).map(r => r.recall_number + ' ' + r.product_description.slice(0, 60)).join('; ')
      : compRecs.size + ' hidden, none linked to an approved FDA product');
  } catch (e) {
    rec('Page end-to-end check', false, e.message.split('\n')[0]);
  } finally { if (browser) await browser.close(); }

  const fails = results.filter(r => r.level === 'fail'), warns = results.filter(r => r.level === 'warn');
  const md = [
    '## Recall Watch health check: ' + (fails.length ? 'PROBLEM FOUND' : 'all good'),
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
