"""黨團表決關係：同一次記名表決，各黨團站在哪一邊。

資料是 ly_records 每週同步的記名表決（LyVote），只用程式計數、不打模型；每個黨團用同一套算法，
只描述、不評價。每個數字都點得回清單（items 跟 summary 從同一份 CaucusVotes 算）。

- **黨團立場**：那天在任的黨團成員裡，過半數的投法（贊成、反對、棄權，或沒有投票）；沒有任何一種過半
  是「分散」。這跟人物側寫的「黨團多數」（chamber，只看有投票的人）不同：那邊問「他跟投票的同黨是不是
  一致」，這邊問「這個黨團有沒有表態」——五十人只有三人投贊成，不能說黨團贊成。
- **兩兩比較**只算兩邊都有立場（贊成、反對、棄權）的表決。
- **提案黨團**從表決議題的文字認（proposers_of），認不出來就是認不出來，不猜。
"""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from itertools import combinations

from django.db.models import Max

from .chamber import Legislators, has_ballots
from .ly_records import name_key
from .models import LyMeeting, LyVote

YES, NO, ABSTAIN, ABSENT, SPLIT = "yes", "no", "abstain", "absent", "split"
STANCES = (YES, NO, ABSTAIN, ABSENT, SPLIT)
VOTED = frozenset((YES, NO, ABSTAIN))
RELATIONS = ("both", "same", "opposed")
PAGE_SIZE = 50

# 表決議題裡的簡稱 → 名冊上的黨團名稱
_NAMES = {"台灣民眾黨": "台灣民眾黨", "臺灣民眾黨": "台灣民眾黨", "民眾黨": "台灣民眾黨",
          "中國國民黨": "中國國民黨", "國民黨": "中國國民黨",
          "民主進步黨": "民主進步黨", "民進黨": "民主進步黨"}
_NAME = "|".join(sorted(_NAMES, key=len, reverse=True))
# 一組黨名（聯合提案會連寫：「國民黨台灣民眾黨黨團」「台灣民眾黨黨團、國民黨黨團」），後面接著提案的動詞
_GROUP = rf"((?:(?:{_NAME})(?:立法院)?(?:黨團)?[\s、及與和]*)+)"
_PROPOSAL_RE = re.compile(
    rf"{_GROUP}(?:所提|提案|提議|針對|再?修正動議|版本|附帶決議|等)")
_MEMBER_RE = re.compile(r"委員(?!會)[^，。]+?等")
# 復議案的動議人是最前面那一組；「甲黨對乙黨…之決定所提復議案」裡，「對」後面的人不是動議人
_MOVER_RE = re.compile(rf"{_GROUP}(?:黨?團)?\s*(針?對)?")
# 「民進黨黨團提議全案表決」是要求記名，表決的是整部法案，不是那個黨團的提案
_WHOLE_BILL_RE = re.compile(r"全案(?:付)?表決")


def proposers_of(topic: str) -> tuple[str, ...]:
    """這次表決的是哪個黨團提的；聯合提案有好幾個，認不出來是空的。

    議題常先寫原案、再寫這次表決的修正動議（「台灣民眾黨黨團提案第十二條 民進黨黨團再修正動議」），
    所以看最後一組。最後一組後面又出現「委員某某等」的，是委員個人的提案，不算給黨團。
    復議案反過來，看最前面那一組。要求全案表決不算提案。
    """
    if _WHOLE_BILL_RE.search(topic):
        return ()
    if "復議" in topic:
        mover = _MOVER_RE.search(topic)
        if not mover or (not mover.group(2) and _MEMBER_RE.search(topic, mover.end())):
            return ()
        return _caucuses_in(mover.group(1))
    found = list(_PROPOSAL_RE.finditer(topic))
    if not found or _MEMBER_RE.search(topic, found[-1].end()):
        return ()
    return _caucuses_in(found[-1].group(1))


def _caucuses_in(group: str) -> tuple[str, ...]:
    return tuple(dict.fromkeys(_NAMES[n] for n in re.findall(_NAME, group)))


@dataclass(frozen=True)
class CaucusVote:
    """一次記名表決，與每個黨團的立場。"""
    code: str
    session: int
    date: date
    topic: str
    meeting_code: str
    tally: tuple[int, int, int]
    stances: dict[str, str]
    proposers: tuple[str, ...]

    @property
    def order(self) -> tuple[date, list[int]]:
        """同一天照公報的順序：表決代碼是「文件_行號」，行號沒有補零，要當數字比。"""
        return self.date, [int(n) for n in re.findall(r"\d+", self.code)]

    def relates(self, a: str, b: str, relation: str) -> bool:
        x, y = self.stances[a], self.stances[b]
        if x not in VOTED or y not in VOTED:
            return False
        return relation == "both" or (x == y if relation == "same" else {x, y} == {YES, NO})


def _stance(counts: Counter, members: int) -> str:
    counts = Counter(counts)
    counts[ABSENT] = members - counts.total()
    option, n = counts.most_common(1)[0]
    return option if n * 2 > members else SPLIT


class _DailyStances:
    """逐人的票 → 每個黨團那天的立場。同一天的表決很多，名冊一天只查一次。"""

    def __init__(self, roster):
        self._roster = roster
        # 那天在任的人 → 黨團（空字串是沒有黨團）
        self._caucus_of: dict[date, dict[int, str]] = {}
        self._people: dict[tuple[str, date], int | None] = {}

    def of(self, vote: LyVote) -> dict[str, str]:
        caucus_of = self._serving(vote.date)
        counts: dict[str, Counter] = {c: Counter() for c in caucus_of.values() if c}
        for pid, option in self._choices(vote).items():
            if caucus := caucus_of.get(pid):
                counts[caucus][option] += 1
        members = Counter(caucus_of.values())
        return {c: _stance(n, members[c]) for c, n in counts.items()}

    def caucuses(self) -> list[str]:
        """看過的每一天裡出現過的黨團：人數多的在前；人數一樣照名稱，順序才固定。"""
        largest: Counter = Counter()
        for caucus_of in self._caucus_of.values():
            largest |= Counter(filter(None, caucus_of.values()))
        return sorted(largest, key=lambda c: (-largest[c], c))

    def _serving(self, day: date) -> dict[int, str]:
        if day not in self._caucus_of:
            self._caucus_of[day] = {p: self._roster.caucus(p, day) for p in self._roster.population(day, day)}
        return self._caucus_of[day]

    def _choices(self, vote: LyVote) -> dict[int, str]:
        choices: dict[int, str] = {}
        for option, names in ((YES, vote.yes), (NO, vote.no), (ABSTAIN, vote.abstain)):
            for name in names if isinstance(names, list) else ():
                if isinstance(name, str) and (pid := self._person(name, vote.date)) is not None:
                    choices.setdefault(pid, option)
        return choices

    def _person(self, name: str, day: date) -> int | None:
        if (name, day) not in self._people:
            self._people[name, day] = self._roster.person_during(name_key(name), (day,))
        return self._people[name, day]


class CaucusVotes:
    """一屆的全部記名表決。"""

    def __init__(self, term: int, law: str = ""):
        """law：只看接得上這部法的表決（negotiations 用）。"""
        self.term = term
        self._skipped: Counter = Counter()
        daily = _DailyStances(Legislators.load().for_term(str(term)))
        rows = []
        for vote in LyVote.objects.filter(term=term, **({"law": law} if law else {})):
            if vote.date is None or not has_ballots(vote):
                self._skipped[vote.session_number] += 1
            else:
                rows.append((vote, daily.of(vote)))
        # 只列算得出東西的會期：全部略過的會期點進去是空的
        self.sessions = sorted({v.session_number for v, _ in rows}, reverse=True)
        self.caucuses = daily.caucuses()
        self.votes = sorted((self._vote(v, stances) for v, stances in rows),
                            key=lambda v: v.order, reverse=True)

    def _vote(self, vote: LyVote, stances: dict[str, str]) -> CaucusVote:
        return CaucusVote(
            code=vote.code, session=vote.session_number, date=vote.date, topic=vote.topic,
            meeting_code=vote.meeting_code,
            tally=tuple(len(n) if isinstance(n, list) else 0 for n in (vote.yes, vote.no, vote.abstain)),
            # 那天還沒有（或已經沒有）這個黨團：當成沒有投票
            stances={c: stances.get(c, ABSENT) for c in self.caucuses},
            proposers=proposers_of(vote.topic))

    def _in(self, session: int | None) -> list[CaucusVote]:
        return [v for v in self.votes if session is None or v.session == session]

    def summary(self, session: int | None = None) -> dict:
        votes = self._in(session)
        return {
            "term": self.term, "session": session, "sessions": self.sessions,
            "first": votes[-1].date if votes else None, "last": votes[0].date if votes else None,
            "votes": len(votes),
            "skipped": sum(n for s, n in self._skipped.items() if session is None or s == session),
            "caucuses": self.caucuses,
            "pairs": [self._pair(votes, a, b) for a, b in combinations(self.caucuses, 2)],
            "proposals": [self._proposals(votes, c) for c in self.caucuses],
            "joint": sum(len(v.proposers) > 1 for v in votes),
            "unattributed": sum(not v.proposers for v in votes),
        }

    @staticmethod
    def _pair(votes: Sequence[CaucusVote], a: str, b: str) -> dict:
        both, same, opposed = (sum(v.relates(a, b, r) for v in votes) for r in RELATIONS)
        return {"a": a, "b": b, "both": both, "same": same, "opposed": opposed,
                "percent": 100 * same / both if both else None}

    def _proposals(self, votes: Sequence[CaucusVote], caucus: str) -> dict:
        own = [v for v in votes if v.proposers == (caucus,)]
        responses = []
        for other in self.caucuses:
            if other != caucus:
                counts = Counter(v.stances[other] for v in own)
                responses.append({"caucus": other, **{s: counts[s] for s in STANCES}})
        return {"caucus": caucus, "total": len(own), "responses": responses}

    def items(self, session: int | None = None, a: str = "", b: str = "", relation: str | None = None,
              proposer: str = "", stance: str | None = None, page: int = 1) -> dict:
        """證據清單。relation 比較 a 與 b；proposer 只看那個黨團單獨提的，stance 再篩 b 的立場。"""
        found = [v for v in self._in(session)
                 if (not (relation and a and b) or v.relates(a, b, relation))
                 and (not proposer or v.proposers == (proposer,))
                 and (not (stance and b) or v.stances[b] == stance)]
        shown = found[(page - 1) * PAGE_SIZE:page * PAGE_SIZE]
        urls = dict(LyMeeting.objects.filter(code__in={v.meeting_code for v in shown})
                    .values_list("code", "url"))
        return {
            "count": len(found), "page": page, "pages": max(1, -(-len(found) // PAGE_SIZE)),
            "caucuses": self.caucuses,
            "items": [self.item(v, urls.get(v.meeting_code, "")) for v in shown],
        }

    @staticmethod
    def item(vote: CaucusVote, url: str) -> dict:
        """一次表決在清單上的樣子；url 是那場院會的議事網頁面。"""
        return {"id": vote.code, "date": vote.date, "title": vote.topic, "url": url,
                "meeting_code": vote.meeting_code, "stances": vote.stances,
                "tally": dict(zip((YES, NO, ABSTAIN), vote.tally)), "proposers": list(vote.proposers)}


def load(term: int | None = None) -> CaucusVotes | None:
    """這一屆（預設最新的一屆）的表決；沒有算得進來的表決是 None。"""
    term = term or LyVote.objects.aggregate(t=Max("term"))["t"]
    if term is None:
        return None
    data = CaucusVotes(term)
    return data if data.votes else None
