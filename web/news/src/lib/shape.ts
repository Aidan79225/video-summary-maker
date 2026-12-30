/** 檢查外來資料的形狀：後端回應與網址參數都當成 unknown，確認過才用。 */
export type Raw = Record<string, unknown>;
export const obj = (v: unknown): Raw | null => (v && typeof v === 'object' && !Array.isArray(v) ? (v as Raw) : null);
export const arr = (v: unknown): unknown[] => (Array.isArray(v) ? v : []);
export const str = (v: unknown): string => (typeof v === 'string' ? v : '');
export const isNum = (v: unknown): v is number => typeof v === 'number' && Number.isFinite(v);
export const nums = (o: Raw, keys: readonly string[]) => keys.every((k) => isNum(o[k]));
export const strings = (v: unknown) => arr(v).filter((x): x is string => typeof x === 'string');

/** 網址裡的正整數，最多 digits 位；不是的當成沒指定 */
export const positive = (v: string | null, digits: number): number | undefined =>
  v && new RegExp(`^\\d{1,${digits}}$`).test(v) && Number(v) > 0 ? Number(v) : undefined;
