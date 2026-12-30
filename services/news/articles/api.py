"""django-ninja 的 news API。Astro 前端讀的就是這些端點。"""
from __future__ import annotations

from datetime import date as date_type
from datetime import datetime
from typing import Literal
from urllib.parse import quote

from django.db.models import Max, Q
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone
from ninja import NinjaAPI, Query, Schema

from . import bill_topics, caucuses, chamber, followups, negotiations, profiles, topics
from .models import (COUNCIL_SOURCES, Article, ArticleSource, ArticleStatus, BillTopicEvaluation,
                     FollowUpEvaluation, Membership, Person, ProfileStat, Session, TopicEvaluation)
from .speakers import diarization_view, point_views, render_placeholders, speaker_views

api = NinjaAPI(title="議會質詢摘要 API", version="1.0", urls_namespace="news")

# 來源代碼（Article.source）。宣告成 Literal，ninja 會把非法值擋成 422，
# 而不是讓一個打錯的 ?source= 變成空清單或 500。清單從列舉來，不在這裡再抄一份
SourceParam = Literal[tuple(ArticleSource.values)]
# 政策領域代碼，或 any（有通過版本的分類、哪個領域都可以）。同樣宣告成 Literal，打錯的回 422。
# 清單從 topics.TOPICS 來，不在這裡再抄一份
TopicParam = Literal[(*topics.TOPIC_KEYS, topics.ANY_TOPIC)]

CaucusRelationParam = Literal[caucuses.RELATIONS]
CaucusStanceParam = Literal[caucuses.STANCES]

_MAX_PAGE_SIZE = 50
# 頁碼上限：SQLite 的 OFFSET 綁定超過 int64 會直接 500，而前端會把訪客
# 網址上的 ?page= 原樣轉手過來。
_MAX_PAGE = 10_000


class PointOut(Schema):
    """多人影片一頁裡的一個重點：誰說的（display 已經是名字或中性標籤）、在影片的第幾秒、說了什麼。"""
    speaker: str
    display: str
    start: float
    text: str


class SlideOut(Schema):
    index: int
    title: str
    bullets: list[str]
    detail: str
    timestamp: float
    image_url: str | None
    # 只有多人影片有；議會與單人影片是空清單
    points: list[PointOut] = []


class LawSourceOut(Schema):
    law: str
    article: str
    title: str
    excerpt: str
    official_url: str
    api_url: str


class KeyNumberOut(Schema):
    value: str
    unit: str
    label: str
    quote: str
    # 舊資料沒有這三個欄位，給預設值才不會讓整篇 500
    law: str = ""
    article: str = ""
    sources: list[LawSourceOut] = []


class AskOut(Schema):
    request: str
    deadline: str
    response: str


class BriefOut(Schema):
    one_liner: str
    key_numbers: list[KeyNumberOut]
    asks: list[AskOut]


class ArticleCardOut(Schema):
    slug: str
    ivod_id: str
    source: str
    # 講者「當時」的政黨全名；聯合質詢多黨用頓號分隔；查無任期就空字串
    party: str
    title: str
    speaker: str
    meeting: str
    date: date_type
    duration_seconds: int
    ivod_url: str
    teaser: str
    cover_image_url: str | None
    slide_count: int


class VideoSpeakerOut(Schema):
    """多人影片裡的一位說話者。

    不叫 SpeakerOut：那個名字已經是 /speakers（發言者清單）的回應。
    display 是版面上實際顯示的字：操作者取的名字，沒有就是 GPU 給的中性標籤（「發言者 A」）；
    被併掉的編號跟著併進去的那位走。basis 是 operator 才代表名字有人確認過，none 代表還只是中性標籤。
    """
    id: str
    label: str
    name: str
    role: str
    display: str
    # participant＝主要發言者；minor＝只講了幾句的其他聲音
    kind: str
    seconds: float
    turns: int
    # none＝沒有人確認過身分；operator＝操作者用 label_video 設定的
    basis: str
    flags: list[str]


class DiarizationOut(Schema):
    """說話者區分的結果摘要（給網頁顯示「區分可能不準」的提示）。"""
    # ok 或 warn
    status: str
    warnings: list[str]
    requested_speakers: int | None
    found_speakers: int


class ArticleDetailOut(ArticleCardOut):
    source_note: str
    transcript_text: str
    # 沒有摘要卡就是 null：前端退回只用導言的版面
    brief: BriefOut | None
    slides: list[SlideOut]
    # 影片裡的說話者（多人影片才有）；議會的文章與單人影片是空清單
    speakers: list[VideoSpeakerOut] = []
    # 說話者區分的結果；議會的文章與單人影片是 null
    diarization: DiarizationOut | None = None


class ArticleListOut(Schema):
    count: int
    page: int
    page_size: int
    pages: int
    items: list[ArticleCardOut]


class SpeakerOut(Schema):
    name: str
    # 同名的人在不同議會分開算：立法院的「王〇〇」與市議會的不是同一位
    source: str
    count: int
    latest_date: date_type | None
    party: str = ""
    district: str = ""
    # 同來源、同名的任期所屬的人；發言者頁靠它找側寫。查無任期就是 null
    person_id: int | None = None


class SessionOut(Schema):
    id: int
    source: str
    term: str
    name: str
    # 資料涵蓋範圍（掛在這個會期的文章最早與最晚的日期），不是官方起訖
    start_date: date_type | None
    end_date: date_type | None


class PersonRefOut(Schema):
    id: int
    name: str


class IndicatorOut(Schema):
    key: str
    label: str
    unit: str
    # 分母是 0 時是 null；發言次數是整數
    value: int | float | None
    n: int
    n_unit: str
    # 樣本不足或同儕不足時是 null；沒有先捨入，頁面自己四捨五入到整數
    percentile: float | None
    peers: int
    sample_ok: bool
    # 網站的相對路徑：點進去就是算出這個數字的那幾篇
    evidence_url: str
    # 沒有值時的原因。頁面用它說清楚是哪一種「沒有」，而不是一律寫樣本不足：
    # 「no_committee_data」＝委員會職掌：有分類過的報導、但沒有他這個會期的委員會資料；委員會出席率：
    #   名冊上沒有他這個會期的委員會；
    # 「no_caucus」＝黨團一致率與跨黨投票：沒有參加黨團；
    # 「rejudging」＝追問率：換了判斷器，他還有要求是舊的判斷器判的，重判完之前不給；
    # 「few_speeches」＝提案與質詢一致率：質詢的基礎文章不到 min_sample 篇
    reason: str = ""
    # 只有提案與質詢一致率有：質詢的基礎文章數（卡片說明的「提案 n 件、質詢 speech_n 篇」）。其他指標是 null
    speech_n: int | None = None


class BlockOut(Schema):
    key: str
    title: str
    indicators: list[IndicatorOut]


class TopicShareOut(Schema):
    key: str
    label: str
    count: int
    # 篇數 ÷ 基礎文章數 × 100（0～100）；基礎文章是 0 篇時是 0
    share: float
    # 網站的相對路徑：點進去就是這個領域的那幾篇，篇數等於 count
    evidence_url: str


class ClassifierOut(Schema):
    # 模型＋提示詞版本（「qwen3:14b#topic-v1」）
    name: str
    # 這個來源人工標註集上的主領域準確率，0～1（跟 TopicEvaluation 存的一樣）
    accuracy: float
    labeled: int
    evaluated_at: datetime


class TopicsBlockOut(BlockOut):
    """議題分布：只有那個來源有通過的評估時才出現。"""

    # 12 個領域都列（篇數 0 的也列），依篇數由多到少、同數照 topics.TOPICS 的順序
    distribution: list[TopicShareOut]
    classifier: ClassifierOut


class ArticleRefOut(Schema):
    slug: str
    title: str
    date: date_type


class FollowupAskOut(Schema):
    # 提出要求的那篇
    article: ArticleRefOut
    request: str
    # 期限原文
    deadline: str
    # 程式換算出來的到期日（換不出來的不在清單裡，只算進 unparsed）
    due_date: date_type
    # rejudging（待重判）：換了判斷器，這一項還是舊的判斷器判的，等每晚的判斷重判
    state: Literal["pending", "watching", "followed", "not_followed", "rejudging"]
    # 已追問時是追問的那篇，其餘是 null
    followed_by: ArticleRefOut | None
    # 已追問時是模型的引用（已通過落地檢查：在 followed_by 的逐字稿裡），其餘是空字串
    quote: str


class FollowupBlockOut(BlockOut):
    """追問：永遠出現（清單不靠模型）。判斷器沒通過時 indicators 是空的、asks 只有 pending。

    他有待重判的要求時，追問率照樣給一項，但 value 是 null、reason 是「rejudging」。
    """

    asks: list[FollowupAskOut]
    # 期限寫法無法換算的要求數
    unparsed: int
    # 上線的判斷器；null 是沒有通過評估的判斷器
    judge: ClassifierOut | None


class ProfileOut(Schema):
    person: PersonRefOut
    source: str
    session: SessionOut
    # 同來源、他有統計的所有會期，新的在前
    sessions: list[SessionOut]
    computed_at: datetime
    min_sample: int
    # 議題分布的區塊多了 distribution 與 classifier；追問的區塊多了 asks、unparsed 與 judge；
    # 其他區塊沒有這些欄位
    blocks: list[TopicsBlockOut | FollowupBlockOut | BlockOut]


RecordKindParam = Literal[chamber.KIND_KEYS]


class AreaOut(Schema):
    key: str
    label: str


class RecordOut(Schema):
    """院內紀錄清單的一筆：一場會議、一件議案或一次記名表決。用不到的欄位是預設值。"""

    # 會議代碼、議案編號或表決代碼
    id: str
    date: date_type | None
    # 會議名稱、議案名稱或表決議題
    title: str
    # 議事網的官方頁面（議案是議案頁、會議是會議頁、表決是那場院會的會議頁）；沒有就空字串
    url: str
    meeting_code: str = ""
    # 會議：他有沒有出席
    attended: bool | None = None
    # 議案：議案狀態與主提案人
    status: str = ""
    proposers: list[str] = []
    # 表決：他的票（贊成／反對／棄權；沒投是 null）與他黨團的多數（並列或沒有黨團是 null）
    vote: str | None = None
    caucus_majority: str | None = None
    # 主提案清單（kind=proposed）、議案分類通過評估時：這件議案的領域；沒分過類（或不是這一類）是 null。
    # 標了領域的筆數就是提案與質詢一致率的 n
    topic: AreaOut | None = None


class RecordListOut(Schema):
    person: PersonRefOut
    session: SessionOut
    kind: str
    # 這一類的名稱（「院會」「主提案」…）與它對應的指標 key
    label: str
    indicator: str
    # 他在這個會期的黨團；空字串＝沒有參加黨團
    caucus: str
    # 等於指標的 n（出席率、投票出席率、一致率）或值（提案、連署、三讀、跨黨投票）
    count: int
    items: list[RecordOut]
    # 主提案清單標領域用的議案分類器（kind=proposed、而且有通過的評估時）；其他是 null
    bill_classifier: ClassifierOut | None = None


class CaucusPairOut(Schema):
    """兩個黨團：都有立場的表決幾次，其中立場相同、一贊成一反對各幾次。"""
    a: str
    b: str
    both: int
    same: int
    opposed: int
    # same ÷ both；沒有共同參與的表決是 null
    percent: float | None


class CaucusResponseOut(Schema):
    """另一個黨團對這些提案的立場（沒有投票是 absent，沒有過半數的投法是 split）。"""
    caucus: str
    yes: int
    no: int
    abstain: int
    absent: int
    split: int


class CaucusProposalsOut(Schema):
    caucus: str
    # 這個黨團單獨提的；聯合提案不算
    total: int
    responses: list[CaucusResponseOut]


class CaucusVotesOut(Schema):
    term: int
    session: int | None
    sessions: list[int]
    first: date_type | None
    last: date_type | None
    votes: int
    # 沒有逐人紀錄或日期、沒有算進來的表決
    skipped: int
    caucuses: list[str]
    pairs: list[CaucusPairOut]
    proposals: list[CaucusProposalsOut]
    joint: int
    unattributed: int


class CaucusVoteItemOut(Schema):
    id: str
    date: date_type
    title: str
    url: str
    meeting_code: str
    stances: dict[str, str]
    tally: dict[str, int]
    proposers: list[str]


class CaucusVoteItemsOut(Schema):
    count: int
    page: int
    pages: int
    caucuses: list[str]
    items: list[CaucusVoteItemOut]


class NegotiatedLawOut(Schema):
    law: str
    # 併案審查的其他草案名稱
    drafts: list[str]
    negotiations: int
    # 接得上這部法的記名表決
    votes: int
    first: date_type | None
    last: date_type | None
    stages: list[str]


class NegotiationsOut(Schema):
    term: int
    negotiations: int
    # 預算、人事、決議案等，沒有法律名稱的場次
    without_law: int
    votes: int
    votes_linked: int
    laws: list[NegotiatedLawOut]


class SpeakerCountOut(Schema):
    caucus: str
    count: int


class SpeakersOut(Schema):
    caucuses: list[SpeakerCountOut]
    # 以主席身分主持的發言；官員等不屬於黨團的人
    chair: int
    others: int


class TimelineEventOut(Schema):
    """協商（unit、speakers）或一場院會（stages、votes）。"""
    kind: Literal["negotiation", "plenary"]
    code: str
    first: date_type | None
    last: date_type | None
    url: str
    unit: str = ""
    # null＝公報還沒有逐字紀錄
    speakers: SpeakersOut | None = None
    stages: list[str] = []
    votes: list[CaucusVoteItemOut] = []


class LawTimelineOut(Schema):
    term: int
    law: str
    drafts: list[str]
    caucuses: list[str]
    votes: int
    pairs: list[CaucusPairOut]
    events: list[TimelineEventOut]


class NegotiationSpeechOut(Schema):
    order: int
    speaker: str
    role: str
    # 空字串＝不是黨團成員（官員等）
    caucus: str
    text: str


class NegotiationTranscriptOut(Schema):
    code: str
    date: date_type | None
    unit: str
    topic: str
    laws: list[str]
    url: str
    caucuses: list[str]
    count: int
    page: int
    pages: int
    speeches: list[NegotiationSpeechOut]


class PartyOut(Schema):
    name: str
    count: int
    latest_date: date_type | None


class PartyListOut(Schema):
    items: list[PartyOut]


class SpeakerListOut(Schema):
    items: list[SpeakerOut]


class HealthOut(Schema):
    ok: bool
    articles: int
    latest_date: date_type | None


def _card(article: Article) -> dict:
    cover = article.cover
    return {
        "slug": article.slug,
        "ivod_id": article.ivod_id,
        "source": article.source,
        "party": article.party,
        "title": article.title,
        "speaker": article.speaker,
        "meeting": article.meeting,
        "date": article.date,
        "duration_seconds": article.duration_seconds,
        "ivod_url": article.ivod_url,
        "teaser": article.teaser,
        # 相對路徑，由前端接上自己的 API base。回絕對網址要猜對外主機名，
        # 在反向代理後面很容易猜錯。
        "cover_image_url": cover.image.url if cover and cover.image else None,
        "slide_count": article.slides.count(),
    }


@api.get("/health", response=HealthOut)
def health(request) -> dict:
    """articles 是所有已完成的文章（含手動加的 YouTube 影片）；latest_date 只看議會的文章。

    latest_date 是外部監控夜間匯入有沒有停擺的訊號（GPU 睡著、結構改了、重試次數用完）。影片是手動加的，
    日期可以是今天（抓不到日期時的預設）或 --date 打的任何一天；算進去的話，加一支影片就讓停擺的匯入
    看起來是新的，--date 打成未來的日期則讓這個訊號永遠失靈。
    """
    ready = Article.objects.filter(status=ArticleStatus.READY)
    return {
        "ok": True,
        "articles": ready.count(),
        "latest_date": ready.filter(source__in=COUNCIL_SOURCES).aggregate(latest=Max("date"))["latest"],
    }


@api.get("/articles", response=ArticleListOut)
def list_articles(request, date: date_type | None = None, speaker: str | None = None,
                  q: str | None = None, source: SourceParam | None = None,
                  party: str | None = None, session: int | None = None,
                  solo: bool = False, has_brief: bool = False, topic: TopicParam | None = None,
                  page: int = Query(1, ge=1, le=_MAX_PAGE),
                  page_size: int = 20) -> dict:
    """只回已完成的文章——處理中或失敗的是內部狀態，不是新聞。

    date 宣告成日期型別而不是字串：前端會把訪客網址上的 ?date= 原樣轉手
    過來，字串會被直接丟進 filter() 而讓任何爬蟲或打錯的連結變成 500。
    交給 ninja 驗證就會回 422。

    session、solo、has_brief、topic 是人物側寫的證據篩選：側寫上每個數字的 evidence_url
    帶的就是這幾個條件，查出來的篇數必須等於那個數字的 n（profiles 用同一套定義）。
    solo、has_brief 是 false 時不篩——「只要聯合質詢」沒有人要。topic 只認各來源通過評估的
    那個分類器分出來的領域（見 _topic_q）。

    省略 source 時只回議會的來源；YouTube 影片要明確給 source=youtube 才看得到（見 _scope），
    而且影片依加進來的時間排（新加的在最前面），不依它自己的上傳日期——否則兩年前上傳的影片
    加進來之後會埋在最後幾頁。
    """
    # page 由 Query 擋住（超過 int64 的 OFFSET 會讓 SQLite 直接 500），
    # page_size 則夾住就好——一個看起來合理的 ?page_size=100 不值得回錯誤。
    page_size = max(1, min(page_size, _MAX_PAGE_SIZE))

    queryset = _scope(Article.objects.filter(status=ArticleStatus.READY), source)
    queryset = queryset.prefetch_related("slides")
    if source == ArticleSource.YOUTUBE:
        queryset = queryset.order_by("-published_at", "-id")
    if date:
        queryset = queryset.filter(date=date)
    if speaker:
        queryset = queryset.filter(_speaker_q(speaker))
    if party:
        queryset = queryset.filter(_joined_q("party", party))
    if session is not None:
        queryset = queryset.filter(session_id=session)
    if solo:
        # 講者欄位沒有「、」。搭配 speaker 時就只剩「講者完全等於這個名字」
        queryset = queryset.exclude(speaker__contains=_SEP)
    if has_brief:
        queryset = queryset.filter(brief__isnull=False)
    if topic:
        queryset = queryset.filter(_topic_q(topic))
    if q:
        queryset = queryset.filter(
            Q(title__icontains=q)
            | Q(slides__title__icontains=q)
            | Q(slides__detail__icontains=q)
        ).distinct()

    count = queryset.count()
    start = (page - 1) * page_size
    items = [_card(a) for a in queryset[start:start + page_size]]
    return {
        "count": count,
        "page": page,
        "page_size": page_size,
        "pages": max(1, -(-count // page_size)),
        "items": items,
    }


@api.get("/articles/{slug}", response=ArticleDetailOut)
def article_detail(request, slug: str) -> dict:
    """一篇文章。多人影片（有說話者清單的）在這裡把文字裡的 [[Sn]] 換成名字：

    資料庫裡存的永遠是 [[Sn]]，名字只在讀取時換——操作者用 label_video 取名、併人之後不必重跑 GPU。
    議會的文章與單人影片沒有說話者清單，文字原封不動（逐位元組跟以前一樣），只多了中性的預設值
    （speakers: []、diarization: null、每頁 points: []）。
    """
    article = get_object_or_404(
        Article.objects.prefetch_related("slides"), slug=slug, status=ArticleStatus.READY)
    data = _card(article)
    roster = article.structured_speakers

    def shown(text: str) -> str:
        return render_placeholders(text, roster) if roster else text

    data.update({
        "source_note": article.source_note,
        "transcript_text": shown(article.transcript_text),
        "brief": article.brief,
        "speakers": speaker_views(roster),
        "diarization": diarization_view(article.diarization) if roster else None,
        "slides": [{
            "index": s.index,
            "title": s.title,
            "bullets": [shown(b) for b in s.bullets or []],
            "detail": shown(s.detail),
            "timestamp": s.timestamp,
            "image_url": s.image.url if s.image else None,
            "points": point_views(s.points, roster) if roster else [],
        } for s in article.slides.all()],
    })
    return data


def _scope(queryset, source: str | None):
    """來源的範圍：給了 source 就是那一個；省略就**只有議會**的來源。

    首頁、發言者下拉選單、議員頁一行都不用改，YouTube 影片也不會混進議會的清單、人數與政黨；
    影片要用 source=youtube 明確要。用白名單（COUNCIL_SOURCES），不是「排除 youtube」，
    下次再加一個非議會的來源時不會又漏掉。
    """
    if source:
        return queryset.filter(source=source)
    return queryset.filter(source__in=COUNCIL_SOURCES)


# 聯合質詢的文章講者是「甲、乙、丙」（見 tccc_source.SPEAKER_SEPARATOR）。
# 查某一位時要能命中這種文章，但不能用 contains——「王立」會誤中「王立任」。
_SEP = "、"


def _joined_q(field: str, value: str) -> Q:
    """欄位是「甲、乙、丙」時，查其中一個要能命中，但不能用 contains（「王立」會誤中「王立任」）。"""
    return (Q(**{field: value})
            | Q(**{f"{field}__startswith": value + _SEP})
            | Q(**{f"{field}__contains": _SEP + value + _SEP})
            | Q(**{f"{field}__endswith": _SEP + value}))


def _speaker_q(name: str) -> Q:
    return _joined_q("speaker", name)


def _topic_q(code: str) -> Q:
    """主領域是 code（any：任何一個領域），而且是**該文章來源**通過評估的分類器分出來的。

    跟 profiles 算分布用的是同一個上線條件：換了模型之後新分的 Topic 版本對不上，在側寫上
    不算，在證據清單上也不能出現。沒有任何來源通過評估時什麼都不給——沒驗過的分類不是證據。
    """
    gates = topics.passing_classifiers()
    if not gates:
        return Q(pk__in=[])
    areas = topics.TOPIC_KEYS if code == topics.ANY_TOPIC else (code,)
    by_source = Q()
    for source, classifier in gates.items():
        by_source |= Q(source=source, topic__classifier=classifier)
    return by_source & Q(topic__primary__in=areas)


@api.get("/speakers", response=SpeakerListOut)
def speakers(request, source: SourceParam | None = None) -> dict:
    queryset = _scope(Article.objects.filter(status=ArticleStatus.READY), source)
    # 在 Python 裡彙總：聯合質詢的「甲、乙、丙」要拆成三個人各算一篇
    stats: dict[tuple[str, str], dict] = {}
    for speaker, article_source, day in queryset.values_list("speaker", "source", "date"):
        for name in filter(None, (n.strip() for n in speaker.split(_SEP))):
            entry = stats.setdefault((name, article_source),
                                     {"name": name, "source": article_source,
                                      "count": 0, "latest_date": day})
            entry["count"] += 1
            if day > entry["latest_date"]:
                entry["latest_date"] = day
    items = sorted(stats.values(), key=lambda e: (e["latest_date"], e["count"]), reverse=True)
    # 一次讀完任期：現任的那段給政黨與選區（沒有就留空）；最新的那段給 person_id
    current: dict[tuple[str, str], Membership] = {}
    latest: dict[tuple[str, str], Membership] = {}
    for m in Membership.objects.order_by("id"):
        key = (m.name, m.source)
        if m.end_date is None:
            current[key] = m
        held = latest.get(key)
        if held is None or (m.start_date or date_type.min) >= (held.start_date or date_type.min):
            latest[key] = m
    for item in items:
        key = (item["name"], item["source"])
        m = current.get(key)
        item["party"] = m.party if m else ""
        item["district"] = m.district if m else ""
        item["person_id"] = latest[key].person_id if key in latest else None
    return {"items": items}


# --- 人物側寫 ---


def _recency(session: Session, span: tuple[date_type, date_type] | None = None) -> tuple:
    """會期的新舊：看資料涵蓋到哪一天。

    span 是還沒有文章的會期（只有院內紀錄）的紀錄期間：Session 的起訖只看文章，這種會期是空的，
    不補的話剛開議的會期會排在所有舊會期後面。
    """
    first, last = span or (None, None)
    return (session.end_date or last or date_type.min, session.start_date or first or date_type.min,
            session.id)


def _session_out(session: Session) -> dict:
    return {"id": session.id, "source": session.source, "term": session.term, "name": session.name,
            "start_date": session.start_date, "end_date": session.end_date}


def _evidence_url(name: str, session: Session, indicator: profiles.Indicator) -> str:
    """發言者頁的相對路徑，帶上算出這個數字的篩選條件。

    具體度只算單獨發言而且有摘要卡的文章，所以多帶 solo 與 brief（網站轉成
    /api/articles 的 solo、has_brief）。議題分布的指標再多帶 topic=any：n 只算有通過版本
    分類的那幾篇，還沒分類的不能混進來。名字整個 URL 編碼：原住民族名有「．」。

    委員會職掌的 n 用同一個網址：委員會資料是一個人一個會期一份，所以 n 不是等於這些基礎
    文章的篇數、就是 0（那個會期沒有他的委員會資料，值是 null、頁面顯示樣本不足）。
    """
    url = _speaker_url(name, session)
    if indicator.block == profiles.FOLLOWUP_BLOCK:
        # 追問率的證據就是側寫裡的清單：哪幾項追了、哪幾項沒追
        return url + "#followups"
    if indicator.block in (profiles.SPECIFICITY, profiles.TOPIC_BLOCK):
        url += "&solo=1&brief=1"
    if indicator.block == profiles.TOPIC_BLOCK:
        url += f"&topic={topics.ANY_TOPIC}"
    return url


def _speaker_url(name: str, session: Session) -> str:
    return f"/speaker/{quote(name, safe='')}?source={session.source}&session={session.id}"


def _indicator_out(stat: ProfileStat | None, indicator: profiles.Indicator, name: str,
                   session: Session) -> dict:
    value = stat.value if stat else None
    n = stat.n if stat else 0
    if value is not None and indicator.integer:
        value = int(value)
    return {
        "key": indicator.key,
        "label": indicator.label,
        "unit": indicator.unit,
        "value": value,
        "n": n,
        "n_unit": indicator.n_unit,
        # 原樣給，不在這裡先取到小數一位：頁面還要再四捨五入到整數，兩次捨入會讓
        # 64.46 變成 64.5 再變成 65，跟公式算出來的 64 對不上
        "percentile": stat.percentile if stat else None,
        "peers": stat.peers if stat else 0,
        "sample_ok": indicator.sample_ok(n),
        "evidence_url": _evidence_url(name, session, indicator),
    }


@api.get("/people/{person_id}/profile", response=ProfileOut)
def person_profile(request, person_id: int, source: SourceParam | None = None,
                   session: int | None = None) -> dict:
    """一個人在一個會期的側寫：投入量與具體度，每項各自跟同儕比，不加總、不排名。

    議題分布只在那個來源有通過的評估、而且側寫已經用它算過時才多一個區塊（見 _topics_block）：
    沒驗過的分類不是事實，連「0 篇」都不該給。立法院同步過院內紀錄的會期再多一個 chamber 區塊
    （見 _chamber_block）。追問區塊永遠在最後（見 _followup_block）：清單不靠模型，比率與要靠
    判斷的狀態才要等判斷器通過。

    source 省略時用他最近一個有統計的會期的來源；session 省略時用這個來源裡他有發言的
    最近一個會期，都沒有發言就用有統計的最近一個。指定了 session 而省略 source，
    就用那個會期的來源。人不存在、在這個來源沒有任何統計、或指定的會期沒有他的
    統計：404。
    """
    person = get_object_or_404(Person, pk=person_id)
    stats = list(ProfileStat.objects.filter(person=person).select_related("session"))
    by_session = {stat.session_id: stat.session for stat in stats}
    spans = chamber.record_spans(by_session.values())
    ordered = sorted(by_session.values(), key=lambda s: _recency(s, spans.get(s.id)), reverse=True)

    chosen = None
    if session is not None:
        chosen = by_session.get(session)
        if chosen is None or (source and chosen.source != source):
            raise Http404("這個會期沒有他的統計")
        source = chosen.source
    if source is None:
        if not ordered:
            raise Http404("這個人還沒有任何統計")
        source = ordered[0].source
    in_source = [s for s in ordered if s.source == source]
    if not in_source:
        raise Http404("這個人在這個來源沒有任何統計")
    if chosen is None:
        spoke = {stat.session_id for stat in stats
                 if stat.indicator == profiles.SPEECHES.key and (stat.value or 0) > 0}
        chosen = next((s for s in in_source if s.id in spoke), in_source[0])

    mine = {stat.indicator: stat for stat in stats if stat.session_id == chosen.id}
    name = profiles.name_in_session(person, chosen)
    # 只給算過的區塊：只有院內紀錄、還沒有任何文章的會期（例如剛開議的），投入量不是 0，是沒有資料
    blocks = [{"key": key, "title": title,
               "indicators": [_indicator_out(mine.get(i.key), i, name, chosen) for i in indicators]}
              for key, title, indicators in profiles.blocks_for(source)
              if any(i.key in mine for i in indicators)]
    evaluation = topics.passing_evaluations().get(source)
    if evaluation is not None and _topics_current(mine, evaluation.classifier):
        blocks.append(_topics_block(mine, evaluation, name, chosen))
    if any(key in mine for key in chamber.INDICATOR_KEYS):
        blocks.append(_chamber_block(person, mine, chosen))
    blocks.append(_followup_block(mine, name, chosen))
    return {
        "person": {"id": person.id, "name": person.name},
        "source": source,
        "session": _session_out(chosen),
        "sessions": [_session_out(s) for s in in_source],
        "computed_at": timezone.localtime(max(stat.computed_at for stat in mine.values())),
        "min_sample": profiles.MIN_SAMPLE,
        "blocks": blocks,
    }


def _topics_current(mine: dict[str, ProfileStat], classifier: str) -> bool:
    """這個會期有議題列，而且全都是現在上線的分類器算的。"""
    topic_rows = [stat for stat in mine.values()
                  if stat.classifier and profiles.is_topic_stat(stat.indicator)]
    return bool(topic_rows) and all(stat.classifier == classifier for stat in topic_rows)


def _topics_block(mine: dict[str, ProfileStat], evaluation: TopicEvaluation, name: str,
                  session: Session) -> dict:
    """議題分布區塊。呼叫端已確認：這個來源有通過的評估，而且側寫算過分布。

    兩個條件都要：評估剛通過、還沒重算側寫的空窗裡沒有分布列，給一排 0 篇會被讀成「他什麼都
    沒問」。分布與指標的數字都是 compute_profiles 用通過版本的分類器算的。
    """
    distribution = []
    for area in topics.TOPICS:
        stat = mine.get(profiles.topic_stat_key(area.key))
        count = int(stat.value or 0) if stat else 0
        base = stat.n if stat else 0
        distribution.append({
            "key": area.key, "label": area.label, "count": count,
            "share": count / base * 100 if base else 0.0,
            "evidence_url": f"{_speaker_url(name, session)}&solo=1&brief=1&topic={area.key}",
        })
    # sort 是穩定的：同篇數的保持 topics.TOPICS 的順序
    distribution.sort(key=lambda row: -row["count"])
    return {
        "key": profiles.TOPIC_BLOCK,
        "title": profiles.BLOCK_TITLES[profiles.TOPIC_BLOCK],
        "indicators": [_with_reason(_indicator_out(mine.get(i.key), i, name, session), mine)
                       for i in profiles.topic_indicators_for(session.source)],
        "distribution": distribution,
        "classifier": _classifier_out(evaluation),
    }


def _followup_block(mine: dict[str, ProfileStat], name: str, session: Session) -> dict:
    """追問區塊。清單不靠模型的部分永遠給；比率與要靠判斷的狀態只在判斷器通過評估時才給。

    追問率還要是現在上線的判斷器算的（ProfileStat.classifier）：評估剛換版本、側寫還沒重算的
    空窗裡，不把舊版本的數字掛上新版本的名字。

    他有待重判的要求（舊的判斷器判的）時不給值，reason 寫「rejudging」：只用新的判斷器判完的
    那幾項算，舊版本找到的追問都不在分子裡，比率會掉到 0%。這裡看的是當下的清單，不靠側寫
    重算過沒有——換判斷器之後到重算之前的空窗也擋得住。
    """
    evaluation = followups.passing_evaluation()
    judge = evaluation.classifier if evaluation else None
    stat = mine.get(profiles.FOLLOWUP_RATE.key)
    asks, unparsed = followups.profile_asks(name, session, judge, timezone.localdate())
    indicators = []
    if judge is not None and any(a["state"] == followups.FollowUpState.REJUDGING for a in asks):
        withheld = _indicator_out(None, profiles.FOLLOWUP_RATE, name, session)
        withheld["reason"] = "rejudging"
        indicators.append(withheld)
    elif judge is not None and stat is not None and stat.classifier == judge:
        indicators.append(_indicator_out(stat, profiles.FOLLOWUP_RATE, name, session))
    return {
        "key": profiles.FOLLOWUP_BLOCK,
        "title": profiles.BLOCK_TITLES[profiles.FOLLOWUP_BLOCK],
        "indicators": indicators,
        "asks": asks,
        "unparsed": unparsed,
        "judge": None if evaluation is None else _classifier_out(evaluation),
    }


def _classifier_out(evaluation: TopicEvaluation | FollowUpEvaluation | BillTopicEvaluation) -> dict:
    return {"name": evaluation.classifier, "accuracy": evaluation.accuracy,
            "labeled": evaluation.labeled, "evaluated_at": timezone.localtime(evaluation.ran_at)}


@api.get("/parties", response=PartyListOut)
def parties(request, source: SourceParam | None = None) -> dict:
    """READY 文章的政黨彙總（聯合質詢的多黨各算一篇），給篩選器用。省略 source 時只算議會（見 _scope）。"""
    queryset = _scope(Article.objects.filter(status=ArticleStatus.READY).exclude(party=""), source)
    stats: dict[str, dict] = {}
    for party, day in queryset.values_list("party", "date"):
        for name in filter(None, (n.strip() for n in party.split(_SEP))):
            entry = stats.setdefault(name, {"name": name, "count": 0, "latest_date": day})
            entry["count"] += 1
            if day > entry["latest_date"]:
                entry["latest_date"] = day
    return {"items": sorted(stats.values(), key=lambda e: e["count"], reverse=True)}


def _with_reason(out: dict, mine: dict[str, ProfileStat]) -> dict:
    """委員會職掌沒有值、但他其實有分類過的報導：原因是沒有委員會資料，不是樣本不足。"""
    focus = mine.get("topic_focus")
    if out["key"] == "committee_alignment" and out["n"] == 0 and focus is not None and focus.n > 0:
        out["reason"] = "no_committee_data"
    return out


# --- 院內紀錄（立法院的出席、提案、表決） ---


def _chamber_block(person: Person, mine: dict[str, ProfileStat], session: Session) -> dict:
    """院內紀錄區塊。呼叫端已確認：這個會期有他的院內紀錄指標（同步過紀錄、而且重算過）。

    證據網址是網站的紀錄清單頁（/records/…），不是發言者頁。沒有參加黨團的人，一致率與跨黨投票的
    reason 是 no_caucus：compute 把他的跨黨投票數存成 null（有黨團、從不跨黨的人是 0）。委員會出席率
    n 是 0、而且名冊上沒有他這個會期的委員會（中途離職的人常常沒有）：reason 是 no_committee_data。
    提案組的最後多一張提案與質詢一致率，只在兩道門檻都過時出現（見 _alignment_out）。
    """
    defections = mine.get(chamber.CAUCUS_DEFECTIONS.key)
    no_caucus = defections is not None and defections.value is None
    indicators = []
    for indicator in chamber.INDICATORS:
        out = _indicator_out(mine.get(indicator.key), indicator, person.name, session)
        out["evidence_url"] = chamber.evidence_url(person.id, session.id, indicator.key)
        if no_caucus and indicator.key in chamber.CAUCUS_KEYS:
            out["reason"] = chamber.NO_CAUCUS
        if (indicator is chamber.COMMITTEE_ATTENDANCE and out["n"] == 0
                and not chamber.has_committee_data(person.id, session)):
            out["reason"] = chamber.NO_COMMITTEE_DATA
        indicators.append(out)
        if indicator is chamber.BILLS_PASSED:
            # 提案組（主提案、連署、三讀）的最後一張
            alignment = _alignment_out(person, mine, session)
            if alignment is not None:
                indicators.append(alignment)
    return {"key": chamber.CHAMBER, "title": chamber.TITLE, "indicators": indicators}


def _alignment_out(person: Person, mine: dict[str, ProfileStat], session: Session) -> dict | None:
    """提案與質詢一致率的卡片。兩道門檻（議案分類、立法院的議題分類）都過，而且這一列是現在上線的
    兩個分類器算的（ProfileStat.classifier），才給；否則整張卡不出現。

    評估剛換版本、側寫還沒重算的空窗裡，不把舊版本的數字掛上新版本的名字（同議題分布）。
    質詢的篇數（speech_n）是同一次重算的議題分布的 n：一致率比的就是那一份分布。不到 min_sample 篇
    時沒有值，reason 是 few_speeches。
    """
    live = bill_topics.live_alignment_classifiers()
    stat = mine.get(chamber.PROPOSAL_ALIGNMENT.key)
    if live is None or stat is None or stat.classifier != bill_topics.alignment_stamp(*live):
        return None
    out = _indicator_out(stat, chamber.PROPOSAL_ALIGNMENT, person.name, session)
    out["evidence_url"] = chamber.evidence_url(person.id, session.id, chamber.PROPOSAL_ALIGNMENT.key)
    focus = mine.get(profiles.TOPIC_FOCUS.key)
    out["speech_n"] = focus.n if focus else 0
    if out["speech_n"] < profiles.MIN_SAMPLE:
        out["reason"] = chamber.FEW_SPEECHES
    return out


@api.get("/people/{person_id}/records", response=RecordListOut)
def person_records(request, person_id: int, session: int, kind: RecordKindParam) -> dict:
    """院內紀錄的證據清單：一個人、一個會期、一類紀錄（院會、委員會會議、主提案、連署、三讀、
    記名表決、黨團有多數的表決、跨黨投票），每筆附官方連結。

    筆數等於側寫上對應指標的 n（出席率、投票出席率、一致率）或值（提案、連署、三讀、跨黨投票）：
    兩邊用同一個 chamber.SessionRecords 算。人或會期不存在、不是立法院的會期、或這個會期沒有他的
    院內紀錄：404。

    主提案（kind=proposed）在議案分類通過評估時，每件標出領域（topic；只認通過的那個版本分的），
    並附上那個分類器（bill_classifier）：提案與質詢一致率的證據就是這份清單，標了領域的筆數是它的 n。
    """
    person = get_object_or_404(Person, pk=person_id)
    chosen = get_object_or_404(Session, pk=session, source="ly")
    if not ProfileStat.objects.filter(person=person, session=chosen,
                                      indicator__in=chamber.INDICATOR_KEYS).exists():
        raise Http404("這個會期沒有他的院內紀錄")
    records = chamber.SessionRecords(chosen, chamber.Legislators.load())
    evaluation = bill_topics.passing_evaluation() if kind == "proposed" else None
    areas = records.bill_areas(evaluation.classifier) if evaluation is not None else None
    items = records.evidence(person.id, kind, areas)
    spec = chamber.KIND_BY_KEY[kind]
    return {
        "person": {"id": person.id, "name": person.name},
        "session": _session_out(chosen),
        "kind": kind,
        "label": spec.label,
        "indicator": spec.indicator,
        "caucus": records.caucus_name(person.id),
        "count": len(items),
        "items": items,
        "bill_classifier": _classifier_out(evaluation) if evaluation is not None else None,
    }


# --- 黨團表決關係 ---


def _caucus_votes(session: int | None) -> caucuses.CaucusVotes:
    data = caucuses.load()
    if data is None or (session is not None and session not in data.sessions):
        raise Http404("沒有這個會期的記名表決")
    return data


@api.get("/caucus-votes", response=CaucusVotesOut)
def caucus_votes(request, session: int | None = None) -> dict:
    """黨團表決關係：最新一屆（或其中一個會期，session 是第幾會期）的記名表決裡，各黨團兩兩立場相同的
    比例，與各黨團單獨提的案子其他黨團怎麼投。算法見 caucuses；還沒有同步過表決是 404。"""
    return _caucus_votes(session).summary(session)


@api.get("/caucus-votes/items", response=CaucusVoteItemsOut)
def caucus_vote_items(request, session: int | None = None, a: str = "", b: str = "",
                      relation: CaucusRelationParam | None = None, proposer: str = "",
                      stance: CaucusStanceParam | None = None,
                      page: int = Query(1, ge=1, le=_MAX_PAGE)) -> dict:
    """上面每個數字的證據清單，新的在前。筆數等於 pairs 的 both／same／opposed（a、b、relation），或
    proposals 的 total（proposer）與各立場的次數（proposer、b、stance）。不認得的黨團是 404。"""
    data = _caucus_votes(session)
    if any(name and name not in data.caucuses for name in (a, b, proposer)):
        raise Http404("沒有這個黨團")
    return data.items(session, a, b, relation, proposer, stance, page)


# --- 黨團協商時間軸 ---


def _or_404(data: dict | None, message: str) -> dict:
    if data is None:
        raise Http404(message)
    return data


@api.get("/negotiations", response=NegotiationsOut)
def negotiated_laws(request) -> dict:
    """最新一屆協商過的每一部法，最近有動靜的在前。還沒有同步過協商是 404。"""
    return _or_404(negotiations.index(), "還沒有黨團協商的資料")


@api.get("/negotiations/law", response=LawTimelineOut)
def law_timeline(request, name: str) -> dict:
    """一部法的時間軸：協商、院會處理與記名表決，舊的在前。"""
    return _or_404(negotiations.timeline(name), "這部法沒有黨團協商的紀錄")


@api.get("/negotiations/meeting", response=NegotiationTranscriptOut)
def negotiation_transcript(request, code: str, caucus: str = "",
                           page: int = Query(1, ge=1, le=_MAX_PAGE)) -> dict:
    """一場協商的公報逐字紀錄，一頁 100 段；caucus 只看那個黨團的委員。"""
    return _or_404(negotiations.transcript(code, caucus, page), "沒有這場協商")
