"""黨團協商時間軸：從議題與案由認法案、把表決接回法案（寧可接不上、不能接錯）、同步，以及 API。"""
from __future__ import annotations

import io
import json
import urllib.error
import urllib.parse
from datetime import date, datetime
from unittest import mock

from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from articles.models import (LyMeeting, LyNegotiation, LyNegotiationSpeech, LyPlenaryCase, LyVote,
                             Membership, Person)
from articles.negotiation_source import (NegotiationSource, draft_names, laws_in, link_votes,
                                         plenary_cases, sync_negotiations, topic_law)

NOW = timezone.make_aware(datetime(2026, 12, 20, 3, 40))
KMT, DPP, TPP = "中國國民黨", "民主進步黨", "台灣民眾黨"


def _section(name, doc="D1", start=0, end=99, meeting="院會-11-5-9", day="2026-04-24", unit="討論事項",
             labels=()):
    return {"會議代碼": meeting, "日期": day, "單元種類": unit, "段名": name, "標籤": list(labels),
            "文件編號": doc, "發言起": start, "發言迄": end}


def _row(code, topic, speech="", meeting="院會-11-5-9"):
    return {"表決代碼": code, "會議代碼": meeting, "表決議題": topic, "發言編號": speech}


class LawNameTests(SimpleTestCase):
    def test_the_law_a_topic_starts_with(self):
        for topic, law in (
                ("紀念日及節日實施條例第十條 國民黨台灣民眾黨黨團再修正動議", "紀念日及節日實施條例"),
                ("重付表決 公路法第七十九條 台灣民眾黨黨團、國民黨黨團再修正動議", "公路法"),
                ("中華民國刑法不予增訂第一百七十二條 之二重付表決國民黨民眾黨再修正動議", "中華民國刑法"),
                ("立法院組織法第三十二條 國民黨黨團再修正動議", "立法院組織法"),
                ("因應國際情勢強化經濟社會及民生 國安韌性特別條例草案 全案表決",
                 "因應國際情勢強化經濟社會及民生國安韌性特別條例"),
                ("中央行政機關組織基準法 台灣民眾黨黨團提議附帶決議", "中央行政機關組織基準法")):
            self.assertEqual(topic_law(topic), law, topic)

    def test_the_civil_code_with_its_one_character_name_and_four_digit_articles(self):
        self.assertEqual(topic_law("民法第一千二百二十三條 國民黨黨團再修正動議"), "民法")
        self.assertEqual(topic_law("民法第九百條及土地法第三條"), "民法")
        self.assertEqual(laws_in("民法第一千二百二十三條條文修正草案〔逐條討論／表決／三讀〕"), ("民法",))
        self.assertEqual(laws_in("民法繼承編施行法增訂第十二條條文草案"), ("民法繼承編施行法",))

    def test_a_law_named_later_in_the_topic_is_not_what_was_voted_on(self):
        """復議的是「逕付二讀的決定」，不是法案的內容。"""
        for topic in ("討2民進黨對台灣民眾黨產業創新條例 修正案抽出逕付二讀之決定所提復議案",
                      "台灣民眾黨黨團提案第八條 民進黨黨團再修正動議", "議事日程草案討論事項 民進黨黨團提議", ""):
            self.assertEqual(topic_law(topic), "", topic)

    def test_laws_quoted_in_the_agenda(self):
        self.assertEqual(laws_in("併案審查考試院函請審議「公務人員任用法部分條文修正草案」、委員翁曉玲等17人擬具"
                                 "「公務人員任用法第二十二條條文修正草案」及「公教人員保險法第三十五條條文修正草案」"),
                         ("公務人員任用法", "公教人員保險法"))
        self.assertEqual(laws_in("揭弊者保護法草案〔廣泛討論／三讀〕"), ("揭弊者保護法",))
        self.assertEqual(laws_in("繼續研商「中華民國115年度中央政府總預算案」（公務預算部分）"), ())
        self.assertEqual(laws_in("議案協商"), ())
        self.assertEqual(laws_in("建請院會作成決議：「依憲法增修條文第四條規定，邀請總統國情報告」"), ())


def _bill(title, *official):
    return {"議事網資料": [{"關係文書": {"議案": [{"標題": title, "法律編號:str": list(official)}]}}]}


class DraftNameTests(SimpleTestCase):
    def test_drafts_reviewed_together_take_the_official_name(self):
        self.assertEqual(draft_names([_bill("併案審查委員甲擬具「揭弊者保護法草案」、委員乙擬具「公益揭弊者保護法草案」及"
                                            "委員丙擬具「公益揭弊者保護法草案」案。", "公益揭弊者保護法")]),
                         {"揭弊者保護法": "公益揭弊者保護法"})

    def test_an_amendment_to_an_existing_law_is_not_another_name(self):
        self.assertEqual(draft_names([
            _bill("「住宅法第三條條文修正草案」及「租賃專法草案」案。", "住宅法"),
            _bill("「地質法草案」及「礦業法草案」案。", "地質法", "礦業法"),
            _bill("「甲乙法草案」案。")]), {})

    def test_a_draft_name_under_two_official_names_is_left_alone(self):
        self.assertEqual(draft_names([_bill("「運動發展法草案」案。", "體育法"), _bill("「運動發展法草案」案。", "健康法")]), {})


class LinkVoteTests(SimpleTestCase):
    def test_the_topic_wins_over_the_position_in_the_gazette(self):
        """院會-11-3-11：上游漏了第二案的開頭，紀念日條例的表決落在第一案的段裡。"""
        sections = [_section("第一案 因應通膨強化社會韌性特別條例草案〔三讀〕")]
        self.assertEqual(link_votes([_row("V1", "紀念日及節日實施條例第十條 國民黨黨團再修正動議", "D1-0066")],
                                    sections), {"V1": "紀念日及節日實施條例"})

    def test_a_case_number_is_looked_up_in_the_same_meeting(self):
        sections = [_section("第三十案 新住民權益保障法草案〔逐條討論〕"),
                    _section("第三十案 刑事訴訟法第一條條文修正草案", meeting="院會-11-1-20")]
        rows = [_row("V1", "討論事項第30案第五條 民進黨黨團修正動議"),
                _row("V2", "重付表決 討論事項第三十案 全案表決"),
                _row("V3", "報告事項第30案 國民黨黨團提議逕付二讀")]
        self.assertEqual(link_votes(rows, sections), {"V1": "新住民權益保障法", "V2": "新住民權益保障法"})

    def test_two_laws_under_one_case_number_are_not_guessed(self):
        sections = [_section("第一案 地質法第五條條文修正草案"), _section("第一案 住宅法第三條條文修正草案", doc="D2")]
        self.assertEqual(link_votes([_row("V1", "討論事項第一案 全案表決")], sections), {})

    def test_an_article_number_alone_uses_the_position_in_the_gazette(self):
        sections = [_section("第一案 揭弊者保護法草案〔逐條討論〕", start=10, end=40),
                    _section("第一案 第八條 表決：再修正動議｜出席107", start=20, end=22)]
        rows = [_row("V1", "委員吳宗憲第八條等提案 台灣民眾黨國民黨再修正動議第9條", "D1-0021"),
                _row("V2", "名稱 民進黨黨團再修正動議", "D1-0030"),
                _row("V3", "延長開會時間 國民黨黨團提議", "D1-0031"),
                _row("V4", "第九條 民進黨黨團再修正動議", "D1-0077"),
                _row("V5", "第九條 民進黨黨團再修正動議")]
        self.assertEqual(link_votes(rows, sections), {"V1": "揭弊者保護法", "V2": "揭弊者保護法"})

    def test_a_case_that_contradicts_any_topic_is_not_used_for_positions(self):
        """同一段裡有別的法案的表決，表示上游的段落切錯了：只寫條次的一律不接。"""
        sections = [_section("第五案 環境影響評估法第五條條文修正草案")]
        rows = [_row("V1", "發展觀光條例第十一條 國民黨黨團再修正動議", "D1-0054"),
                _row("V2", "第十二條 國民黨黨團再修正動議", "D1-0058")]
        self.assertEqual(link_votes(rows, sections), {"V1": "發展觀光條例"})
        rows[0] = _row("V1", "討論事項第六案 全案表決", "D1-0054")
        self.assertEqual(link_votes(rows, sections), {})

    def test_reconsideration_of_an_earlier_procedural_decision_is_not_linked(self):
        sections = [_section("第一案 公民投票法第二十一條條文修正草案")]
        rows = [_row("V1", "討1民進黨黨團針對第11屆第5會期 第18次會議報告事項第87案所提復議案", "D1-0004")]
        self.assertEqual(link_votes(rows, sections), {})


class PlenaryCaseTests(SimpleTestCase):
    def test_stages_and_days_of_one_law_in_one_meeting(self):
        labels = ("廣泛討論", "表決", "三讀", "宣讀協商結論")
        cases = plenary_cases([
            _section("第一案 揭弊者保護法草案〔三讀〕", labels=labels),
            _section("第一案 揭弊者保護法草案〔三讀〕〔續〕", labels=labels, day="2026-04-28"),
            _section("第一案 第八條 表決：再修正動議", labels=("表決",)),
            _section("第二案 國民黨黨團，有鑑於某事", labels=("大體討論",)),
            _section("表決提議－民進黨提案", unit="議事日程")])
        self.assertEqual(cases, {("院會-11-5-9", "揭弊者保護法"): {
            "dates": [date(2026, 4, 24), date(2026, 4, 28)], "stages": ["宣讀協商結論", "三讀"]}})

    def test_the_official_list_of_third_readings_fills_what_the_sections_missed(self):
        """2026-12 實測：段落標記漏了二十幾件三讀，立法院職權行使法是其中之一。"""
        passed = [{"會議代碼": "院會-11-1-15", "日期": ["2024-05-24", "2024-05-28"],
                   "三讀法案": [{"法律編號:str": ["立法院職權行使法"]}, {"法律編號": []}]}]
        self.assertEqual(plenary_cases([], passed), {("院會-11-1-15", "立法院職權行使法"): {
            "dates": [date(2024, 5, 24), date(2024, 5, 28)], "stages": ["三讀"]}})

    def test_drafts_are_stored_under_the_official_name(self):
        aliases = {"揭弊者保護法": "公益揭弊者保護法"}
        sections = [_section("第一案 揭弊者保護法草案")]
        self.assertEqual(list(plenary_cases(sections, aliases=aliases)), [("院會-11-5-9", "公益揭弊者保護法")])
        rows = [_row("V1", "公益揭弊者保護法第一條 國民黨黨團再修正動議", "D1-0001"), _row("V2", "名稱 民進黨黨團修正動議", "D1-0002")]
        self.assertEqual(link_votes(rows, sections, aliases), dict.fromkeys(("V1", "V2"), "公益揭弊者保護法"))


def _meet(code="黨團協商-1", count=2, reason="「住宅法第三條條文修正草案」案。", laws=("住宅法",), day="2026-04-10"):
    return {"會議代碼": code, "屆": 11, "會期": 5, "日期": [day],
            "會議資料": [{"會議單位": "朝野黨團協商(內政委員會)", "會議事由": reason, "日期": day,
                      "ppg_url": "https://ppg.ly.gov.tw/ppg/sittings/2026041001/details?meetingDate=115/04/10"}],
            "議事網資料": [{"關係文書": {"議案": [{"標題": "x", "議案編號": "1", "法律編號:str": list(laws)}]}}],
            "資料狀態": {"公報發言數": count}}


def _speech(n, speaker, text, role="委員", kind="發言", code="黨團協商-1"):
    return {"發言編號": f"{code}-{n:04}", "會議代碼": code, "日期": "2026-04-10", "順序": n, "區塊種類": kind,
            "發言者": speaker, "發言者身分": role, "內文": text}


class FakeApi:
    """照 LYAPI 的路徑回固定的資料；記下每一次問了什麼。"""

    def __init__(self, **rows):
        self.rows = {"meets": [_meet()], "meet_sections": [], "votes": [],
                     "speeches": [_speech(1, "甲", "我們有不同意見。"), _speech(2, "甲", "請發言。", kind="主席程序")], **rows}
        self.asked: list[tuple[str, dict]] = []
        self.fail: str | None = None

    def __call__(self, url):
        parts = urllib.parse.urlsplit(url)
        path, query = parts.path.rsplit("/", 1)[-1], urllib.parse.parse_qs(parts.query)
        self.asked.append((path, query))
        if path == self.fail:
            raise urllib.error.URLError("斷線")
        rows = self.rows[path]
        if path == "meets":
            rows = [r for r in rows if r.get("會議種類", "黨團協商") == query["會議種類"][0]]
        if path == "speeches":
            rows = [r for r in rows if r["會議代碼"] == query["會議代碼"][0]]
        return json.dumps({"total": len(rows), "total_page": 1, path: rows})

    def paths(self):
        return [path for path, _ in self.asked]

    def sync(self, **kwargs):
        source = NegotiationSource(base="https://x.invalid/v2", term=11, fetch=self, sleep=lambda s: None)
        return sync_negotiations(source=source, **kwargs)


class SyncTests(TestCase):
    def test_stores_negotiations_and_only_what_people_said(self):
        FakeApi().sync()
        stored = LyNegotiation.objects.get()
        self.assertEqual((stored.code, stored.session_number, stored.date, stored.laws, stored.unit),
                         ("黨團協商-1", 5, date(2026, 4, 10), ["住宅法"], "內政委員會"))
        self.assertTrue(stored.url.startswith("https://ppg.ly.gov.tw/"))
        self.assertEqual([(s.order, s.speaker, s.text) for s in stored.speeches.all()], [(1, "甲", "我們有不同意見。")])

    def test_transcripts_already_stored_are_not_fetched_again(self):
        api = FakeApi()
        api.sync()
        api.asked.clear()
        api.sync()
        self.assertNotIn("speeches", api.paths())
        api.rows["meets"] = [_meet(count=3)]
        api.rows["speeches"].append(_speech(3, "丁", "補一句。"))
        api.sync()
        self.assertEqual(LyNegotiationSpeech.objects.count(), 2)

    def test_no_gazette_yet_is_not_fetched(self):
        api = FakeApi(meets=[_meet(count=0)])
        report = api.sync()
        self.assertNotIn("speeches", api.paths())
        self.assertIn("1 場還沒有公報逐字紀錄", str(report))

    def test_links_votes_and_clears_links_that_no_longer_hold(self):
        for code, law in (("V1", ""), ("V2", "舊的法")):
            LyVote.objects.create(code=code, term=11, session_number=5, meeting_code="院會-11-5-9", law=law,
                                  topic="x", synced_at=NOW)
        FakeApi(votes=[_row("V1", "住宅法第三條 國民黨黨團再修正動議"), _row("V2", "會議延長 國民黨黨團提議")],
                meet_sections=[_section("第一案 住宅法第三條條文修正草案", labels=("三讀",))]).sync()
        self.assertEqual(dict(LyVote.objects.values_list("code", "law")), {"V1": "住宅法", "V2": ""})
        self.assertEqual(LyPlenaryCase.objects.get().stages, ["三讀"])

    def test_links_stay_when_the_list_of_negotiations_comes_back_empty(self):
        """草案的官方名稱是從協商清單來的：清單是空的還重接，會把表決接到草案的名稱去。"""
        LyVote.objects.create(code="V1", term=11, session_number=5, meeting_code="院會-11-5-9", topic="x",
                              law="公益揭弊者保護法", synced_at=NOW)
        FakeApi(meets=[], votes=[_row("V1", "揭弊者保護法第三條 國民黨黨團再修正動議")],
                meet_sections=[_section("第一案 揭弊者保護法草案")]).sync()
        self.assertEqual(LyVote.objects.get().law, "公益揭弊者保護法")

    def test_an_empty_transcript_is_a_failure_and_is_fetched_again(self):
        api = FakeApi()
        api.sync()
        speeches, api.rows["speeches"] = api.rows["speeches"], []
        api.rows["meets"] = [_meet(count=3)]
        self.assertEqual(api.sync().failed, ["黨團協商-1"])
        self.assertEqual(LyNegotiationSpeech.objects.count(), 1)
        api.rows["speeches"] = [*speeches, _speech(3, "丁", "補一句。")]
        api.sync()
        self.assertEqual(LyNegotiationSpeech.objects.count(), 2)

    def test_drafts_are_kept_with_the_official_name(self):
        meet = _meet(reason="「揭弊者保護法草案」案。", laws=("公益揭弊者保護法",))
        meet["議事網資料"][0]["關係文書"]["議案"][0]["標題"] = "「揭弊者保護法草案」案。"
        passed = {"會議代碼": "院會-11-2-15", "會議種類": "院會", "日期": ["2024-12-27"],
                  "三讀法案": [{"法律編號:str": ["公益揭弊者保護法"]}]}
        FakeApi(meets=[meet, passed], votes=[_row("V1", "會議延長 國民黨黨團提議")],
                meet_sections=[_section("第一案 國民黨黨團，有鑑於某事")]).sync()
        stored = LyNegotiation.objects.get()
        self.assertEqual((stored.laws, stored.drafts), (["公益揭弊者保護法"], {"公益揭弊者保護法": ["揭弊者保護法"]}))
        self.assertEqual(LyPlenaryCase.objects.get().law, "公益揭弊者保護法")

    def test_removes_negotiations_the_api_no_longer_has_but_not_when_it_returns_nothing(self):
        api = FakeApi(meets=[_meet(), _meet("黨團協商-2", count=0)])
        api.sync()
        api.rows["meets"] = [_meet()]
        api.sync()
        self.assertEqual(LyNegotiation.objects.count(), 1)
        api.rows["meets"] = []
        api.sync()
        self.assertEqual(LyNegotiation.objects.count(), 1)

    def test_a_failed_list_leaves_everything_as_it_was(self):
        api = FakeApi()
        api.sync()
        api.rows["meets"] = [_meet(laws=("地質法",), reason="")]
        api.fail = "meet_sections"
        with mock.patch("articles.management.commands.sync_negotiations.sync_negotiations",
                        side_effect=lambda **kw: api.sync()), self.assertRaises(CommandError):
            call_command("sync_negotiations", stdout=io.StringIO())
        self.assertEqual(LyNegotiation.objects.get().laws, ["住宅法"])

    def test_a_transcript_that_fails_keeps_the_ones_before_it(self):
        api = FakeApi(meets=[_meet(), _meet("黨團協商-2", count=1)])
        original = api.__class__.__call__

        def flaky(url):
            if "speeches" in url and urllib.parse.quote("黨團協商-2") in url:
                raise urllib.error.URLError("斷線")
            return original(api, url)

        source = NegotiationSource(base="https://x.invalid/v2", term=11, fetch=flaky, sleep=lambda s: None)
        report = sync_negotiations(source=source)
        self.assertEqual(LyNegotiationSpeech.objects.count(), 1)
        self.assertEqual(report.failed, ["黨團協商-2"])
        self.assertEqual(LyNegotiation.objects.get(code="黨團協商-2").speech_count, 0)


def _negotiation(code="N1", laws=("住宅法",), day="2026-04-10", session=5, speeches=(), drafts=None):
    row = LyNegotiation.objects.create(
        code=code, term=11, session_number=session, date=date.fromisoformat(day), unit="內政委員會", topic="事由",
        laws=list(laws), drafts=drafts or {}, url="https://ppg.ly.gov.tw/ppg/sittings/1/", speech_count=len(speeches), synced_at=NOW)
    LyNegotiationSpeech.objects.bulk_create(
        LyNegotiationSpeech(negotiation=row, order=i, date=row.date, speaker=who, role=role, text=text)
        for i, (who, role, text) in enumerate(speeches))
    return row


def _vote(code, law="住宅法", yes="", no="", meeting="M1", day="2026-04-24"):
    return LyVote.objects.create(code=code, term=11, session_number=5, meeting_code=meeting, law=law,
                                 topic="第三條 國民黨黨團再修正動議", date=date.fromisoformat(day), yes=list(yes),
                                 no=list(no), voters=[*yes, *no], synced_at=NOW)


class NegotiationApiTests(TestCase):
    """國民黨 甲乙丙、民進黨 丁戊、民眾黨 己庚。"""

    def setUp(self):
        for names, caucus in (("甲乙丙", KMT), ("丁戊", DPP), ("己庚", TPP)):
            for name in names:
                Membership.objects.create(person=Person.objects.create(name=name), source="ly", name=name,
                                          term="第11屆", caucus=caucus)

    def _get(self, path, status=200, **params):
        res = self.client.get(f"/api/negotiations{path}", params)
        self.assertEqual(res.status_code, status, res.content)
        return res.json()

    def test_laws_with_counts_newest_first(self):
        _negotiation("N1", day="2026-04-10", drafts={"住宅法": ["居住法"]})
        _negotiation("N2", day="2026-04-17", laws=("住宅法", "地質法"))
        _negotiation("N3", day="2026-05-01", laws=())
        _vote("V1", yes="甲乙丙己庚", no="丁戊")
        _vote("V2", law="")
        LyPlenaryCase.objects.create(term=11, meeting_code="M1", law="住宅法", dates=["2026-04-24"], stages=["三讀"])
        data = self._get("")
        self.assertEqual((data["negotiations"], data["without_law"], data["votes"], data["votes_linked"]), (3, 1, 2, 1))
        self.assertEqual(data["laws"], [
            {"law": "住宅法", "drafts": ["居住法"], "negotiations": 2, "votes": 1, "first": "2026-04-10", "last": "2026-04-24",
             "stages": ["三讀"]},
            {"law": "地質法", "drafts": [], "negotiations": 1, "votes": 0, "first": "2026-04-17", "last": "2026-04-17",
             "stages": []}])

    def test_a_vote_without_ballots_is_counted_neither_in_the_list_nor_on_the_timeline(self):
        _negotiation()
        _vote("V1", yes="甲乙丙", no="丁戊")
        _vote("V2")
        self.assertEqual(self._get("")["laws"][0]["votes"], 1)
        self.assertEqual(self._get("/law", name="住宅法")["votes"], 1)

    def test_the_timeline_runs_from_negotiation_to_vote(self):
        LyMeeting.objects.create(code="M1", kind="plenary", term=11, session_number=5, name="院會",
                                 url="https://ppg.ly.gov.tw/ppg/sittings/9/", synced_at=NOW)
        LyPlenaryCase.objects.create(term=11, meeting_code="M1", law="住宅法", dates=["2026-04-24", "2026-04-28"],
                                     stages=["宣讀協商結論", "三讀"])
        _negotiation(speeches=(("甲", "主席", "開會。"), ("己", "委員", "不同意。"), ("己", "委員", "還是不同意。"),
                               ("丁", "委員", "同意。"), ("某部長", "官員", "說明。")))
        LyNegotiation.objects.update(drafts={"住宅法": ["居住法"], "地質法": ["地層法"]})
        _vote("V2", yes="甲乙丙", no="丁戊己庚")
        _vote("V1", yes="甲乙丙己庚", no="丁戊")
        data = self._get("/law", name="住宅法")
        self.assertEqual([e["kind"] for e in data["events"]], ["negotiation", "plenary"])
        self.assertEqual(data["drafts"], ["居住法"])
        talk, plenary = data["events"]
        self.assertEqual(talk["speakers"], {"caucuses": [{"caucus": KMT, "count": 0}, {"caucus": TPP, "count": 2},
                                                         {"caucus": DPP, "count": 1}], "chair": 1, "others": 1})
        self.assertEqual((plenary["first"], plenary["last"], plenary["stages"]),
                         ("2026-04-24", "2026-04-28", ["宣讀協商結論", "三讀"]))
        self.assertEqual([v["id"] for v in plenary["votes"]], ["V1", "V2"])
        self.assertEqual(plenary["votes"][1]["stances"], {KMT: "yes", DPP: "no", TPP: "no"})
        self.assertEqual(plenary["url"], "https://ppg.ly.gov.tw/ppg/sittings/9/")
        pair = next(p for p in data["pairs"] if {p["a"], p["b"]} == {KMT, TPP})
        self.assertEqual((pair["both"], pair["same"], pair["opposed"]), (2, 1, 1))

    def test_a_negotiation_without_a_transcript_has_no_speaker_counts(self):
        _negotiation()
        self.assertIsNone(self._get("/law", name="住宅法")["events"][0]["speakers"])

    def test_the_transcript_can_be_limited_to_one_caucus(self):
        _negotiation(speeches=(("甲", "主席", "開會。"), ("己", "委員", "不同意。"), ("某部長", "官員", "說明。")))
        data = self._get("/meeting", code="N1")
        self.assertEqual([(s["speaker"], s["role"], s["caucus"], s["text"]) for s in data["speeches"]],
                         [("甲", "主席", KMT, "開會。"), ("己", "委員", TPP, "不同意。"), ("某部長", "官員", "", "說明。")])
        self.assertEqual((data["laws"], data["count"]), (["住宅法"], 3))
        only = self._get("/meeting", code="N1", caucus=TPP)
        self.assertEqual([s["speaker"] for s in only["speeches"]], ["己"])

    def test_unknown_names_are_404(self):
        self._get("", status=404)
        _negotiation()
        self._get("/law", status=404, name="沒有這部法")
        self._get("/meeting", status=404, code="N9")
        self._get("/meeting", status=404, code="N1", caucus="亂打")
