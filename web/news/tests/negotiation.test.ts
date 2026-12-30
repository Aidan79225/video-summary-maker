/**
 * 黨團協商時間軸的三頁（/negotiations、/negotiations/law、/negotiations/meeting）：起建置好的站，後端是只聽
 * 127.0.0.1 的假伺服器。要先 build（npm test 會自己先 build）。
 */
import { after, before, describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { spawn, type ChildProcess } from 'node:child_process';
import { createServer, type Server } from 'node:http';
import { fileURLToPath } from 'node:url';

const ROOT = fileURLToPath(new URL('..', import.meta.url));
const ENTRY = fileURLToPath(new URL('../dist/server/entry.mjs', import.meta.url));
const [KMT, DPP, TPP] = ['中國國民黨', '民主進步黨', '台灣民眾黨'];

const index = () => ({
  term: 11, negotiations: 261, without_law: 65, votes: 1370, votes_linked: 412,
  laws: [
    { law: '住宅法', drafts: ['居住保障法'], negotiations: 3, votes: 6, first: '2025-03-01', last: '2026-01-20', stages: ['三讀'] },
    { law: '地質法', drafts: [], negotiations: 1, votes: 0, first: '2025-03-01', last: '2025-03-01', stages: [] },
  ],
});
const timeline = () => ({
  term: 11, law: '住宅法', drafts: ['居住保障法'], caucuses: [KMT, DPP, TPP], votes: 1,
  pairs: [{ a: KMT, b: TPP, both: 1, same: 0, opposed: 1, percent: 0 }],
  events: [
    { kind: 'negotiation', code: '黨團協商-1', first: '2026-01-05', last: '2026-01-05', url: 'https://ppg.ly.gov.tw/a', unit: '內政委員會',
      speakers: { caucuses: [{ caucus: KMT, count: 0 }, { caucus: TPP, count: 12 }], chair: 4, others: 2 }, stages: [], votes: [] },
    { kind: 'negotiation', code: '黨團協商-2', first: '2026-01-09', last: '2026-01-09', url: '', unit: '', speakers: null, stages: [], votes: [] },
    { kind: 'plenary', code: '院會-1', first: '2026-01-16', last: '2026-01-20', url: 'javascript:alert(1)', unit: '', speakers: null,
      stages: ['宣讀協商結論', '三讀'],
      votes: [{ id: 'V1', date: '2026-01-16', title: '第三條 <b>再修正動議</b>', url: '', meeting_code: '院會-1',
        stances: { [KMT]: 'yes', [DPP]: 'no', [TPP]: 'no' }, tally: { yes: 52, no: 58, abstain: 0 } }] },
  ],
});
const transcript = () => ({
  code: '黨團協商-1', date: '2026-01-05', unit: '內政委員會', topic: '「住宅法第三條條文修正草案」案。', laws: ['住宅法'],
  url: 'https://ppg.ly.gov.tw/a', caucuses: [KMT, DPP, TPP], count: 102, page: 1, pages: 2,
  speeches: [
    { order: 0, speaker: '甲', role: '主席', caucus: KMT, text: '開會。\n現在開始。' },
    { order: 1, speaker: '己', role: '委員', caucus: TPP, text: '我們<script>有不同意見</script>。' },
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
const enc = encodeURIComponent;

describe('黨團協商時間軸', () => {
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

  it('列出每部法，分成有沒有記名表決，並說清楚接不上的有多少', async () => {
    answers = { '/api/negotiations': index() };
    const { status, html, text } = await get('/negotiations');
    assert.equal(status, 200);
    assert.ok(html.includes(`/negotiations/law?name=${enc('住宅法')}`));
    assert.ok(text.includes('協商 3 場'));
    assert.ok(text.includes('412'));
    assert.ok(text.includes('958'));
    assert.ok(text.indexOf('住宅法') < text.indexOf('地質法'));
  });

  it('用名稱找法案；找不到時說清楚', async () => {
    answers = { '/api/negotiations': index() };
    const hit = await get(`/negotiations?q=${enc('地質')}`);
    assert.ok(hit.text.includes('地質法'));
    assert.ok(!hit.html.includes(`name=${enc('住宅法')}`));
    assert.ok((await get(`/negotiations?q=${enc('居住保障')}`)).html.includes(`name=${enc('住宅法')}`));
    const miss = await get(`/negotiations?q=${enc('<i>沒有')}`);
    assert.ok(miss.text.includes('沒有符合的法案'));
    // 搜尋框屬性值裡的 < 不會變成標籤，所以只看標籤外的文字
    assert.ok(miss.html.includes('「&lt;i&gt;沒有」'));
  });

  it('時間軸：協商、院會與表決照順序，附各黨團立場與發言段數', async () => {
    answers = { '/api/negotiations/law': timeline() };
    asked = [];
    const { status, html, text } = await get(`/negotiations/law?name=${enc('住宅法')}`);
    assert.equal(status, 200);
    assert.equal(asked[0]?.searchParams.get('name'), '住宅法');
    assert.ok(text.indexOf('內政委員會') < text.indexOf('宣讀協商結論'));
    assert.ok(text.includes('民眾黨 12'));
    assert.ok(text.includes('居住保障法'));
    assert.ok(text.includes('國民黨 0'));
    assert.ok(html.includes(`/negotiations/meeting?code=${enc('黨團協商-1')}`));
    assert.ok(!html.includes(`/negotiations/meeting?code=${enc('黨團協商-2')}`));
    assert.ok(text.includes('沒有公報逐字紀錄'));
    assert.ok(html.includes('第三條 &lt;b&gt;再修正動議&lt;/b&gt;'));
    assert.ok(!html.includes('javascript:alert'));
  });

  it('逐字紀錄：標黨團與主席、跳脫文字、可只看一個黨團、換頁帶著條件', async () => {
    answers = { '/api/negotiations/meeting': transcript() };
    asked = [];
    const { status, html, text } = await get(`/negotiations/meeting?code=${enc('黨團協商-1')}&caucus=${enc(TPP)}`);
    assert.equal(status, 200);
    assert.equal(asked[0]?.searchParams.get('caucus'), TPP);
    assert.ok(html.includes('&lt;script&gt;有不同意見'));
    assert.ok(text.includes('主席'));
    assert.match(html, /caucus=[^"]*page=2/);
    assert.ok(html.includes(`/negotiations/law?name=${enc('住宅法')}`));
  });

  it('搜尋不分台與臺', async () => {
    const data = index();
    data.laws[0]!.law = '臺灣未來帳戶特別條例';
    answers = { '/api/negotiations': data };
    for (const q of ['台灣未來', '臺灣未來']) {
      assert.ok((await get(`/negotiations?q=${enc(q)}`)).html.includes(enc('臺灣未來帳戶特別條例')), q);
    }
  });

  it('頁數超過時說沒有這一頁，不說公報沒有紀錄', async () => {
    answers = { '/api/negotiations/meeting': { ...transcript(), page: 50, speeches: [] } };
    const { html, text } = await get(`/negotiations/meeting?code=${enc('黨團協商-1')}&page=50`);
    assert.ok(text.includes('沒有這一頁'));
    assert.ok(!text.includes('沒有發言紀錄'));
    assert.match(html, /href="[^"]*page=2"[^>]*>上一頁/);
  });

  it('太長的參數從表情符號中間截斷，也不會壞掉', async () => {
    answers = {};
    const long = `${'a'.repeat(99)}😀b`;
    for (const path of [`/negotiations/law?name=${enc(long)}`, `/negotiations/meeting?code=${enc(long)}`]) {
      assert.equal((await get(path)).status, 404, path);
    }
  });

  it('找不到是 404，形狀不對是錯誤頁', async () => {
    answers = {};
    for (const path of ['/negotiations', '/negotiations/law?name=x', '/negotiations/law', '/negotiations/meeting?code=x', '/negotiations/meeting']) {
      assert.equal((await get(path)).status, 404, path);
    }
    answers = { '/api/negotiations': { laws: 'x' }, '/api/negotiations/law': { events: 1 }, '/api/negotiations/meeting': { count: 'x' } };
    for (const path of ['/negotiations', '/negotiations/law?name=x', '/negotiations/meeting?code=x']) {
      const { status, text } = await get(path);
      assert.equal(status, 503, path);
      assert.ok(!text.includes('NaN') && !text.includes('undefined'), path);
    }
  });

  it('表決關係頁連得到協商時間軸，反過來也連得回去', async () => {
    answers = {
      '/api/negotiations': index(),
      '/api/caucus-votes': { term: 11, session: null, sessions: [], first: null, last: null, votes: 0, skipped: 0, caucuses: [KMT], pairs: [], proposals: [], joint: 0, unattributed: 0 },
    };
    assert.ok((await get('/caucus-votes')).html.includes('href="/negotiations"'));
    assert.ok((await get('/negotiations')).html.includes('href="/caucus-votes"'));
  });
});
