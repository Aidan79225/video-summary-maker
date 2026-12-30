/**
 * 黨團協商時間軸：/negotiations、/negotiations/law、/negotiations/meeting 的資料。
 *
 * 內容與次數全部照後端（services/news 的 negotiations.py），網站不摘要、不重算；這裡只檢查形狀、組連結。
 */
import { getJson, isFixtureMode } from './api';
import { normalizeItem, normalizePairs, type CaucusPair, type CaucusVoteItem } from './caucus';
import { arr, isNum, nums, obj, positive, str, strings, type Raw } from './shape';
import type { Result } from './types';
import fixture from '../fixtures/negotiations.json';

export type NegotiatedLaw = { law: string; drafts: string[]; negotiations: number; votes: number; first: string | null; last: string | null; stages: string[] };
export type NegotiationIndex = {
  term: number; negotiations: number; without_law: number; votes: number; votes_linked: number; laws: NegotiatedLaw[];
};
export type Speakers = { caucuses: { caucus: string; count: number }[]; chair: number; others: number };
export type TimelineEvent = {
  kind: 'negotiation' | 'plenary'; code: string; first: string | null; last: string | null; url: string;
  unit: string; speakers: Speakers | null; stages: string[]; votes: CaucusVoteItem[];
};
export type LawTimeline = {
  term: number; law: string; drafts: string[]; caucuses: string[]; votes: number; pairs: CaucusPair[]; events: TimelineEvent[];
};
export type Speech = { order: number; speaker: string; role: string; caucus: string; text: string };
export type Transcript = {
  code: string; date: string | null; unit: string; topic: string; laws: string[]; url: string; caucuses: string[];
  count: number; page: number; pages: number; speeches: Speech[];
};
export type TranscriptQuery = { code: string; caucus?: string; page?: number };

/* 網址 */

// 照字元截斷：slice 會把表情符號切成一半，encodeURIComponent 遇到就丟例外
const param = (q: URLSearchParams, key: string) => [...(q.get(key)?.trim() ?? '')].slice(0, 100).join('');
export const lawFrom = (q: URLSearchParams) => param(q, 'name');
export const searchFrom = (q: URLSearchParams) => param(q, 'q');
export const transcriptFrom = (q: URLSearchParams): TranscriptQuery => ({
  code: param(q, 'code'), caucus: param(q, 'caucus') || undefined, page: positive(q.get('page'), 4),
});

/** 法案名稱（含併案的草案名稱）有沒有這幾個字；台與臺當成同一個字 */
export function lawMatches(law: NegotiatedLaw, search: string): boolean {
  return [law.law, ...law.drafts].some((name) => nameIncludes(name, search));
}
const plainTai = (s: string) => s.replace(/台/g, '臺');
export const nameIncludes = (name: string, search: string) => plainTai(name).includes(plainTai(search));

export const lawHref = (law: string) => `/negotiations/law?name=${encodeURIComponent(law)}`;
const transcriptQuery = ({ code, caucus, page }: TranscriptQuery) =>
  `?code=${encodeURIComponent(code)}${caucus ? `&caucus=${encodeURIComponent(caucus)}` : ''}${page && page > 1 ? `&page=${page}` : ''}`;
export const transcriptHref = (f: TranscriptQuery) => `/negotiations/meeting${transcriptQuery(f)}`;

/* 檢查形狀 */

const broken = { ok: false, error: { kind: 'parse', message: '黨團協商資料不完整' } } as const;
const missing = { ok: false, error: { kind: 'notfound', message: '沒有指定要看哪一筆' } } as const;

function normalizeIndex(raw: unknown): NegotiationIndex | null {
  const o = obj(raw);
  if (!o || !nums(o, ['term', 'negotiations', 'without_law', 'votes', 'votes_linked']) || !Array.isArray(o.laws)) return null;
  const laws = o.laws.map(obj).filter((x): x is Raw => x !== null && str(x.law) !== '' && nums(x, ['negotiations', 'votes']));
  return {
    ...(o as unknown as NegotiationIndex),
    laws: laws.map((x) => ({
      law: str(x.law), drafts: strings(x.drafts), negotiations: x.negotiations as number, votes: x.votes as number,
      first: str(x.first) || null, last: str(x.last) || null, stages: strings(x.stages),
    })),
  };
}

function normalizeSpeakers(raw: unknown): Speakers | null {
  const o = obj(raw);
  if (!o || !nums(o, ['chair', 'others'])) return null;
  return {
    chair: o.chair as number, others: o.others as number,
    caucuses: arr(o.caucuses).map(obj).flatMap((c) => (c && str(c.caucus) && isNum(c.count) ? [{ caucus: str(c.caucus), count: c.count }] : [])),
  };
}

function normalizeEvent(raw: unknown): TimelineEvent | null {
  const o = obj(raw);
  if (!o || (o.kind !== 'negotiation' && o.kind !== 'plenary') || !str(o.code)) return null;
  return {
    kind: o.kind, code: str(o.code), first: str(o.first) || null, last: str(o.last) || null, url: str(o.url),
    unit: str(o.unit), speakers: normalizeSpeakers(o.speakers), stages: strings(o.stages),
    votes: arr(o.votes).map(normalizeItem).filter((v): v is CaucusVoteItem => v !== null),
  };
}

function normalizeTimeline(raw: unknown): LawTimeline | null {
  const o = obj(raw);
  const pairs = normalizePairs(o?.pairs);
  if (!o || !nums(o, ['term', 'votes']) || !str(o.law) || !Array.isArray(o.events) || !pairs) return null;
  return {
    term: o.term as number, votes: o.votes as number, law: str(o.law), drafts: strings(o.drafts),
    caucuses: strings(o.caucuses), pairs,
    events: o.events.map(normalizeEvent).filter((e): e is TimelineEvent => e !== null),
  };
}

function normalizeTranscript(raw: unknown): Transcript | null {
  const o = obj(raw);
  if (!o || !nums(o, ['count', 'page', 'pages']) || !str(o.code) || !Array.isArray(o.speeches)) return null;
  return {
    code: str(o.code), date: str(o.date) || null, unit: str(o.unit), topic: str(o.topic), laws: strings(o.laws), url: str(o.url),
    caucuses: strings(o.caucuses), count: o.count as number, page: o.page as number, pages: o.pages as number,
    speeches: o.speeches.map(obj).flatMap((s) => (s && isNum(s.order) && str(s.text)
      ? [{ order: s.order, speaker: str(s.speaker) || '（沒有姓名）', role: str(s.role), caucus: str(s.caucus), text: str(s.text) }]
      : [])),
  };
}

/* 抓資料 */

async function load<T>(path: string, fake: unknown, normalize: (raw: unknown) => T | null): Promise<Result<T>> {
  if (isFixtureMode() && !fake) return missing;
  const res: Result<unknown> = isFixtureMode() ? { ok: true, data: fake } : await getJson<unknown>(path);
  if (!res.ok) return res;
  const data = normalize(res.data);
  return data ? { ok: true, data } : broken;
}

export const getNegotiations = () => load('/api/negotiations', fixture.index, normalizeIndex);

export async function getLawTimeline(law: string): Promise<Result<LawTimeline>> {
  if (!law) return missing;
  return load(`/api/negotiations/law?name=${encodeURIComponent(law)}`, law === fixture.timeline.law && fixture.timeline, normalizeTimeline);
}

export async function getTranscript(f: TranscriptQuery): Promise<Result<Transcript>> {
  if (!f.code) return missing;
  const t = fixture.transcript;
  const speeches = t.speeches.filter((s) => !f.caucus || s.caucus === f.caucus);
  return load(`/api/negotiations/meeting${transcriptQuery(f)}`, f.code === t.code && { ...t, count: speeches.length, speeches }, normalizeTranscript);
}
