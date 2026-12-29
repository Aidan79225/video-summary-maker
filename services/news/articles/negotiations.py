"""黨團協商時間軸：同一部法的協商、院會處理與記名表決，照日期排在一起。

只列官方紀錄、只計數：不摘要、不挑發言、不判斷誰讓步或有沒有吵架，逐字紀錄整場都看得到。黨團立場與兩兩比較
跟表決關係頁同一套算法（caucuses）。以法律名稱為單位，同一部法的不同次修法會排在同一條時間軸上。
"""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from datetime import date

from django.db.models import Max

from .caucuses import CaucusVote, CaucusVotes
from .chamber import Legislators
from .models import LyMeeting, LyNegotiation, LyNegotiationSpeech, LyPlenaryCase, LyVote
from .negotiation_source import STAGES

PAGE_SIZE = 100
CHAIR = "主席"


def _vote_order(vote: CaucusVote) -> tuple:
    """同一天照公報的順序：表決代碼是「文件_行號」，行號要當數字比。"""
    return vote.date, [int(n) for n in re.findall(r"\d+", vote.code)]


class _Speakers:
    """發言的人那天屬於哪個黨團。"""

    def __init__(self, term: int):
        self._roster = Legislators.load().for_term(str(term))
        self._cache: dict[tuple[str, date | None], str] = {}

    def caucus(self, name: str, day: date | None) -> str:
        key = (name, day)
        if key not in self._cache:
            person = self._roster.person_during(name, () if day is None else (day,))
            self._cache[key] = self._roster.caucus(person, day) if person is not None else ""
        return self._cache[key]

    def caucuses(self, day: date | None) -> list[str]:
        """那天的黨團，人多的在前（同 caucuses.CaucusVotes 的順序）。"""
        sizes = Counter(filter(None, (self._roster.caucus(p, day) for p in self._roster.population(day, day))))
        return sorted(sizes, key=lambda c: (-sizes[c], c))


def _latest_term() -> int | None:
    return LyNegotiation.objects.aggregate(t=Max("term"))["t"]


def index() -> dict | None:
    """最新一屆每一部協商過的法：幾場協商、幾次接得上的記名表決、院會的階段。沒同步過是 None。"""
    term = _latest_term()
    if term is None:
        return None
    rows = list(LyNegotiation.objects.filter(term=term).values_list("laws", "date", "drafts"))
    drafts = _drafts(d for _, _, d in rows)
    days: dict[str, list[date]] = defaultdict(list)
    talks: Counter = Counter()
    for laws, day, _ in rows:
        for law in laws:
            talks[law] += 1
            days[law] += [day] if day else []
    votes: Counter = Counter()
    ballots = LyVote.objects.filter(term=term)
    # 沒有日期或沒有任何記名票的不算，時間軸上也沒有（caucuses.CaucusVotes）
    counted = ballots.filter(date__isnull=False).exclude(law="").exclude(yes=[], no=[], abstain=[])
    for law, day in counted.values_list("law", "date"):
        if law in talks:
            votes[law] += 1
            days[law].append(day)
    stages: dict[str, set[str]] = defaultdict(set)
    for law, dates, labels in LyPlenaryCase.objects.filter(term=term).values_list("law", "dates", "stages"):
        if law in talks:
            stages[law].update(labels)
            days[law] += [date.fromisoformat(d) for d in dates]
    laws = [{"law": law, "drafts": drafts.get(law, []), "negotiations": n, "votes": votes[law],
             "first": min(days[law], default=None), "last": max(days[law], default=None),
             "stages": [s for s in STAGES if s in stages[law]]} for law, n in talks.items()]
    laws.sort(key=lambda x: x["law"])
    laws.sort(key=lambda x: x["last"] or date.min, reverse=True)
    return {"term": term, "negotiations": len(rows), "without_law": sum(not names for names, _, _ in rows),
            "votes": ballots.count(), "votes_linked": ballots.exclude(law="").count(), "laws": laws}


def _drafts(rows: Iterable[dict]) -> dict[str, list[str]]:
    """正式名稱 → 各場協商出現過的其他草案名稱。"""
    found: dict[str, dict[str, None]] = defaultdict(dict)
    for row in rows:
        for law, names in row.items():
            found[law].update(dict.fromkeys(names))
    return {law: list(names) for law, names in found.items()}


def timeline(law: str) -> dict | None:
    """一部法的時間軸，舊的在前。沒有協商過是 None。"""
    term = _latest_term()
    talks = [n for n in LyNegotiation.objects.filter(term=term) if law in n.laws] if term else []
    if not talks:
        return None
    speakers = _Speakers(term)
    data = CaucusVotes(term, law=law)
    events = _negotiation_events(talks, speakers) + _plenary_events(term, law, data)
    events.sort(key=lambda e: (e["first"] or date.min, e["kind"]))
    return {"term": term, "law": law, "drafts": _drafts(n.drafts for n in talks).get(law, []),
            "caucuses": data.caucuses, "votes": len(data.votes),
            "pairs": data.summary()["pairs"], "events": events}


def _negotiation_events(talks: list[LyNegotiation], speakers: _Speakers) -> list[dict]:
    said: dict[int, list[tuple[str, date | None, str]]] = defaultdict(list)
    for pk, *speech in (LyNegotiationSpeech.objects.filter(negotiation__in=talks)
                        .values_list("negotiation_id", "speaker", "date", "role")):
        said[pk].append(tuple(speech))
    return [{"kind": "negotiation", "code": n.code, "first": n.date, "last": n.date, "url": n.url, "unit": n.unit,
             "speakers": _count(said[n.pk], speakers, n.date) if said[n.pk] else None} for n in talks]


def _count(speeches: list[tuple[str, date | None, str]], speakers: _Speakers, day: date | None) -> dict:
    """各黨團的委員發言幾段。主持的人另計：他多半在主持，算進黨團會灌水。"""
    chair = others = 0
    counts: Counter = Counter()
    for name, said_on, role in speeches:
        caucus = speakers.caucus(name, said_on)
        if role == CHAIR:
            chair += 1
        elif caucus:
            counts[caucus] += 1
        else:
            others += 1
    names = list(dict.fromkeys([*speakers.caucuses(day), *counts]))
    return {"caucuses": [{"caucus": c, "count": counts[c]} for c in names], "chair": chair, "others": others}


def _plenary_events(term: int, law: str, data: CaucusVotes) -> list[dict]:
    """一場院會一個事件：處理的日期、階段，與接得上這部法的記名表決。"""
    cases = {c.meeting_code: c for c in LyPlenaryCase.objects.filter(term=term, law=law)}
    votes: dict[str, list[CaucusVote]] = defaultdict(list)
    for vote in sorted(data.votes, key=_vote_order):
        votes[vote.meeting_code].append(vote)
    codes = cases.keys() | votes.keys()
    urls = dict(LyMeeting.objects.filter(code__in=codes).values_list("code", "url"))
    events = []
    for code in codes:
        case = cases.get(code)
        days = [v.date for v in votes[code]] + [date.fromisoformat(d) for d in (case.dates if case else ())]
        events.append({"kind": "plenary", "code": code, "first": min(days, default=None),
                       "last": max(days, default=None), "url": urls.get(code, ""),
                       "stages": case.stages if case else [],
                       "votes": [data.item(v, urls.get(code, "")) for v in votes[code]]})
    return events


def transcript(code: str, caucus: str = "", page: int = 1) -> dict | None:
    """一場協商的逐字紀錄（公報原文），可以只看一個黨團。沒有這場、或那天沒有這個黨團是 None。"""
    negotiation = LyNegotiation.objects.filter(code=code).first()
    if negotiation is None:
        return None
    speakers = _Speakers(negotiation.term)
    caucuses = speakers.caucuses(negotiation.date)
    if caucus and caucus not in caucuses:
        return None
    found = [(s, speakers.caucus(s.speaker, s.date)) for s in negotiation.speeches.all()]
    if caucus:
        found = [x for x in found if x[1] == caucus]
    return {"code": code, "date": negotiation.date, "unit": negotiation.unit, "topic": negotiation.topic,
            "laws": negotiation.laws, "url": negotiation.url, "caucuses": caucuses, "count": len(found),
            "page": page, "pages": max(1, -(-len(found) // PAGE_SIZE)),
            "speeches": [{"order": s.order, "speaker": s.speaker, "role": s.role, "caucus": c, "text": s.text}
                         for s, c in found[(page - 1) * PAGE_SIZE:page * PAGE_SIZE]]}
