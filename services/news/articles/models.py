"""資料模型：一段質詢發言 = 一篇文章。"""
from __future__ import annotations

from django.db import models

from .speakers import has_structured_speakers, render_placeholders

TEASER_LENGTH = 120


class ArticleStatus(models.TextChoices):
    PENDING = "pending", "等待處理"
    PROCESSING = "processing", "處理中"
    READY = "ready", "已完成"
    FAILED = "failed", "失敗"


class ArticleSource(models.TextChoices):
    LY = "ly", "立法院"
    TCCC = "tccc", "臺中市議會"
    NTPC = "ntpc", "新北市議會"
    # 使用者手動加入的影片（add_video）：不是議會，沒有名冊、會期、側寫
    YOUTUBE = "youtube", "YouTube"


# 議會的來源：人物側寫、議題分類、追問、會期、人物名單都只認這幾個。
# 用白名單而不是「排除 youtube」：下次再加一個非議會的來源時，不會又漏掉一處。
COUNCIL_SOURCES = (ArticleSource.LY, ArticleSource.TCCC, ArticleSource.NTPC)
COUNCIL_CHOICES = [(source.value, source.label) for source in COUNCIL_SOURCES]


class Person(models.Model):
    """一個真人。同一個人先當議員、後當立委、再回議會，是同一個 Person 底下的
    多筆 Membership。認人只靠姓名與別名，同名多人時標 needs_review 交給人。"""

    name = models.CharField(max_length=100, db_index=True)
    # 其他寫法（「楊啟邦」對「楊啓邦」），同步認人時一併比對
    aliases = models.JSONField(default=list, blank=True)
    note = models.TextField(blank=True)
    needs_review = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class Membership(models.Model):
    """一段任期：哪個議會、哪個黨、哪個選區、從何時到何時。

    文章存的是「當時」的政黨，所以換黨要開新的一段而不是改舊的。
    start_date 為空視為無限早、end_date 為空視為現任。
    """

    person = models.ForeignKey(Person, related_name="memberships", on_delete=models.CASCADE)
    source = models.CharField(max_length=16, choices=COUNCIL_CHOICES, db_index=True)
    # 來源給的編號：立法院是歷屆立法委員編號（跨屆穩定）、臺中是官網的 cno、
    # 新北是官網的 C（跨屆穩定）
    external_id = models.CharField(max_length=64, blank=True, db_index=True)
    # 來源上的寫法，可能與 Person.name 不同
    name = models.CharField(max_length=100, db_index=True)
    party = models.CharField(max_length=100, blank=True)
    district = models.CharField(max_length=100, blank=True)
    term = models.CharField(max_length=32, blank=True)
    photo_url = models.URLField(max_length=500, blank=True)
    # 議長／副議長／空。新北的議長、副議長只主持不質詢，影音系統卻把他們列進
    # 每一段的發言議員，要靠這欄把他們拿掉。其他來源留空。
    role = models.CharField(max_length=32, blank=True)
    # 黨團（國民黨團／民進黨團／無黨團結聯盟／空）。跟政黨不一定相同——新北有 4 人
    # 政黨與黨團不同。文章標的是政黨；黨團只用來判斷「黨團時段」裡誰不屬於該黨團。
    # 立法院也存（LYAPI 名冊的「黨團」，第 11 屆有 2 位無黨籍參加國民黨團）：院內紀錄的黨團一致率用。
    caucus = models.CharField(max_length=64, blank=True)
    # 所屬委員會（只有立法院）：LYAPI 的原樣字串清單，「第11屆第5會期：財政委員會」，一個會期
    # 可能有好幾個。存原樣而不拆表：只有議題分布的「委員會職掌」會讀它，每週同步整批覆寫。
    committees = models.JSONField(default=list, blank=True)
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
    # 換黨自動切段後日期待補
    needs_review = models.BooleanField(default=False)
    synced_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-start_date", "-id"]
        indexes = [models.Index(fields=["source", "name"]),
                   models.Index(fields=["source", "external_id"])]

    def __str__(self) -> str:
        return f"{self.name}（{self.get_source_display()}，{self.party or '無資料'}）"

    def covers(self, day) -> bool:
        return ((self.start_date is None or self.start_date <= day)
                and (self.end_date is None or day <= self.end_date))


class Session(models.Model):
    """一個會期：人物側寫的比較單位（同一個議會、同一個會期的人互相比）。

    會期從文章的會議名稱解析出來（見 profiles.parse_session），不是另外維護的表。
    start_date／end_date 是**資料涵蓋範圍**——掛在這個會期的文章（任何狀態）最早與
    最晚的日期，不是官方起訖：同儕比較時大家的涵蓋範圍一樣才公平，市議會的官方起訖
    也沒有結構化來源。每晚重算時更新。
    """

    source = models.CharField(max_length=16, choices=COUNCIL_CHOICES, db_index=True)
    # 屆次的數字（"11"），給頁面分組用
    term = models.CharField(max_length=16)
    # 立法院「第11屆第5會期」（臨時會併入它所屬的會期）；議會「第4屆第8次定期會」
    name = models.CharField(max_length=64)
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)

    class Meta:
        ordering = ["source", "-start_date", "-id"]
        constraints = [models.UniqueConstraint(fields=["source", "name"],
                                               name="unique_session_per_source")]

    def __str__(self) -> str:
        return f"{self.get_source_display()} {self.name}"


class Article(models.Model):
    """一段質詢發言的摘要。

    ivod_id 是唯一鍵，因為整條 pipeline 都以它為準做 upsert——排程重跑、
    手動補跑、失敗重試都不會產生重複的文章。
    """

    ivod_id = models.CharField(max_length=32, unique=True, db_index=True)
    # 哪個來源（議會或 YouTube）。ivod_id 這個名字是歷史包袱——現在是「來源給的識別碼」，
    # 臺中片段寫成 tccc-<ano>、新北寫成 ntpc-<檔案 key>、YouTube 影片寫成 yt-<11 碼影片 id>
    # （14 字，放得進 32）；改欄位名要動 API、前端與既有資料，不值得。
    source = models.CharField(max_length=16, choices=ArticleSource.choices,
                              default=ArticleSource.LY, db_index=True)
    # 講者「當時」的政黨（來源給的全名；聯合質詢多黨用頓號分隔）。之後換黨不回溯。
    party = models.CharField(max_length=200, blank=True, db_index=True)
    # 單一講者且對得到任期時才填；聯合質詢留空，只靠 party
    membership = models.ForeignKey(Membership, null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name="articles")
    slug = models.SlugField(max_length=64, unique=True)

    title = models.CharField(max_length=300)
    # 聯合質詢與新北的黨團時段會串起十幾位講者（實測最長 88 字），留足空間
    speaker = models.CharField(max_length=300, db_index=True)
    meeting = models.CharField(max_length=300, blank=True)
    # 從 meeting 解析出的會期。解析不出來（例如「立法院朝野黨團協商」）就留空，
    # 那篇不計入任何側寫指標。會期被刪掉時文章留著，下次重算再掛回去。
    session = models.ForeignKey(Session, null=True, blank=True,
                                on_delete=models.SET_NULL, related_name="articles")
    date = models.DateField(db_index=True)
    duration_seconds = models.PositiveIntegerField(default=0)
    ivod_url = models.URLField(max_length=500)

    source_note = models.CharField(max_length=300, blank=True)
    transcript_text = models.TextField(blank=True)
    # 摘要卡：{one_liner, key_numbers[], asks[]}。GPU 端產不出來時是 None，
    # 前端退回只用第一段當導言的樣子。存 JSON 而不拆表：它是一個整體、
    # 一起換掉、不會被單獨查詢。
    brief = models.JSONField(null=True, blank=True, default=None)
    # 影片裡有哪些人在講話、各自是誰（YouTube 影片：用聲音區分說話的人）。每一項是 GPU 回報的
    # {id、label、kind、seconds、turns、first_seen、last_seen、samples、flags}，加上 Pi 自己的
    # {name、role、basis、merged_into}：名字只由操作者透過 label_video 設定，GPU 從來不給名字。
    # 議會的文章是一個人質詢、單人模式的影片也沒有這個概念，一律是空清單。
    speakers = models.JSONField(default=list, blank=True)
    # 這支影片的說話者區分結果摘要（status、warnings、requested_speakers、found_speakers…，見
    # speaker_result.clean_diarization）；沒有區分過（議會、單人模式）是 None。
    diarization = models.JSONField(null=True, blank=True, default=None)
    # YouTube：1＝操作者明確聲明單人（跳過區分）；None＝預設的多人、人數由 GPU 自動判斷；
    # 2 以上＝指定人數。議會的來源忽略此欄位。migration 0015 對既有的資料列填 1（既有的影片
    # 全都是 --speakers 1 做的）；新登記的影片用模型預設 None，也就是多人模式。
    speaker_count = models.PositiveIntegerField(null=True, blank=True, default=None)
    # YouTube：只處理影片的一段（add_video --start/--end），都是原影片的整數秒。範圍存在時 range_start 一定有值
    # （0＝從頭，不是「沒有」），range_end 是 None＝一直到影片結尾；沒有範圍（整支影片、議會的來源）兩個都是 None。
    # 跟 speaker_count 一樣是「這支影片這次是怎麼送去 GPU 的」：接回 GPU 上還在跑的工作、核對結果的區間都要靠它，
    # 所以只有 add_video 會改（admin 唯讀）。duration_seconds 仍是整支影片的長度，不是這一段的。
    range_start = models.PositiveIntegerField(null=True, blank=True, default=None)
    range_end = models.PositiveIntegerField(null=True, blank=True, default=None)

    status = models.CharField(max_length=16, choices=ArticleStatus.choices,
                              default=ArticleStatus.PENDING, db_index=True)
    error = models.TextField(blank=True)
    # 沒有上限的話，一篇永遠失敗的文章（例如影片已下架）會每天排在隊首、
    # 每次燒掉幾分鐘 GPU，而且永遠不會放棄。
    attempts = models.PositiveIntegerField(default=0)
    # 等待途中斷線時，下一輪先問問看那個工作是不是已經跑完了——否則幾分鐘
    # 的 GPU 成品會被白白丟掉、整支影片重跑一次。
    gpu_job_id = models.CharField(max_length=64, blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    published_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-date", "-published_at", "-id"]
        indexes = [models.Index(fields=["-date", "status"])]

    def __str__(self) -> str:
        return f"{self.date} {self.speaker}"

    @property
    def one_liner(self) -> str:
        brief = self.brief if isinstance(self.brief, dict) else {}
        value = brief.get("one_liner")
        return value.strip() if isinstance(value, str) else ""

    @property
    def structured_speakers(self) -> list[dict]:
        """多人影片的說話者清單；議會的文章與單人影片是空清單。

        API 只對有這份清單的文章換 [[Sn]] 記號：議會與單人影片的文字從來不碰（逐位元組維持原樣）。
        """
        if self.source == ArticleSource.YOUTUBE and has_structured_speakers(self.speakers):
            return self.speakers
        return []

    @property
    def teaser(self) -> str:
        """導言優先用摘要卡的一句話：它講的是整段質詢要什麼。

        沒有卡片時退回第一段的完整敘述——條列太零碎，當導言讀起來不像新聞。
        多人影片先把 [[Sn]] 換成名字再截斷：先截斷的話，剛好切在記號中間會把「[[S」漏到網頁上。
        """
        if self.one_liner:
            return self.one_liner
        first = self.slides.first()
        if first is None:
            return ""
        text = first.detail or "；".join(first.bullets)
        speakers = self.structured_speakers
        if speakers:
            text = render_placeholders(text, speakers)
        return text[:TEASER_LENGTH]

    @property
    def cover(self) -> Slide | None:
        """用 Python 過濾而不是 `.exclude(image="")`。

        後者會 clone queryset 並丟掉 prefetch 的快取，於是清單上每張卡片都
        多打一次資料庫——一頁 20 張就是 20 次多餘查詢打在 Pi 的 SD 卡上。
        """
        return next((slide for slide in self.slides.all() if slide.image), None)


class ProfileStat(models.Model):
    """人物側寫的快取：一個人在一個會期的一項指標。每晚整批重算（profiles.compute_profiles）。

    以 Person 為鍵而不是 Membership：同一會期內換黨會切成兩段任期，但那是同一個人。
    sample_ok 不存：投入量永遠成立、具體度就是 n >= MIN_SAMPLE，存了只會跟公式不同步。
    """

    person = models.ForeignKey(Person, related_name="profile_stats", on_delete=models.CASCADE)
    session = models.ForeignKey(Session, related_name="profile_stats", on_delete=models.CASCADE)
    # profiles.INDICATORS 的 key（speeches、speaking_minutes、numbers_per_speech…）
    indicator = models.CharField(max_length=32)
    # 分母是 0 時是 null（例如一篇基礎文章都沒有的具體度）
    value = models.FloatField(null=True, blank=True)
    n = models.PositiveIntegerField(default=0)
    # 樣本不足或同儕不足時是 null
    percentile = models.FloatField(null=True, blank=True)
    # 同儕人數：頁面寫「在 N 位同儕中」
    peers = models.PositiveIntegerField(default=0)
    # 議題分布的列是哪個分類器分出來的（其他指標留空）。API 只在它等於現在上線的分類器時才給
    # 議題區塊：重算失敗、或跟評估同時跑時，不會把 A 版算的數字掛上 B 版的名字。
    # 提案與質詢一致率記兩個：「議案分類器｜質詢分類器」，所以是兩個分類器欄位的長度加分隔字
    classifier = models.CharField(max_length=401, blank=True, default="")
    computed_at = models.DateTimeField()

    class Meta:
        ordering = ["session", "person", "indicator"]
        constraints = [models.UniqueConstraint(fields=["person", "session", "indicator"],
                                               name="unique_profile_stat")]

    def __str__(self) -> str:
        return f"{self.person} {self.session} {self.indicator}={self.value}"


class Topic(models.Model):
    """一篇文章的政策領域，由 GPU 的 topic 工作分的（topics.classify_topics）。

    代碼的清單在 topics.TOPICS，這裡刻意不設 choices：topics 要讀這張表，表再回頭 import
    topics 就是循環；寫入只有 topics.parse_result 一個入口，它會擋掉清單外的代碼。
    文章重產（ingest.save_result）時刪掉，下一輪重新分類。
    """

    article = models.OneToOneField(Article, related_name="topic", on_delete=models.CASCADE)
    primary = models.CharField(max_length=16, db_index=True)
    # 空字串＝沒有次領域
    secondary = models.CharField(max_length=16, blank=True)
    # GPU 回來的那串：模型＋提示詞版本（「qwen3:14b#topic-v1」）。指標只認通過評估的那個版本
    classifier = models.CharField(max_length=200, db_index=True)
    labeled_at = models.DateTimeField()

    class Meta:
        ordering = ["-labeled_at", "-id"]
        verbose_name = verbose_name_plural = "議題分類（模型）"

    def __str__(self) -> str:
        return f"{self.article} → {self.primary}"


class TopicLabel(models.Model):
    """人工標註的主領域：議題分類器的標註集（topics.sample_labels 抽、admin 標、eval_topics 評）。

    文章重產時不刪：發言講的是什麼議題，不會因為摘要重寫而改變。
    """

    article = models.OneToOneField(Article, related_name="topic_label", on_delete=models.CASCADE)
    # 空字串＝還沒標
    primary = models.CharField(max_length=16, blank=True, db_index=True)
    note = models.CharField(max_length=300, blank=True)
    labeled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["article__source", "article_id"]
        verbose_name = verbose_name_plural = "議題標註"

    def __str__(self) -> str:
        return f"{self.article} 標註：{self.primary or '還沒標'}"


class TopicEvaluation(models.Model):
    """一次評估、一個來源的成績。某來源的議題指標只用最新一筆 passed 的 classifier。"""

    source = models.CharField(max_length=16, choices=COUNCIL_CHOICES, db_index=True)
    classifier = models.CharField(max_length=200)
    labeled = models.PositiveIntegerField()
    correct = models.PositiveIntegerField()
    # 0～1
    accuracy = models.FloatField()
    passed = models.BooleanField(db_index=True)
    # 判錯的每一筆：[{article, slug, speaker, human, model, error?}]，model 為 null 是分類失敗
    mistakes = models.JSONField(default=list, blank=True)
    ran_at = models.DateTimeField()

    class Meta:
        ordering = ["-ran_at", "-id"]
        verbose_name = verbose_name_plural = "議題分類評估"

    def __str__(self) -> str:
        return (f"{self.get_source_display()} {self.classifier} "
                f"{self.correct}/{self.labeled}{'（通過）' if self.passed else ''}")


class Slide(models.Model):
    """文章裡的一段：截圖 + 小標 + 條列 + 完整敘述。"""

    article = models.ForeignKey(Article, related_name="slides", on_delete=models.CASCADE)
    index = models.PositiveIntegerField()
    title = models.CharField(max_length=300)
    bullets = models.JSONField(default=list)
    detail = models.TextField(blank=True)
    timestamp = models.FloatField(default=0.0)
    # 多人影片：這一段的每個重點是誰說的、出自哪一個發言段落（{speaker、turn、start、text、evidence}）。
    # bullets 與 detail 裡的 [[S1]] 只是版面用的記號；說話的人以這裡為準。議會與單人影片是空清單。
    points = models.JSONField(default=list, blank=True)
    image = models.FileField(upload_to="articles/", blank=True)

    class Meta:
        ordering = ["index"]
        unique_together = [("article", "index")]

    def __str__(self) -> str:
        return f"{self.article.ivod_id}#{self.index}"


# --- 立法院的院內紀錄（出席、提案、表決）：ly_records.sync_ly_records 每週從 LYAPI 同步 ---


class LyMeetingKind(models.TextChoices):
    PLENARY = "plenary", "院會"
    # 聯席會議也存成委員會：出席率只問「單位裡有沒有他的委員會」
    COMMITTEE = "committee", "委員會"


class LyMeeting(models.Model):
    """一場院會或委員會會議（含聯席會議）與出席名單。

    以會議代碼為鍵而不是每一天一筆：LYAPI 的一場會議可以開好幾天，每天的簽到名單一樣，
    出席率的單位是「場」。
    """

    # LYAPI 的會議代碼（「院會-11-5-23」「聯席會議-11-3-20,36-1」）
    code = models.CharField(max_length=64, unique=True)
    kind = models.CharField(max_length=16, choices=LyMeetingKind.choices, db_index=True)
    term = models.PositiveSmallIntegerField()
    session_number = models.PositiveSmallIntegerField()
    # 第一天：判斷「他那時在不在任」用
    date = models.DateField(null=True, blank=True)
    # 每一天（ISO 字串）：表決時間只有月日、沒有年，要靠它對回日期
    dates = models.JSONField(default=list, blank=True)
    name = models.CharField(max_length=300)
    # 會議單位：院會是「院會」，委員會是委員會名稱，聯席會議是全部的委員會
    units = models.JSONField(default=list, blank=True)
    # 出席委員（LYAPI 的原樣姓名）。null＝LYAPI 還沒有這場的出席紀錄（委員會的議事錄常常晚好幾週），
    # 不算進任何人的分母——不能當成「沒有人出席」
    attendees = models.JSONField(null=True, blank=True, default=None)
    # 議事網的會議頁
    url = models.URLField(max_length=500, blank=True)
    synced_at = models.DateTimeField()

    class Meta:
        ordering = ["-date", "code"]
        indexes = [models.Index(fields=["term", "session_number"])]
        verbose_name = verbose_name_plural = "立法院會議"

    def __str__(self) -> str:
        return f"{self.code} {self.name}"


class LyBill(models.Model):
    """一件委員提案（主提案人、連署人、議案狀態）。"""

    # LYAPI 的議案編號
    bill_no = models.CharField(max_length=32, unique=True)
    term = models.PositiveSmallIntegerField()
    session_number = models.PositiveSmallIntegerField()
    # 公投案的主文整段都在名稱裡，可能好幾百字
    name = models.TextField()
    status = models.CharField(max_length=64, blank=True)
    # 姓名清單（原樣）。黨團提案的提案人裡會有「台灣民眾黨立法院黨團」，對不到任何人、不算給誰
    proposers = models.JSONField(default=list, blank=True)
    cosigners = models.JSONField(default=list, blank=True)
    # 議事網的議案頁
    url = models.URLField(max_length=500, blank=True)
    proposed_on = models.DateField(null=True, blank=True)
    synced_at = models.DateTimeField()

    class Meta:
        ordering = ["-proposed_on", "-bill_no"]
        indexes = [models.Index(fields=["term", "session_number"])]
        verbose_name = verbose_name_plural = "立法院委員提案"

    def __str__(self) -> str:
        return f"{self.bill_no} {self.name[:40]}"


class LyVote(models.Model):
    """一次記名表決：每位委員投了什麼。"""

    # LYAPI 的表決代碼
    code = models.CharField(max_length=64, unique=True)
    term = models.PositiveSmallIntegerField()
    session_number = models.PositiveSmallIntegerField()
    meeting_code = models.CharField(max_length=64, db_index=True)
    # 表決時間的原文（「中華民國115年3月20日 上午11時52分30秒」，偶爾沒有年）
    voted_at = models.CharField(max_length=100, blank=True)
    # 從原文與會議日期推出來的日期：判斷「他那時在不在任」用
    date = models.DateField(null=True, blank=True)
    topic = models.TextField(blank=True)
    yes = models.JSONField(default=list, blank=True)
    no = models.JSONField(default=list, blank=True)
    abstain = models.JSONField(default=list, blank=True)
    voters = models.JSONField(default=list, blank=True)
    # 表決的是哪一部法（negotiation_source 接的）；空字串＝不是法律案，或接不上（不猜）
    law = models.CharField(max_length=100, blank=True, default="", db_index=True)
    synced_at = models.DateTimeField()

    class Meta:
        ordering = ["-date", "-code"]
        indexes = [models.Index(fields=["term", "session_number"])]
        verbose_name = verbose_name_plural = "立法院記名表決"

    def __str__(self) -> str:
        return f"{self.code} {self.topic[:40]}"


# --- 黨團協商：協商 → 院會表決 → 結果的時間軸（negotiations） ---


class LyNegotiation(models.Model):
    """一場朝野黨團協商。逐字紀錄在 LyNegotiationSpeech，公報常常晚好幾週才有。"""

    # LYAPI 的會議代碼（「黨團協商-2024121146」）
    code = models.CharField(max_length=64, unique=True)
    term = models.PositiveSmallIntegerField()
    session_number = models.PositiveSmallIntegerField()
    date = models.DateField(null=True, blank=True)
    # 主辦的委員會；院長召集的沒有
    unit = models.CharField(max_length=200, blank=True)
    # 會議事由的原文
    topic = models.TextField(blank=True)
    # 這場談到的法律名稱；預算、人事、決議案是空的
    laws = models.JSONField(default=list, blank=True)
    # 併案審查的新法草案，名稱常常各寫各的：正式名稱 → 其他草案名稱
    drafts = models.JSONField(default=dict, blank=True)
    # 議事網的會議頁
    url = models.URLField(max_length=500, blank=True)
    # 已經存下來的逐字紀錄對應的公報發言數（含主席程序）；跟 LYAPI 的不同才重抓
    speech_count = models.PositiveIntegerField(default=0)
    synced_at = models.DateTimeField()

    class Meta:
        ordering = ["-date", "code"]
        indexes = [models.Index(fields=["term", "session_number"])]
        verbose_name = verbose_name_plural = "立法院黨團協商"

    def __str__(self) -> str:
        return f"{self.code} {self.topic[:40]}"


class LyNegotiationSpeech(models.Model):
    """協商裡的一段發言（公報原文）。主席請人發言之類的程序話與附件不存。"""

    negotiation = models.ForeignKey(LyNegotiation, related_name="speeches", on_delete=models.CASCADE)
    order = models.PositiveIntegerField()
    date = models.DateField(null=True, blank=True)
    speaker = models.CharField(max_length=100)
    # 公報給的身分：主席、委員、官員…
    role = models.CharField(max_length=32, blank=True)
    text = models.TextField()

    class Meta:
        ordering = ["negotiation_id", "order"]
        constraints = [models.UniqueConstraint(fields=["negotiation", "order"], name="unique_negotiation_speech")]
        verbose_name = verbose_name_plural = "黨團協商發言"

    def __str__(self) -> str:
        return f"{self.speaker}：{self.text[:40]}"


class LyPlenaryCase(models.Model):
    """一部法在一場院會的處理：哪幾天、有沒有宣讀協商結論與三讀。"""

    # 時間軸要標的階段，照先後
    STAGES = ("宣讀協商結論", "三讀")

    term = models.PositiveSmallIntegerField()
    meeting_code = models.CharField(max_length=64)
    law = models.CharField(max_length=100, db_index=True)
    # ISO 字串，由早到晚
    dates = models.JSONField(default=list, blank=True)
    stages = models.JSONField(default=list, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["meeting_code", "law"], name="unique_plenary_case")]
        verbose_name = verbose_name_plural = "院會處理的法案"

    def __str__(self) -> str:
        return f"{self.meeting_code} {self.law}"


# --- 議案分類：提案與質詢一致率要替委員提案分政策領域（bill_topics），議案名稱另有自己的標註集與門檻 ---


class BillTopic(models.Model):
    """一件委員提案的政策領域，由 GPU 的 topic 工作分的（bill_topics.classify_bill_topics）。

    跟 Topic 一樣不設 choices（寫入只有 topics.parse_result 一個入口，會擋掉清單外的代碼）。
    議案名稱在同步時變了（ly_records 存檔時），這一筆刪掉、下一輪重分：分類讀的就是名稱。
    """

    bill = models.OneToOneField(LyBill, related_name="topic", on_delete=models.CASCADE)
    primary = models.CharField(max_length=16, db_index=True)
    # 空字串＝沒有次領域
    secondary = models.CharField(max_length=16, blank=True)
    # GPU 回來的那串（模型＋提示詞版本）。一致率只認議案分類通過評估的那個版本
    classifier = models.CharField(max_length=200, db_index=True)
    labeled_at = models.DateTimeField()

    class Meta:
        ordering = ["-labeled_at", "-id"]
        verbose_name = verbose_name_plural = "議案分類（模型）"

    def __str__(self) -> str:
        return f"{self.bill} → {self.primary}"


class BillTopicLabel(models.Model):
    """人工標註的主領域：議案分類器的標註集（sample_bill_topic_labels 抽、admin 標、eval_bill_topics 評）。

    議案名稱改了也不刪（同 TopicLabel）：改名多半是更正錯字，議案是哪個領域不會因此改變。
    """

    bill = models.OneToOneField(LyBill, related_name="topic_label", on_delete=models.CASCADE)
    # 空字串＝還沒標
    primary = models.CharField(max_length=16, blank=True, db_index=True)
    note = models.CharField(max_length=300, blank=True)
    labeled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["bill_id"]
        verbose_name = verbose_name_plural = "議案議題標註"

    def __str__(self) -> str:
        return f"{self.bill} 標註：{self.primary or '還沒標'}"


class BillTopicEvaluation(models.Model):
    """議案分類器的一次評估。一致率只用「每個分類器自己最新的一次評估」裡通過、而且最晚的那一個。"""

    classifier = models.CharField(max_length=200)
    labeled = models.PositiveIntegerField()
    correct = models.PositiveIntegerField()
    # 0～1
    accuracy = models.FloatField()
    passed = models.BooleanField(db_index=True)
    # 判錯的每一筆：[{bill, bill_no, name, human, model, error?}]，model 為 null 是分類失敗
    mistakes = models.JSONField(default=list, blank=True)
    ran_at = models.DateTimeField()

    class Meta:
        ordering = ["-ran_at", "-id"]
        verbose_name = verbose_name_plural = "議案分類評估"

    def __str__(self) -> str:
        return f"{self.classifier} {self.correct}/{self.labeled}{'（通過）' if self.passed else ''}"


class FollowUp(models.Model):
    """摘要卡裡一項帶期限的要求，與「後來有沒有再追問」的判斷（followups.check_followups）。

    鍵是 (文章, asks 的位置)。要求只取基礎文章（已完成、單獨發言、有摘要卡）的：聯合質詢分不出
    要求是誰提的。文章重產（ingest.save_result）時刪掉它當來源的，也把它從別人的 checked 與
    followed_by 拿掉（followups.forget_article）。
    """

    article = models.ForeignKey(Article, related_name="followups", on_delete=models.CASCADE)
    ask_index = models.PositiveIntegerField()
    request = models.TextField()
    deadline_text = models.CharField(max_length=300)
    # 程式從期限原文換算出來的；換不出來（「儘快」「下次」）是 null，不計入追問率也不進清單
    due_date = models.DateField(null=True, blank=True, db_index=True)
    # 判定有追問的那篇（第一篇判定有追問就停）
    followed_by = models.ForeignKey(Article, null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name="follow_up_of")
    # 模型的引用：已通過落地檢查（在 followed_by 的逐字稿裡）
    quote = models.TextField(blank=True)
    # 判斷器（模型＋提示詞版本）。這一項的判斷都出自它：換了判斷器就整項重來
    classifier = models.CharField(max_length=200, blank=True, db_index=True)
    # 判斷過的候選文章 id：每一對只判斷一次
    checked = models.JSONField(default=list, blank=True)
    # 每一對判斷失敗的次數：{"候選文章 id": 次數}。失敗過的排在新的後面，失敗 2 次就跳過，
    # 一對一直失敗的不會每晚卡住整個佇列；有跳過的對，這一項就不能算未追問（沒看完不能說沒有）
    failures = models.JSONField(default=dict, blank=True)
    # 上一次確認「所有候選都判斷過了」的時間；還有候選沒判斷就是 null。未追問要靠觀察期結束
    # **之後**的確認：還沒看完不能說沒有
    checked_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["due_date", "id"]
        constraints = [models.UniqueConstraint(fields=["article", "ask_index"],
                                               name="unique_followup_per_ask")]
        verbose_name = verbose_name_plural = "追問（模型）"

    def __str__(self) -> str:
        return f"{self.article} 第 {self.ask_index + 1} 項：{self.request[:30]}"


class FollowUpLabel(models.Model):
    """人工標註的一對（要求, 後來那篇）：追問判斷器的標註集（sample_followup_labels 抽、admin 標、
    eval_followups 評）。文章重產時不刪：發言有沒有追問不會因為摘要重寫而改變。
    """

    article = models.ForeignKey(Article, related_name="followup_labels", on_delete=models.CASCADE)
    ask_index = models.PositiveIntegerField()
    # 抽樣當時的要求文字。重產之後同一個位置可能是別的要求，對不上的標註評估時略過，
    # 不能拿新的要求去比舊的人工答案
    request = models.TextField(blank=True)
    candidate = models.ForeignKey(Article, related_name="+", on_delete=models.CASCADE)
    # null＝還沒標
    followed = models.BooleanField(null=True, blank=True)
    note = models.CharField(max_length=300, blank=True)
    labeled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["id"]
        constraints = [models.UniqueConstraint(fields=["article", "ask_index", "candidate"],
                                               name="unique_followup_label")]
        verbose_name = verbose_name_plural = "追問標註"

    def __str__(self) -> str:
        answer = {True: "有追問", False: "沒有追問"}.get(self.followed, "還沒標")
        return f"{self.article} 第 {self.ask_index + 1} 項 → {self.candidate}：{answer}"


class FollowUpEvaluation(models.Model):
    """一次評估的成績。追問率只用「每個判斷器自己最新的一次評估」裡通過、而且最晚的那一個。"""

    classifier = models.CharField(max_length=200)
    labeled = models.PositiveIntegerField()
    correct = models.PositiveIntegerField()
    # 0～1
    accuracy = models.FloatField()
    passed = models.BooleanField(db_index=True)
    # 判錯的每一筆：[{label, article, ask_index, candidate, speaker, request, human, model,
    # quote?, ungrounded?, error?}]，model 為 null 是判斷失敗
    mistakes = models.JSONField(default=list, blank=True)
    ran_at = models.DateTimeField()

    class Meta:
        ordering = ["-ran_at", "-id"]
        verbose_name = verbose_name_plural = "追問判斷評估"

    def __str__(self) -> str:
        return f"{self.classifier} {self.correct}/{self.labeled}{'（通過）' if self.passed else ''}"
