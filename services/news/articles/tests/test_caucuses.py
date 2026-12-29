"""黨團表決關係：從議題認提案黨團、黨團立場、兩兩比較，以及 API（每個數字都點得回清單）。"""
from __future__ import annotations

import itertools
from datetime import date, datetime

from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from articles.caucuses import proposers_of
from articles.models import LyMeeting, LyVote, Membership, Person

NOW = timezone.make_aware(datetime(2026, 10, 4, 3, 40))
KMT, DPP, TPP = "中國國民黨", "民主進步黨", "台灣民眾黨"
URL = "/api/caucus-votes"
_ids = itertools.count(1)


class ProposerTests(SimpleTestCase):
    """議題文字都是第 11 屆真的出現過的寫法。"""

    def _check(self, topic, *expected):
        self.assertEqual(proposers_of(topic), expected, topic)

    def test_a_single_caucus(self):
        self._check("內政委員會 保留335 台灣民眾黨黨團提案", TPP)
        self._check("報告事項第27案 國民黨黨團提議逕付二讀", KMT)
        self._check("討論事項第30案第三條 民進黨黨團版本", DPP)
        self._check("軍人待遇條例第五條 台灣民眾黨黨團附帶決議", TPP)

    def test_joint_proposals_name_every_caucus(self):
        self._check("討論事項第二案第五條 台灣民眾黨黨團、國民黨黨團再修正動議", TPP, KMT)
        self._check("紀念日及節日實施條例第六條 國民黨台灣民眾黨黨團再修正動議", KMT, TPP)
        self._check("中華民國刑法不予增訂第一百七十二條 之二重付表決國民黨民眾黨再修正動議", KMT, TPP)

    def test_the_last_one_named_is_what_was_voted_on(self):
        self._check("台灣民眾黨黨團提案第十二條 民進黨黨團再修正動議", DPP)

    def test_same_caucus_named_twice_is_not_joint(self):
        self._check("國民黨黨團提議增列報告事項第1案 國民黨黨團提議逕付二讀", KMT)

    def test_asking_for_a_vote_on_the_whole_bill_is_not_proposing_it(self):
        """提議的黨團自己投反對：那是要求記名，表決的是整部法案。"""
        self._check("軍人待遇條例第五條條文修正草案 民進黨黨團提議全案表決")
        self._check("紀念日及節日實施條例草案 民進黨黨團提議全案付表決")
        self._check("全案付表決 國民黨黨團提議")

    def test_a_reconsideration_belongs_to_whoever_moved_it(self):
        self._check("討3國民黨黨團針對第11屆第6會期 第2次會議報告事項第32案所提復議案", KMT)
        self._check("重付表決 民進黨黨團對第1會期 第18次會議報告事項所提復議案", DPP)
        self._check("討3-民進黨黨團對第1會期第5次會議 報告事項所提復議案", DPP)
        self._check("重付表決討1民進黨黨團第4次會議 報告事項第9、16、17、18案復議案", DPP)
        self._check("討2民進黨對台灣民眾黨產業創新條例 修正案抽出逕付二讀之決定所提復議案", DPP)
        self._check("討2民進黨團對台灣民眾黨公民投票法 抽出逕付二讀之決定所提復議案", DPP)
        self._check("報告事項增列第一案台灣民眾黨國民黨 黨團針對院會所作之決定提出復議", TPP, KMT)

    def test_unknown_is_not_guessed(self):
        self._check("司法及法制委員會 保留4 委員翁曉玲等提案")
        self._check("討論事項第一案 全案表決")
        self._check("國民黨黨團提議增列報告事項第1案 委員陳清龍等 針對本案之決議提出復議")
        self._check("")


def _member(name, caucus, start=None, end=None):
    return Membership.objects.create(person=Person.objects.create(name=name), source="ly", name=name,
                                     term="第11屆", caucus=caucus, start_date=start, end_date=end)


def _vote(yes="", no="", abstain="", topic="全案表決", day="2026-03-06", session=5, meeting="M1", code=""):
    """名字都是一個字：yes="甲乙" 是甲、乙兩人贊成。"""
    n = next(_ids)
    return LyVote.objects.create(
        code=code or f"V{n:04}", term=11, session_number=session, meeting_code=meeting, topic=topic,
        date=date.fromisoformat(day) if day else None, yes=list(yes), no=list(no),
        abstain=list(abstain), voters=[*yes, *no, *abstain], synced_at=NOW)


class CaucusVoteApiTests(TestCase):
    """國民黨 甲乙丙、民進黨 丁戊、民眾黨 己庚。"""

    def setUp(self):
        for names, caucus in (("甲乙丙", KMT), ("丁戊", DPP), ("己庚", TPP)):
            for name in names:
                _member(name, caucus)

    def _get(self, **params):
        res = self.client.get(URL, params)
        self.assertEqual(res.status_code, 200, res.content)
        return res.json()

    def _pair(self, a, b, **params):
        return next(p for p in self._get(**params)["pairs"] if {p["a"], p["b"]} == {a, b})

    def _items(self, **params):
        res = self.client.get(f"{URL}/items", params)
        self.assertEqual(res.status_code, 200, res.content)
        return res.json()

    def test_pairs_count_same_and_opposed_among_votes_both_took_part_in(self):
        _vote(yes="甲乙丙己庚", no="丁戊")
        _vote(yes="甲乙丙", no="己庚丁戊")
        _vote(yes="己庚", abstain="甲乙丙", no="丁戊")
        _vote(yes="己庚", no="丁戊")                      # 國民黨沒投
        self.assertEqual(self._pair(KMT, TPP), {
            "a": KMT, "b": TPP, "both": 3, "same": 1, "opposed": 1, "percent": 100 / 3})
        self.assertEqual(self._get()["votes"], 4)

    def test_a_pair_that_never_voted_together_has_no_percentage(self):
        _vote(yes="甲乙丙")
        pair = self._pair(KMT, TPP)
        self.assertEqual((pair["both"], pair["percent"]), (0, None))

    def test_a_stance_needs_more_than_half_of_the_members_in_office(self):
        _vote(yes="甲己庚", topic="台灣民眾黨黨團提案")      # 國民黨 3 人只有 1 人投：立場是沒投票
        _vote(yes="己", no="庚", topic="台灣民眾黨黨團提案")  # 民眾黨一比一：分散
        row = next(p for p in self._get()["proposals"] if p["caucus"] == TPP)
        self.assertEqual(row["total"], 2)
        kmt = next(r for r in row["responses"] if r["caucus"] == KMT)
        self.assertEqual(kmt, {"caucus": KMT, "yes": 0, "no": 0, "abstain": 0, "absent": 2, "split": 0})
        self.assertEqual(self._items(a=TPP, b=KMT)["items"][0]["stances"][TPP], "split")

    def test_members_who_had_left_are_not_counted_as_absent(self):
        for name in "辛壬癸子":
            _member(name, KMT, end=date(2026, 1, 1))
        _vote(yes="甲乙丙己庚")
        self.assertEqual(self._pair(KMT, TPP)["same"], 1)

    def test_every_caucus_gets_the_same_proposal_table_and_joint_ones_are_apart(self):
        _vote(yes="己庚", no="甲乙丙丁戊", topic="保留1 台灣民眾黨黨團提案")
        _vote(yes="丁戊", no="甲乙丙己庚", topic="保留2 民進黨黨團提案")
        _vote(yes="甲乙丙己庚", topic="第五條 台灣民眾黨黨團、國民黨黨團再修正動議")
        _vote(yes="甲乙丙己庚")
        data = self._get()
        self.assertEqual({p["caucus"]: p["total"] for p in data["proposals"]}, {KMT: 0, DPP: 1, TPP: 1})
        self.assertEqual((data["joint"], data["unattributed"]), (1, 1))

    def test_votes_without_names_or_date_are_reported_and_left_out(self):
        _vote()
        _vote(yes="甲乙丙己庚", day=None)
        _vote(yes="甲乙丙己庚")
        data = self._get()
        self.assertEqual((data["votes"], data["skipped"]), (1, 2))

    def test_filter_by_session(self):
        _vote(yes="甲乙丙己庚", session=4, day="2025-10-03")
        _vote(yes="甲乙丙", no="己庚", session=5)
        data = self._get(session=4)
        self.assertEqual((data["votes"], data["session"], data["sessions"]), (1, 4, [5, 4]))
        self.assertEqual((data["first"], data["last"]), ("2025-10-03", "2025-10-03"))
        self.assertEqual(self.client.get(URL, {"session": 9}).status_code, 404)

    def test_nothing_synced_is_404(self):
        self.assertEqual(self.client.get(URL).status_code, 404)

    def test_items_match_the_numbers_of_a_pair(self):
        LyMeeting.objects.create(code="M1", kind="plenary", term=11, session_number=5, name="院會",
                                 url="https://ppg.ly.gov.tw/ppg/sittings/1/details", synced_at=NOW)
        _vote(yes="甲乙丙己庚")
        _vote(yes="甲乙丙", no="己庚", topic="普發現金", day="2026-03-07")
        _vote(yes="甲乙丙")
        for relation, count in (("both", 2), ("same", 1), ("opposed", 1)):
            self.assertEqual(self._items(a=KMT, b=TPP, relation=relation)["count"], count, relation)
        item = self._items(a=KMT, b=TPP, relation="opposed")["items"][0]
        self.assertEqual((item["title"], item["date"], item["url"]),
                         ("普發現金", "2026-03-07", "https://ppg.ly.gov.tw/ppg/sittings/1/details"))
        self.assertEqual(item["stances"], {KMT: "yes", DPP: "absent", TPP: "no"})
        self.assertEqual(item["tally"], {"yes": 3, "no": 2, "abstain": 0})

    def test_items_match_the_numbers_of_a_proposal_row(self):
        _vote(yes="己庚", topic="台灣民眾黨黨團提案")
        _vote(yes="己庚甲乙丙", topic="台灣民眾黨黨團提案")
        self.assertEqual(self._items(proposer=TPP)["count"], 2)
        self.assertEqual(self._items(proposer=TPP, b=KMT, stance="absent")["count"], 1)

    def test_items_are_paged_newest_first(self):
        for day in range(1, 29):
            _vote(yes="甲乙丙", day=f"2026-03-{day:02}")
            _vote(yes="甲乙丙", day=f"2026-04-{day:02}")
        first, second = self._items(), self._items(page=2)
        self.assertEqual((first["count"], first["pages"], len(first["items"]), len(second["items"])),
                         (56, 2, 50, 6))
        self.assertEqual(first["items"][0]["date"], "2026-04-28")

    def test_votes_on_the_same_day_follow_the_gazette_line_numbers(self):
        """表決代碼的行號沒有補零：照字串排，69 會排在 423 後面。"""
        for line in (69, 423, 1200):
            _vote(yes="甲乙丙", code=f"1159101_00004_{line}")
        self.assertEqual([v["id"].rsplit("_", 1)[-1] for v in self._items()["items"]], ["1200", "423", "69"])

    def test_a_session_with_nothing_to_count_is_not_offered(self):
        _vote(session=6)
        self.assertEqual(self.client.get(URL).status_code, 404)
        _vote(yes="甲乙丙", session=5)
        self.assertEqual(self._get()["sessions"], [5])
        self.assertEqual(self.client.get(URL, {"session": 6}).status_code, 404)

    def test_items_reject_what_is_not_a_caucus_or_a_filter(self):
        _vote(yes="甲乙丙")
        self.assertEqual(self.client.get(f"{URL}/items", {"a": "沒有這個黨", "b": KMT}).status_code, 404)
        self.assertEqual(self.client.get(f"{URL}/items", {"relation": "friends"}).status_code, 422)
