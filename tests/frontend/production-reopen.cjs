const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { once } = require('node:events');
const { mkdtemp, rm } = require('node:fs/promises');
const { tmpdir } = require('node:os');
const { join } = require('node:path');
const { firefox } = require(process.env.ENSOUND_PLAYWRIGHT || 'playwright');

const development = process.env.ENSOUND_BROWSER_TARGET === 'development';
const api = development ? 'https://ensound-up-dev.onrender.com' : 'https://ensound-up-payment-prod.onrender.com';
const origin = 'http://localhost:5173';
const app = origin + (development ? '/EnSound-UP-dev/' : '/-EnSound-UP/');
const fixture = spawn(process.env.ENSOUND_TEST_PYTHON || 'python3', ['tests/frontend/fixture.py']);
const vite = spawn(process.execPath, ['node_modules/vite/bin/vite.js', 'preview', '--host', 'localhost', '--port', '5173', '--strictPort', '--mode', development ? 'production' : 'production-site', '--outDir', development ? 'dist-dev' : 'dist']);
const nextOutput = async child => (await once(child.stdout, 'data'))[0].toString();

(async () => {
  const profiles = await mkdtemp(join(tmpdir(), 'ensound-browser-'));
  let context;
  try {
    const [info] = await Promise.all([nextOutput(fixture), nextOutput(vite)]);
    const local = 'http://127.0.0.1:' + JSON.parse(info).port;
    const post = async (path, payload) => {
      const response = await fetch(local + path, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)});
      assert.equal(response.ok, true, path);
      return response;
    };
    const { email } = await (await post('/__fixture__/reset', {})).json();
    const order = await (await post('/orders', {email})).json();
    const emailToken = async () => (await (await fetch(local + '/__fixture__/email')).json()).token;
    await post('/orders/verify-email', {token: await emailToken()});
    const { fields } = await (await post('/orders/' + order.order_id + '/checkout', {})).json();
    assert.equal((await (await post('/__fixture__/pay', {fields})).json()).ack, '1|OK');

    let failStatus = false;
    async function start(profile) {
      const ctx = await firefox.launchPersistentContext(join(profiles, profile), {headless: true, serviceWorkers: 'block'});
      await ctx.route('**/*', async route => {
        const request = route.request();
        const url = new URL(request.url());
        if (url.origin === origin && request.url().startsWith(app)) return route.continue();
        if (url.origin !== api || url.pathname.startsWith('/__fixture__/')) return route.abort();
        const headers = {
          'access-control-allow-origin': origin,
          'access-control-allow-methods': 'GET,POST,OPTIONS',
          'access-control-allow-headers': 'content-type,authorization,x-device-id',
        };
        if (request.method() === 'OPTIONS') return route.fulfill({status: 204, headers});
        if (failStatus && url.pathname === '/access/status') return route.abort();
        const forwarded = Object.fromEntries(Object.entries(request.headers()).filter(([name]) =>
          ['content-type', 'authorization', 'x-device-id'].includes(name)));
        const response = await fetch(local + url.pathname + url.search, {
          method: request.method(), headers: {...forwarded, Origin: origin},
          body: request.postData() ?? undefined, redirect: 'error',
        });
        headers['content-type'] = response.headers.get('content-type') || 'application/json';
        let body = Buffer.from(await response.arrayBuffer());
        if (url.pathname === '/access/claim.js') {
          body = Buffer.from(body.toString().replace(origin + '/EnSound-UP-dev/', app));
        }
        await route.fulfill({status: response.status, headers, body});
      });
      return ctx;
    }
    const panel = page => page.getByRole('region', {name: /Purchase and access/});
    async function showPanel(page) {
      if (!await panel(page).isVisible()) {
        await page.getByRole('button', {name: /解鎖完整版|Unlock Full|管理完整版|Manage Full Access/}).first().click();
      }
    }
    const status = (page, pattern) => panel(page).getByRole('status').filter({hasText: pattern}).waitFor();
    const full = page => status(page, /Full Access is active/);
    const free = page => status(page, /Free access\. Already purchased/);

    context = await start('buyer');
    let page = context.pages()[0];
    await page.goto(app);
    await page.getByRole('button', {name: 'EN', exact: true}).first().click();
    for (const name of ['Sentence', 'Vowel Sounds', 'Vowel Guided Practice', 'Vowel Choose 2', 'Consonant Practice']) {
      await page.getByRole('button', {name, exact: true}).first().click();
      await page.getByRole('button', {name, exact: true}).first().waitFor();
    }
    await page.getByRole('button', {name: 'Vowel Basics', exact: true}).first().click();
    await page.locator('.vowel-basics-map').first().waitFor();
    await page.getByRole('button', {name: 'Vowel Test', exact: true}).first().click();
    await page.getByText('15 vowel sounds · 10 questions', {exact: true}).first().waitFor();
    await page.getByRole('button', {name: 'Consonant Test', exact: true}).first().click();
    await page.getByRole('button', {name: /Start.*Test/}).first().waitFor();
    console.log('PASS latest Vowel Basics, Vowel Test and Consonant Test are accessible');

    await page.goto(app);
    await showPanel(page);
    await free(page);
    await panel(page).getByLabel('Email', {exact: true}).fill(email);
    await panel(page).getByRole('button', {name: /Request access email/}).click();
    await status(page, /Access email request received/);
    await page.goto(api + '/access/claim#token=' + await emailToken());
    await page.getByRole('button', {name: /Confirm and continue/}).click();
    await page.waitForURL(app);
    await showPanel(page);
    await full(page);
    await page.reload();
    await showPanel(page);
    await full(page);
    await context.close();
    console.log('PASS paid claim page redirects and activates a device, reload preserves access');

    failStatus = true;
    context = await start('buyer');
    page = context.pages()[0];
    await page.goto(app);
    await showPanel(page);
    await status(page, /Unavailable\. Please retry/);
    failStatus = false;
    await panel(page).getByRole('button', {name: /Recheck this device/}).click();
    await full(page);
    await page.reload();
    await page.getByRole('button', {name: 'Consonant Test', exact: true}).first().click();
    await page.getByRole('button', {name: /Start.*Test/}).first().click();
    for (let index = 0; index < 10; index++) {
      await page.locator('.challenge-sound').click();
      await page.locator('.challenge-choices button').first().click();
      await page.getByRole('button', {name: /^(Next|See result)/}).click();
    }
    await page.getByText('Test complete', {exact: true}).waitFor();
    await page.locator('.diagnostic-results h1').filter({hasText: /^\d+ \/ 10$/}).waitFor();
    console.log('PASS Full Access permits all ten consonant questions and displays scored results');
    await context.close();
    console.log('PASS real browser close and reopen retains credential; network failure recovers on recheck');

    context = await start('separate');
    page = context.pages()[0];
    await page.goto(app + '?uiPreview=1');
    await showPanel(page);
    await free(page);
    assert.equal(await page.getByText(/UI preview only|Dev Access/).count(), 0);
    assert.equal(await page.getByText(/EnSound UP · Development/).count(), development ? 1 : 0);
    assert.equal((await (await fetch(local + '/__fixture__/counts')).json()).devices, 1);
    console.log('PASS separate profile remains FREE, one synthetic authorized device');

    await panel(page).getByRole('button', {name: /Recheck this device/}).click();
    await status(page, /No device credential was found/);
    console.log('PASS recheck without a device gives visible recovery instructions');

    await context.close();
    await post('/__fixture__/state', {refund: 'refund_pending'});
    context = await start('buyer');
    page = context.pages()[0];
    await page.goto(app);
    await showPanel(page);
    await status(page, /Access is invalid or revoked|No device credential was found/);
    await post('/__fixture__/state', {refund: 'refunded'});
    await panel(page).getByRole('button', {name: /Recheck this device/}).click();
    await status(page, /Access is invalid or revoked|No device credential was found/);
    console.log('PASS refund pending immediately denies access and confirmed refund stays locked');
  } finally {
    if (context) await context.close();
    for (const child of [fixture, vite]) if (child.exitCode === null) child.kill('SIGTERM');
    await rm(profiles, {recursive: true, force: true});
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
