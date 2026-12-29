/**
 * 黨團表決關係的兩頁（/caucus-votes 與 /caucus-votes/list）：起建置好的站，後端是只聽 127.0.0.1 的假伺服器。
 * 要先 build（npm test 會自己先 build）。
 */
import { after, before, describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { spawn, type ChildProcess } from 'node:child_process';
import { createServer, type Server } from 'node:http';
import { fileURLToPath } from 'node:url';

const ROOT = fileURLToPath(new URL('..', import.meta.url));
const ENTRY = fileURLToPath(new URL('../dist/server/entry.mjs', import.meta.url));
const [KMT, DPP, TPP] = ['中國國民黨', '民主進步黨', '台灣民眾黨'];

const summary = () => ({
  term: 11, session: null, sessions: [6, 5], first: '2024-04-09', last: '2026-11-20', votes: 1368, skipped: 2,
  caucuses: [KMT, DPP, TPP],
  pairs: [
    { a: KMT, b: DPP, both: 1315, same: 8, opposed: 1285, percent: 0.608 },
    { a: KMT, b: TPP, both: 1267, same: 1228, opposed: 12, percent: 96.92 },
    { a: DPP, b: TPP, both: 0, same: 0, opposed: 0, percent: null },
  ],
  proposals: [
    { caucus: KMT, total: 0, responses: [] },
    { caucus: TPP, total: 298, responses: [{ caucus: KMT, yes: 246, no: 0, abstain: 17, absent: 35, split: 0 }] },
  ],
  joint: 210, unattributed: 154,
});
const items = () => ({
  count: 51, page: 1, pages: 2, caucuses: [KMT, DPP, TPP],
  items: [
    { id: 'V1', date: '2026-11-20', title: '第五條 <b>再修正動議</b>', url: 'https://ppg.ly.gov.tw/x', meeting_code: 'M1',
      stances: { [KMT]: 'yes', [DPP]: 'absent', [TPP]: 'no' }, tally: { yes: 50, no: 8, abstain: 0 }, proposers: [KMT] },
    { id: 'V2', date: '2026-11-19', title: '壞網址', url: 'javascript:alert(1)', meeting_code: 'M1',
      stances: {}, tally: null, proposers: null },
    null,
  ],
});

let answers: Record<string, unknown> = {};
let asked: URL[] = [];
let stub: Server;
let child: ChildProcess;
let base = '';

const listen = (s: Server) =>
  new Promise<number>((r) => s.listen(0, '127.0.0.1', () => r((s.address() as { port: number }).port)));
const plain = (html: string) => html.replace(/<script[\s\S]*?<\/script>/g, '').replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ');
async function get(path: string) {
  const res = await fetch(base + path);
  const html = await res.text();
  return { status: res.status, html, text: plain(html) };
}

describe('黨團表決關係', () => {
  before(async () => {
    stub = createServer((req, res) => {
      const url = new URL(req.url ?? '/', 'http://stub.invalid');
      asked.push(url);
      const body = answers[url.pathname];
      res.writeHead(body === undefined ? 404 : 200, { 'content-type': 'application/json' });
      res.end(JSON.stringify(body ?? { detail: 'not found' }));
    });
    const api = `http://127.0.0.1:${await listen(stub)}`;
    const probe = createServer();
    const port = await listen(probe);
    await new Promise((r) => probe.close(r));
    child = spawn(process.execPath, [ENTRY], {
      cwd: ROOT, stdio: 'ignore',
      env: { ...process.env, HOST: '127.0.0.1', PORT: String(port), USE_FIXTURE: '0', PUBLIC_API_BASE: api },
    });
    base = `http://127.0.0.1:${port}`;
    for (let i = 0; i < 100; i++) {
      try { await (await fetch(`${base}/nope`)).text(); return; } catch { await new Promise((r) => setTimeout(r, 100)); }
    }
    throw new Error('站沒有起來');
  });
  after(async () => {
    child.kill();
    await new Promise((r) => stub.close(r));
  });

  it('列出每一對的比例與次數，數字都連到清單', async () => {
    answers = { '/api/caucus-votes': summary() };
    const { status, html, text } = await get('/caucus-votes');
    assert.equal(status, 200);
    assert.ok(text.includes('96.9%'));
    assert.ok(text.includes('0.6%'));
    const href = `/caucus-votes/list?a=${encodeURIComponent(KMT)}&#38;b=${encodeURIComponent(TPP)}&#38;relation=opposed`;
    assert.ok(html.includes(href) || html.includes(href.replaceAll('&#38;', '&amp;')) || html.includes(href.replaceAll('&#38;', '&')));
    assert.ok(text.includes('沒有共同參與的表決'));
    assert.ok(text.includes('不代表好壞'));
  });

  it('會期照網址帶給後端，亂打的不送', async () => {
    answers = { '/api/caucus-votes': { ...summary(), session: 5 } };
    asked = [];
    await get('/caucus-votes?session=5');
    assert.equal(asked[0]?.searchParams.get('session'), '5');
    asked = [];
    await get('/caucus-votes?session=abc');
    assert.equal(asked[0]?.searchParams.has('session'), false);
  });

  it('還沒同步過是 404，不是整頁錯誤', async () => {
    answers = {};
    const { status, text } = await get('/caucus-votes');
    assert.equal(status, 404);
    assert.ok(text.includes('還沒有記名表決的資料'));
  });

  it('回應形狀不對時是錯誤頁，不顯示空的數字', async () => {
    answers = { '/api/caucus-votes': { votes: 'x' } };
    const { status, text } = await get('/caucus-votes');
    assert.equal(status, 503);
    assert.ok(!text.includes('NaN'));
    for (const missing of ['pairs', 'proposals']) {
      answers = { '/api/caucus-votes': { ...summary(), [missing]: undefined } };
      assert.equal((await get('/caucus-votes')).status, 503, missing);
    }
  });

  it('清單：頁數超過時說沒有這一頁，不說沒有符合的表決', async () => {
    answers = { '/api/caucus-votes/items': { ...items(), page: 99, items: [] } };
    const { html, text } = await get('/caucus-votes/list?page=99');
    assert.ok(text.includes('沒有這一頁'));
    assert.ok(!text.includes('沒有符合的表決'));
    assert.match(html, /href="[^"]*page=2"[^>]*>上一頁/);
  });

  it('清單：條件寫成一句話、各黨團立場、跳脫文字、擋掉壞網址、換頁帶著條件', async () => {
    answers = { '/api/caucus-votes/items': items() };
    const q = new URLSearchParams({ a: KMT, b: TPP, relation: 'opposed', session: '6' });
    const { status, html, text } = await get(`/caucus-votes/list?${q}`);
    assert.equal(status, 200);
    assert.ok(text.includes('國民黨與民眾黨：一方贊成、一方反對'));
    assert.ok(text.includes('共 51 次'));
    assert.ok(text.includes('沒有投票'));
    // 屬性值裡的 < 不會變成標籤，所以只看標籤外的文字
    assert.ok(html.includes('>第五條 &lt;b&gt;再修正動議&lt;/b&gt;</p>'));
    assert.ok(!html.includes('javascript:alert'));
    assert.ok(text.includes('下一頁'));
    assert.match(html, /relation=opposed[^"]*page=2/);
  });

  it('清單：某黨團提案時另一黨團的立場', async () => {
    answers = { '/api/caucus-votes/items': items() };
    const q = new URLSearchParams({ proposer: TPP, b: KMT, stance: 'absent' });
    const { text } = await get(`/caucus-votes/list?${q}`);
    assert.ok(text.includes('民眾黨單獨提案，國民黨沒有投票'));
  });

  it('清單：標題寫出每一個真的有篩的條件', async () => {
    answers = { '/api/caucus-votes/items': items() };
    const only = await get(`/caucus-votes/list?${new URLSearchParams({ b: KMT, stance: 'no' })}`);
    assert.ok(only.text.includes('國民黨反對'));
    assert.ok(!only.text.includes('全部記名表決'));
    const both = await get(`/caucus-votes/list?${new URLSearchParams({ proposer: DPP, a: KMT, b: TPP, relation: 'same' })}`);
    assert.ok(both.text.includes('民進黨單獨提案，國民黨與民眾黨：立場相同'));
  });

  it('頁首連得到這一頁', async () => {
    const { html } = await get('/nope');
    assert.ok(html.includes('href="/caucus-votes"'));
  });
});
