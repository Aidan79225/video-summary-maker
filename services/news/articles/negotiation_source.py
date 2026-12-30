"""黨團協商的同步：協商場次、公報逐字紀錄，與「哪次表決是哪部法」。

資料全部來自 LYAPI，不打模型。協商的法案有官方的法律名稱；難的是表決：LyVote 的議題常常只寫「討論事項
第二案」或「第八條」，要靠院會的段落（/meet_sections，公報切出來的「第一案 揭弊者保護法草案」）接回去。

接錯比接不上糟糕：接錯會說某黨團反對了它沒反對的法。所以由可靠到不可靠只用三條路，其他一律留空
（link_votes）：

1. 議題開頭就是法名：用議題的。
2. 議題寫「討論事項第 N 案」：查同一場會議第 N 案的案由。案由認出兩部法就不接。
3. 議題只寫條次、名稱、全案、附帶決議：用它在公報文件裡的位置（發言編號）找到所在的案。上游偶爾漏掉某一案的
   開頭，後面的表決就會全部落在前一案（2026-12 實測，院會-11-3-11 的紀念日條例落在特別條例、院會-11-4-9
   的發展觀光條例落在環評法）；所以那一案裡只要有一次表決的議題說的是別的法或別的案號，整案都不用這條路。

新法的草案常常各黨團各取一個名字（二十個版本的學校午餐法案），官方對每個併案只給一個法律名稱：草案名稱一律換成
官方名稱（draft_names），否則同一件事會拆成好幾條時間軸。

三讀看兩個來源的聯集：段落標記會漏（2024 年的立法院職權行使法），院會的「三讀法案」第 4 會期幾乎是空的
（2026-12 實測）。

復議案不走第 3 條：復議的是先前的程序決定，不是法案內容。

場次、段落與表決的連結全部抓完才寫，在同一個 transaction 裡（同 ly_records）。逐字紀錄一場一個請求，只抓
新的或筆數變了的，存好一場算一場：第一次要兩百多個請求，中途斷線不必從頭來。
"""
from __future__ import annotations

import logging
import re
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from types import MappingProxyType

from django.db import transaction
from django.utils import timezone

from .ly_records import (_BATCH, _PPG_MEETING_RE, LyRecordsSource, RecordsUnavailable, _int, _iso_date, _list,
                         _official_url)
from .models import LyNegotiation, LyNegotiationSpeech, LyPlenaryCase, LyVote

logger = logging.getLogger(__name__)

_THIRD_READING_FIELDS = ("會議代碼", "屆", "日期", "三讀法案")
_MEET_FIELDS = ("會議代碼", "屆", "會期", "日期", "會議資料", "議事網資料", "資料狀態")
_SECTION_FIELDS = ("段落編號", "會議代碼", "日期", "單元種類", "段名", "標籤", "文件編號", "發言起", "發言迄")
_VOTE_FIELDS = ("表決代碼", "屆", "會議代碼", "表決議題", "發言編號")
_SPEECH_FIELDS = ("發言編號", "日期", "順序", "區塊種類", "發言者", "發言者身分", "內文")

_AGENDA = "討論事項"

# --- 法名 ---

_NUMBER = "一二三四五六七八九十百千零○"
_ARTICLE = rf"第[{_NUMBER}\d]+(?:條|章)"
# 民法是唯一一個字接「法」的，單獨列：放寬成一個字會把「本法」「該法」也當成法名
_LAW = r"(民法|[\u4e00-\u9fff]{2,60}?(?:法|條例|通則))"
_CHANGE = rf"(?:不予增訂|增訂|刪除|部分條文|{_ARTICLE}|條文|修正|名稱|草案)"
_LAW_RE = re.compile(rf"{_LAW}(?={_CHANGE})")
# 議題的法名後面也可能直接接提案的黨團或附帶決議
_TOPIC_LAW_RE = re.compile(rf"{_LAW}(?={_CHANGE}|審查會|附帶決議|[台臺]灣民眾黨|國民黨|民進黨)")
_QUOTED_RE = re.compile(r"「([^「」]{2,200})")
_SPACE_RE = re.compile(r"\s+")
_AGENDA_CASE_RE = re.compile(rf"{_AGENDA}第([{_NUMBER}]+|\d+)案")
_TOPIC_PREFIX_RE = re.compile(rf"^(?:重付表決|重行表決|{_AGENDA_CASE_RE.pattern})+")
_CASE_RE = re.compile(rf"^第([{_NUMBER}]+)案\s*(.*)", re.S)
_CLAUSE_RE = re.compile(rf"{_ARTICLE}|名稱|全案|附帶決議")


def _compact(text: object) -> str:
    return _SPACE_RE.sub("", text) if isinstance(text, str) else ""


def laws_in(text: str) -> tuple[str, ...]:
    """會議事由或案由裡的法名。事由的法案都在引號裡；沒有引號（段名）就看開頭。"""
    quoted = _QUOTED_RE.findall(text or "") or [text or ""]
    found = (_LAW_RE.match(_compact(q)) for q in quoted)
    # 「依憲法增修條文第四條…」是決議文引用的，不是在審的法案
    return tuple(dict.fromkeys(m.group(1) for m in found if m and not m.group(1).startswith("依")))


_NEW_LAW_RE = re.compile(rf"{_LAW}草案")


def _bills(row: dict) -> Iterable[tuple[str, list[str]]]:
    """一場協商的每一件議案：（標題, 官方法律名稱）。"""
    for page in _list(row.get("議事網資料")):
        papers = page.get("關係文書") if isinstance(page, dict) else None
        for bill in _list(papers.get("議案")) if isinstance(papers, dict) else ():
            if isinstance(bill, dict):
                names = (_compact(n) for n in _list(bill.get("法律編號:str")))
                yield str(bill.get("標題") or ""), [n for n in names if n]


def draft_names(meetings: Iterable[dict]) -> dict[str, str]:
    """新法草案的名稱 → 官方名稱。

    只認「一件議案、一個官方名稱、標題裡全部是新法草案」的：標題裡有現行法的修正案時，那個新法草案是另一部法，
    不是同一部的別名。對到兩個官方名稱的草案不換。
    """
    found: dict[str, set[str]] = defaultdict(set)
    for row in meetings:
        for title, official in _bills(row):
            drafts = [_NEW_LAW_RE.fullmatch(_compact(q)) for q in _QUOTED_RE.findall(title)]
            if len(official) == 1 and all(drafts):
                for match in drafts:
                    found[match.group(1)].add(official[0])
    return {name: next(iter(names)) for name, names in found.items() if len(names) == 1 and name not in names}


def topic_law(topic: str) -> str:
    """表決議題開頭寫的法名；不是以法名開頭的是空字串（後面才提到的法不是這次表決的對象）。"""
    match = _TOPIC_LAW_RE.match(_TOPIC_PREFIX_RE.sub("", _compact(topic)))
    return match.group(1) if match else ""


def _chinese(number: str) -> str:
    """「30」→「三十」：議題兩種寫法都有，段名一律是國字。兩位數以內，三位數的案號沒出現過。"""
    if not number.isdigit():
        return number
    tens, ones = divmod(int(number), 10)
    digits = _NUMBER[:9]
    if not 0 < int(number) < 100:
        return number
    return (("" if tens < 2 else digits[tens - 1]) + "十" if tens else "") + (digits[ones - 1] if ones else "")


# --- 接回法案 ---


@dataclass(frozen=True)
class _Section:
    meeting: str
    unit: str
    # 「一」「三十」；沒有案號是空字串
    case: str
    # 案由；分條的表決段（「第一案 第八條 表決：…」）沒有案由，是空的
    law: str
    doc: str
    start: int
    end: int
    day: date | None
    labels: tuple[str, ...]

    @property
    def key(self) -> tuple[str, str, str]:
        return self.meeting, self.unit, self.case


def _section(row: object) -> _Section | None:
    if not isinstance(row, dict):
        return None
    match = _CASE_RE.match(str(row.get("段名") or ""))
    start, end = _int(row.get("發言起")), _int(row.get("發言迄"))
    if match is None or start is None or end is None:
        return None
    laws = () if "表決：" in match.group(2) else laws_in(match.group(2).split("〔")[0])
    return _Section(meeting=str(row.get("會議代碼") or ""), unit=str(row.get("單元種類") or ""),
                    case=match.group(1), law=laws[0] if len(laws) == 1 else "", doc=str(row.get("文件編號") or ""),
                    start=start, end=end, day=_iso_date(row.get("日期")),
                    labels=tuple(x for x in _list(row.get("標籤")) if isinstance(x, str)))


def _case_laws(sections: Iterable[_Section]) -> dict[tuple[str, str, str], str]:
    """（會議、單元、案號）→ 法名。同一個案號認出兩部法的不收。"""
    found: dict[tuple[str, str, str], set[str]] = defaultdict(set)
    for s in sections:
        if s.law:
            found[s.key].add(s.law)
    return {key: next(iter(laws)) for key, laws in found.items() if len(laws) == 1}


def link_votes(rows: Iterable[dict], section_rows: Iterable[dict],
               aliases: Mapping[str, str] = MappingProxyType({})) -> dict[str, str]:
    """表決代碼 → 法名；接不上的不在裡面。三條路見模組說明；aliases 是草案名稱 → 官方名稱。"""
    sections = [s for s in map(_section, section_rows) if s]
    cases = {key: aliases.get(law, law) for key, law in _case_laws(sections).items()}
    by_doc: dict[str, list[_Section]] = defaultdict(list)
    for s in sections:
        by_doc[s.doc].append(s)

    linked: dict[str, str] = {}
    waiting: list[tuple[str, tuple[str, str, str]]] = []
    contradicted: set[tuple[str, str, str]] = set()
    for row in rows:
        code, topic = str(row.get("表決代碼") or ""), _compact(row.get("表決議題"))
        named, numbered = topic_law(topic), _AGENDA_CASE_RE.search(topic)
        named = aliases.get(named, named)
        number = _chinese(numbered.group(1)) if numbered else ""
        law = named or (cases.get((str(row.get("會議代碼") or ""), _AGENDA, number), "") if number else "")
        if law:
            linked[code] = law
        doc, _, order = str(row.get("發言編號") or "").rpartition("-")
        at = _int(order)
        covering = {s.key for s in by_doc.get(doc, ()) if at is not None and s.start <= at <= s.end}
        for key in covering:
            if (named and named != cases.get(key)) or (number and number != key[2]):
                contradicted.add(key)
        if not law and len(covering) == 1 and "復議" not in topic and _CLAUSE_RE.search(topic):
            waiting.append((code, next(iter(covering))))
    for code, key in waiting:
        if key in cases and key not in contradicted:
            linked[code] = cases[key]
    return linked


def plenary_cases(section_rows: Iterable[dict], third_readings: Iterable[dict] = (),
                  aliases: Mapping[str, str] = MappingProxyType({})) -> dict[tuple[str, str], dict]:
    """（會議、法名）→ 院會處理的日期與階段。只看討論事項；階段的標籤是整案的，不知道是其中哪一天。
    third_readings 是院會的「三讀法案」清單，補段落標記漏掉的三讀。"""
    sections = [s for s in map(_section, section_rows) if s and s.unit == _AGENDA]
    cases = _case_laws(sections)
    found: dict[tuple[str, str], tuple[set[date], set[str]]] = defaultdict(lambda: (set(), set()))
    for s in sections:
        if s.law and s.key in cases:
            days, stages = found[s.meeting, aliases.get(s.law, s.law)]
            days.update([s.day] if s.day else [])
            stages.update(s.labels)
    for row in third_readings:
        meeting = str(row.get("會議代碼") or "")
        for bill in _list(row.get("三讀法案")):
            for law in _list(bill.get("法律編號:str")) if isinstance(bill, dict) else ():
                law = _compact(law)
                if meeting and law:
                    days, stages = found[meeting, aliases.get(law, law)]
                    stages.add("三讀")
                    if not days:
                        days.update(d for d in map(_iso_date, _list(row.get("日期"))) if d)
    return {key: {"dates": sorted(days), "stages": [x for x in LyPlenaryCase.STAGES if x in stages]}
            for key, (days, stages) in found.items()}


# --- 抓取 ---


class NegotiationSource(LyRecordsSource):
    """LYAPI 的協商場次、院會段落、表決在公報的位置，與一場協商的逐字紀錄。"""

    def meetings(self) -> list[dict]:
        return self._rows("meets", "會議代碼", {"會議種類": "黨團協商"}, _MEET_FIELDS)

    def third_readings(self) -> list[dict]:
        return self._rows("meets", "會議代碼", {"會議種類": "院會"}, _THIRD_READING_FIELDS)

    def sections(self) -> list[dict]:
        return self._rows("meet_sections", "段落編號", {"會議種類": "院會", "段種類": "case"}, _SECTION_FIELDS)

    def votes(self) -> list[dict]:
        return self._rows("votes", "表決代碼", {}, _VOTE_FIELDS)

    def speeches(self, code: str) -> list[dict]:
        return self._rows("speeches", "發言編號", {"會議種類": "黨團協商", "會議代碼": code}, _SPEECH_FIELDS)


# --- 寫入 ---


@dataclass
class NegotiationReport:
    term: int
    negotiations: int = 0
    votes: int = 0
    linked: int = 0
    fetched: int = 0
    # 還沒有公報逐字紀錄的場次
    pending: int = 0
    removed: int = 0
    # 逐字紀錄這次沒抓到的場次；下次同步會再抓
    failed: list[str] = field(default_factory=list)

    def __str__(self) -> str:
        lines = [f"第{self.term}屆黨團協商 {self.negotiations} 場；新抓逐字紀錄 {self.fetched} 場、"
                 f"{self.pending} 場還沒有公報逐字紀錄；{self.votes} 次記名表決裡有 {self.linked} 次接得上法案"]
        if self.removed:
            lines.append(f"LYAPI 已經沒有、這次刪掉的協商 {self.removed} 場")
        if self.failed:
            lines.append(f"逐字紀錄沒抓到 {len(self.failed)} 場，下次同步再抓，例如：{'、'.join(self.failed[:5])}")
        return "\n".join(lines)


_UNIT_RE = re.compile(r"[（(](.+)[）)]\s*$")


def _negotiation(row: dict, aliases: Mapping[str, str], now: datetime) -> tuple[LyNegotiation, int] | None:
    """（一場協商, LYAPI 說的公報發言數）。代碼、屆、會期缺一個就不收。"""
    code = str(row.get("會議代碼") or "").strip()
    term, session = _int(row.get("屆")), _int(row.get("會期"))
    if not code or term is None or session is None:
        return None
    data = [x for x in _list(row.get("會議資料")) if isinstance(x, dict)]
    topic = "\n".join(dict.fromkeys(
        str(x.get("會議事由") or "").replace("\r\n", "\n").strip() for x in data)).strip()
    names = dict.fromkeys([*(law for _, official in _bills(row) for law in official), *laws_in(topic)])
    drafts: dict[str, list[str]] = {}
    for name in names:
        if name in aliases:
            drafts.setdefault(aliases[name], []).append(name)
    unit = next((m.group(1) for m in (_UNIT_RE.search(str(x.get("會議單位") or "")) for x in data) if m), "")
    days = sorted(d for d in map(_iso_date, _list(row.get("日期"))) if d)
    url = next((u for u in (_official_url(x.get("ppg_url"), _PPG_MEETING_RE) for x in data) if u), "")
    status = row.get("資料狀態")
    count = _int(status.get("公報發言數")) if isinstance(status, dict) else None
    return (LyNegotiation(code=code, term=term, session_number=session, date=days[0] if days else None,
                          unit=unit[:200], topic=topic, url=url, synced_at=now,
                          laws=list(dict.fromkeys(aliases.get(n, n) for n in names)), drafts=drafts), count or 0)


def _save_links(term: int, votes: Sequence[dict], sections: Sequence[dict], third_readings: Sequence[dict],
                aliases: Mapping[str, str]) -> int:
    linked = link_votes(votes, sections, aliases)
    changed = []
    for vote in LyVote.objects.filter(term=term).only("id", "code", "law"):
        law = linked.get(vote.code, "")
        if vote.law != law:
            vote.law = law
            changed.append(vote)
    LyVote.objects.bulk_update(changed, ["law"], batch_size=_BATCH)
    LyPlenaryCase.objects.filter(term=term).delete()
    LyPlenaryCase.objects.bulk_create(
        LyPlenaryCase(term=term, meeting_code=meeting, law=law, stages=case["stages"],
                      dates=[d.isoformat() for d in case["dates"]])
        for (meeting, law), case in plenary_cases(sections, third_readings, aliases).items())
    return len(linked)


def _save_speeches(negotiation: LyNegotiation, rows: Sequence[dict], count: int) -> None:
    """換掉整場的逐字紀錄。speech_count 一起寫：下次才知道這場不用再抓。"""
    spoken = {}
    for row in rows:
        order, text = _int(row.get("順序")), str(row.get("內文") or "").strip()
        if row.get("區塊種類") == "發言" and order is not None and text:
            spoken[order] = LyNegotiationSpeech(
                negotiation=negotiation, order=order, date=_iso_date(row.get("日期")) or negotiation.date,
                speaker=str(row.get("發言者") or "").strip()[:100],
                role=str(row.get("發言者身分") or "").strip()[:32], text=text)
    if len(rows) < count:  # 存了就會當成抓完、不再抓；空的還會把已經有的蓋掉
        raise RecordsUnavailable(f"公報應該有 {count} 段，只拿到 {len(rows)} 段")
    with transaction.atomic():
        negotiation.speeches.all().delete()
        LyNegotiationSpeech.objects.bulk_create(spoken.values(), batch_size=_BATCH)
        LyNegotiation.objects.filter(pk=negotiation.pk).update(speech_count=count)


def sync_negotiations(term: int | None = None, source: NegotiationSource | None = None) -> NegotiationReport:
    """場次、段落或表決抓不到就丟 RecordsUnavailable、什麼都沒寫；個別場次的逐字紀錄抓不到只記在報告裡。"""
    source = source or NegotiationSource(term=term)
    meetings, third_readings = source.meetings(), source.third_readings()
    sections, votes = source.sections(), source.votes()
    aliases = draft_names(meetings)
    now = timezone.now()
    parsed = [x for x in (_negotiation(row, aliases, now) for row in meetings) if x and x[0].term == source.term]
    report = NegotiationReport(term=source.term, negotiations=len(parsed), votes=len(votes))
    if parsed:  # 一場都沒抓到多半是 LYAPI 出了狀況，不是真的沒有（同 ly_records）
        with transaction.atomic():
            report.removed = _save_negotiations(source.term, [n for n, _ in parsed])
            if sections and votes:
                report.linked = _save_links(source.term, votes, sections, third_readings, aliases)
    _sync_transcripts(source, {n.code: count for n, count in parsed}, report)
    return report


def _save_negotiations(term: int, negotiations: Sequence[LyNegotiation]) -> int:
    """寫入這一屆的場次，刪掉 LYAPI 已經沒有的；回傳刪了幾場。"""
    LyNegotiation.objects.bulk_create(
        negotiations, update_conflicts=True, unique_fields=["code"], batch_size=_BATCH,
        update_fields=["term", "session_number", "date", "unit", "topic", "laws", "drafts", "url", "synced_at"])
    stale = LyNegotiation.objects.filter(term=term).exclude(code__in=[n.code for n in negotiations])
    removed = stale.count()
    stale.delete()
    return removed


def _sync_transcripts(source: NegotiationSource, counts: Mapping[str, int], report: NegotiationReport) -> None:
    """逐字紀錄一場一個請求，只抓新的或筆數變了的。counts：會議代碼 → LYAPI 說的公報發言數。"""
    stored = {n.code: n for n in LyNegotiation.objects.filter(term=source.term)}
    for code, count in counts.items():
        if not count:
            report.pending += 1
        elif stored[code].speech_count != count:
            try:
                _save_speeches(stored[code], source.speeches(code), count)
                report.fetched += 1
            except RecordsUnavailable as e:
                logger.warning("%s 的逐字紀錄沒抓到：%s", code, e)
                report.failed.append(code)
