// An open page loads itself once after Fletchery was updated, and not again (portal.js, `seenVersion`).
const assert = require('node:assert/strict');
const fs = require('node:fs');
const http = require('node:http');
const path = require('node:path');
const {chromium} = require('playwright');
const demo = require('./demo.cjs');

const types = {'.html': 'text/html', '.js': 'text/javascript', '.css': 'text/css', '.json': 'application/json', '.webmanifest': 'application/manifest+json'};
let version = 'one', loads = 0, summaries = 0;
const server = http.createServer((req, res) => {
  const url = req.url.split('?')[0];
  const send = (code, body, type) => { res.writeHead(code, {'Content-Type': type}); res.end(body); };
  if (url === '/api/summary') { summaries++; return send(200, JSON.stringify({...demo.summary(), version, desktop: false, controls: false}), types['.json']); }
  if (url === '/api/live') return send(200, JSON.stringify(demo.live(true)), types['.json']);
  if (url.startsWith('/api/') || url === '/sw.js') return send(404, '{}', types['.json']);
  if (url === '/') loads++;
  const file = path.join(__dirname, 'portal', url === '/' ? 'index.html' : path.basename(url));
  return fs.existsSync(file) ? send(200, fs.readFileSync(file), types[path.extname(file)] || 'application/octet-stream') : send(404, '{}', types['.json']);
});
const until = async (test, what) => { for (let i = 0; i < 600 && !test(); i++) await new Promise(r => setTimeout(r, 100)); assert.ok(test(), what); };

(async () => {
  await new Promise(done => server.listen(0, '127.0.0.1', done));
  const executablePath = process.env.FLETCHERY_BROWSER;
  const browser = await chromium.launch(executablePath ? {executablePath} : {channel: 'msedge'});
  try {
    const page = await browser.newPage();
    if (process.env.FLETCHERY_SLOW) await (await page.context().newCDPSession(page)).send('Emulation.setCPUThrottlingRate', {rate: Number(process.env.FLETCHERY_SLOW)});
    await page.goto('http://127.0.0.1:' + server.address().port + '/');
    await until(() => summaries >= 2, 'the page keeps asking');
    assert.equal(loads, 1, 'the same version never reloads the page');
    version = 'two';
    await until(() => loads === 2, 'a new version loads the page again');
    const seen = summaries;
    await until(() => summaries >= seen + 3, 'the new page keeps asking');
    assert.equal(loads, 2, 'and only once');
    console.log('reload after an update passed');
  } finally {
    await browser.close();
    server.close();
  }
})().catch(e => { console.error(e); process.exit(1); });
