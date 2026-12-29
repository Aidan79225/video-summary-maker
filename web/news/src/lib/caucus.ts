/**
 * 黨團表決關係：/caucus-votes 與它的證據清單 /caucus-votes/list 的資料。
 *
 * 數字全部照後端（services/news 的 caucuses.py），網站不重算；這裡只檢查形狀、組連結與文字。
 */
import { getJson, isFixtureMode } from './api';
import { partyShort } from './parties';
import type { Result } from './types';
import fixture from '../fixtures/caucus-votes.json';

export const STANCES = ['yes', 'no', 'abstain', 'absent', 'split'] as const;
export type Stance = (typeof STANCES)[number];
export const STANCE_LABEL: Record<Stance, string> = {
  yes: '贊成', no: '反對', abstain: '棄權', absent: '沒有投票', split: '沒有過半立場',
};
export const RELATIONS = ['both', 'same', 'opposed'] as const;
export type Relation = (typeof RELATIONS)[number];
const RELATION_LABEL: Record<Relation, string> = {
  both: '都有立場的表決', same: '立場相同', opposed: '一方贊成、一方反對',
};

export type CaucusPair = { a: string; b: string; both: number; same: number; opposed: number; percent: number | null };
export type CaucusResponse = { caucus: string } & Record<Stance, number>;
export type CaucusSummary = {
  term: number; session: number | null; sessions: number[]; first: string | null; last: string | null;
  votes: number; skipped: number; caucuses: string[]; pairs: CaucusPair[];
  proposals: { caucus: string; total: number; responses: CaucusResponse[] }[];
  joint: number; unattributed: number;
};
export type CaucusVoteItem = {
  id: string; date: string; title: string; url: string; meeting_code: string;
  stances: Partial<Record<string, Stance>>; tally: { yes: number; no: number; abstain: number } | null;
};
export type CaucusVoteItems = { count: number; page: number; pages: number; caucuses: string[]; items: CaucusVoteItem[] };
export type CaucusFilter = {
  session?: number; a?: string; b?: string; relation?: Relation; proposer?: string; stance?: Stance; page?: number;
};

/* 讀網址 */

export const positive = (v: string | null, digits: number): number | undefined =>
  v && new RegExp(`^\\d{1,${digits}}$`).test(v) && Number(v) > 0 ? Number(v) : undefined;
const oneOf = <T extends string>(all: readonly T[], v: string | null): T | undefined => all.find((x) => x === v);

/** 不認得的值當成沒指定，跟其他頁的篩選一樣，不把後端的 422 傳成整頁錯誤 */
export function filterFrom(q: URLSearchParams): CaucusFilter {
  const name = (key: string) => q.get(key)?.trim().slice(0, 40) || undefined;
  return {
    session: positive(q.get('session'), 2), a: name('a'), b: name('b'),
    relation: oneOf(RELATIONS, q.get('relation')), proposer: name('proposer'),
    stance: oneOf(STANCES, q.get('stance')), page: positive(q.get('page'), 4),
  };
}

function query(f: CaucusFilter): string {
  const q = new URLSearchParams();
  for (const key of ['a', 'proposer', 'b', 'relation', 'stance', 'session'] as const) {
    if (f[key]) q.set(key, String(f[key]));
  }
  if (f.page && f.page > 1) q.set('page', String(f.page));
  const s = q.toString();
  return s ? `?${s}` : '';
}
export const summaryHref = (session?: number | null) => `/caucus-votes${query({ session: session ?? undefined })}`;
export const listHref = (f: CaucusFilter) => `/caucus-votes/list${query(f)}`;

/** 清單的標題：把篩選條件寫成一句話 */
export function filterTitle(f: CaucusFilter): string {
  if (f.proposer) {
    const base = `${partyShort(f.proposer)}單獨提案`;
    return f.b && f.stance ? `${base}，${partyShort(f.b)}${STANCE_LABEL[f.stance]}` : `${base}的表決`;
  }
  if (f.a && f.b && f.relation) return `${partyShort(f.a)}與${partyShort(f.b)}：${RELATION_LABEL[f.relation]}`;
  return '全部記名表決';
}

/* 檢查形狀 */

export type Raw = Record<string, unknown>;
export const obj = (v: unknown): Raw | null => (v && typeof v === 'object' && !Array.isArray(v) ? (v as Raw) : null);
export const arr = (v: unknown): unknown[] => (Array.isArray(v) ? v : []);
export const str = (v: unknown): string => (typeof v === 'string' ? v : '');
export const isNum = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v);
export const nums = (o: Raw, keys: readonly string[]) => keys.every((k) => isNum(o[k]));
export const strings = (v: unknown) => arr(v).filter((x): x is string => typeof x === 'string');

/** 兩兩比較；任何一對的數字不對就是 null */
export function normalizePairs(raw: unknown): CaucusPair[] | null {
  const pairs = arr(raw).map(obj);
  const ok = pairs.every((p) => p && str(p.a) && str(p.b) && nums(p, RELATIONS) && (p.percent === null || isNum(p.percent)));
  return ok ? (pairs as unknown as CaucusPair[]) : null;
}

/** 任何一個數字不對就整份不用：少一格的統計表比沒有更會誤導 */
function normalizeSummary(raw: unknown): CaucusSummary | null {
  const o = obj(raw);
  if (!o || !nums(o, ['term', 'votes', 'skipped', 'joint', 'unattributed'])) return null;
  const pairs = normalizePairs(o.pairs);
  const proposals = arr(o.proposals).map(obj);
  const ok =
    pairs !== null &&
    proposals.every((p) => p && str(p.caucus) && isNum(p.total) &&
      arr(p.responses).map(obj).every((r) => r && str(r.caucus) && nums(r, STANCES)));
  if (!ok || strings(o.caucuses).length === 0) return null;
  return {
    ...(o as unknown as CaucusSummary),
    session: isNum(o.session) ? o.session : null, sessions: arr(o.sessions).filter(isNum),
    first: str(o.first) || null, last: str(o.last) || null, caucuses: strings(o.caucuses),
    proposals: proposals.map((p) => ({ ...p, responses: arr(p?.responses) })) as CaucusSummary['proposals'],
  };
}

export function normalizeItem(raw: unknown): CaucusVoteItem | null {
  const o = obj(raw);
  if (!o || !str(o.id) || !str(o.date)) return null;
  const tally = obj(o.tally);
  const stances: CaucusVoteItem['stances'] = {};
  for (const [name, v] of Object.entries(obj(o.stances) ?? {})) {
    const s = oneOf(STANCES, str(v));
    if (s) stances[name] = s;
  }
  return {
    id: str(o.id), date: str(o.date), title: str(o.title) || '（沒有議題文字）', url: str(o.url),
    meeting_code: str(o.meeting_code), stances,
    tally: tally && nums(tally, ['yes', 'no', 'abstain']) ? (tally as CaucusVoteItem['tally']) : null,
  };
}

const broken = { ok: false, error: { kind: 'parse', message: '黨團表決資料不完整' } } as const;

export async function getCaucusSummary(session?: number): Promise<Result<CaucusSummary>> {
  const res: Result<unknown> = isFixtureMode()
    ? { ok: true, data: { ...fixture.summary, session: session === 5 ? 5 : null } }
    : await getJson<unknown>(`/api/caucus-votes${query({ session })}`);
  if (!res.ok) return res;
  const data = normalizeSummary(res.data);
  return data ? { ok: true, data } : broken;
}

/** 假資料沒有後端，篩選照後端的規則做一份 */
function fixtureItems(f: CaucusFilter): unknown {
  const voted = (s?: string) => s === 'yes' || s === 'no' || s === 'abstain';
  const items = fixture.items.filter((v) => {
    const at = (name?: string) => (name ? (v.stances as Record<string, string>)[name] : undefined);
    const [x, y] = [at(f.a), at(f.b)];
    if (f.a && f.b && f.relation) {
      if (!voted(x) || !voted(y)) return false;
      if (f.relation === 'same' && x !== y) return false;
      if (f.relation === 'opposed' && (x === y || x === 'abstain' || y === 'abstain')) return false;
    }
    if (f.proposer && !(v.proposers.length === 1 && v.proposers[0] === f.proposer)) return false;
    return !(f.stance && f.b) || y === f.stance;
  });
  return { count: items.length, page: 1, pages: 1, caucuses: fixture.summary.caucuses, items };
}

export async function getCaucusItems(f: CaucusFilter): Promise<Result<CaucusVoteItems>> {
  const res: Result<unknown> = isFixtureMode()
    ? { ok: true, data: fixtureItems(f) }
    : await getJson<unknown>(`/api/caucus-votes/items${query(f)}`);
  if (!res.ok) return res;
  const o = obj(res.data);
  if (!o || !nums(o, ['count', 'page', 'pages']) || !Array.isArray(o.items)) return broken;
  return {
    ok: true,
    data: {
      count: o.count as number, page: o.page as number, pages: o.pages as number, caucuses: strings(o.caucuses),
      items: o.items.map(normalizeItem).filter((x): x is CaucusVoteItem => x !== null),
    },
  };
}
