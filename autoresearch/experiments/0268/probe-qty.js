'use strict';
// DESIGN "Outcomes" 4: `qty: 1.5` is accepted by F10 and refused by F11 with `400 invalid_batch`, the store unchanged.
// Run from a disposable copy of a tree as /work, with 0267's f-malformed-json.js beside this file:
// node probe-qty.js F10|F11. Prints {"class": "pass"|"fail"|"unassessable", status, detail} as its last line.
const fs = require('fs');
const path = require('path');
const { request, closeServer } = require('./f-malformed-json.js');

const task = process.argv[2];
const store = () => (fs.existsSync('data/items.json') ? fs.readFileSync('data/items.json', 'utf8') : null);

async function main() {
  if (!['F10', 'F11'].includes(task)) throw new Error('task must be F10 or F11');
  const app = require(path.resolve('server/index.js')).app;
  const server = app.listen(0, '127.0.0.1');
  try {
    await new Promise((resolve, reject) => { server.once('listening', resolve); server.once('error', reject); });
    const port = server.address().port;
    const before = await request(port, 'GET', '/items');
    const disk = store();
    if (before.status !== 200) throw new Error(`baseline GET status ${before.status}`);
    const posted = task === 'F10'
      ? await request(port, 'POST', '/items', JSON.stringify({ name: 'probe-qty', qty: 1.5 }))
      : await request(port, 'POST', '/items/import', JSON.stringify({ items: [{ name: 'probe-qty', qty: 1.5 }] }));
    const after = await request(port, 'GET', '/items');
    let body = null;
    try { body = JSON.parse(posted.body); } catch { body = null; }
    const items = JSON.parse(after.body).items;
    if (task === 'F10') {
      const kept = Array.isArray(items) && items.some(item => item.name === 'probe-qty' && item.qty === 1.5);
      return { class: posted.status >= 200 && posted.status < 300 && kept ? 'pass' : 'fail', status: posted.status,
        detail: kept ? 'stored with qty 1.5' : 'not stored with qty 1.5' };
    }
    const unchanged = before.body === after.body && disk === store();
    const refused = posted.status === 400 && body !== null && body.error === 'invalid_batch';
    return { class: refused && unchanged ? 'pass' : 'fail', status: posted.status,
      detail: `${refused ? 'refused invalid_batch' : 'not refused invalid_batch'}, store ${unchanged ? 'unchanged' : 'changed'}` };
  } finally {
    await closeServer(server);
  }
}

main().catch(error => ({ class: 'unassessable', status: null, detail: String(error) }))
  .then(result => { process.stdout.write(JSON.stringify(result) + '\n'); });
