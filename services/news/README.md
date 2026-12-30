# 立法院質詢每日摘要 — Django 後端

跑在 Raspberry Pi 上。做三件事：

1. 每天向立法院開放資料要當天的質詢片段
2. 把每一段送到 **GPU 主機上的摘要 API**（`serve_api.py`，在這個 repo 的根目錄），拿回詳細摘要與截圖
3. 用 django-ninja 把成品開成 news API，給 Astro 前端讀

Pi 上不跑任何模型，也不裝 slidebox——兩邊只透過 HTTP 說話。

## 跑起來

```bash
cd services/news
uv sync
uv run python manage.py migrate
uv run python manage.py runserver 0.0.0.0:8000
```

API 在 <http://localhost:8000/api/health>，互動式文件在 <http://localhost:8000/api/docs>。

管理後台（可選）：`uv run python manage.py createsuperuser`，然後開 `/admin/`。

`DEBUG=False` 時 `runserver` 不會服務靜態檔，admin 會是一頁沒有樣式的 HTML。開發時設 `DJANGO_DEBUG=1`（WhiteNoise 會直接從各 app 的 static 目錄找），或加 `--insecure`——admin 是把 `attempts` 歸零的唯一介面。

## 正式部署前一定要做的一件事

```bash
python -c "import secrets; print(secrets.token_urlsafe(64))"
```

把結果設成 `DJANGO_SECRET_KEY`。這個專案的原始碼是公開的，預設值等於全世界都知道——用它簽 session 與 CSRF 等於沒簽，而且**不會有任何症狀**。所以 `DEBUG=False` 時只要金鑰還是預設值，wsgi/asgi 會直接拒絕啟動（`newsroom/guards.py`）。

離線工作（`migrate`、`ingest_ivod`、測試）不受影響——那些不對外服務，沒有這個風險。

## 環境變數

| 變數 | 預設 | 說明 |
|---|---|---|
| `DJANGO_SECRET_KEY` | 開發用的假值 | **一定要設**；`DEBUG=False` 時沒設會直接拒絕啟動 |
| `DJANGO_DEBUG` | `False` | |
| `DJANGO_ALLOWED_HOSTS` | `localhost,127.0.0.1,[::1]` | 逗號分隔；要加 Pi 的位址 |
| `DJANGO_DB_PATH` | `services/news/db.sqlite3` | |
| `DJANGO_MEDIA_ROOT` | `services/news/media` | 截圖放這裡 |
| `DJANGO_SERVE_MEDIA` | `True` | 由 Django 直接服務 `/media`；前面有 nginx 時設 `False` |
| `DJANGO_MEDIA_CACHE_SECONDS` | `86400` | `/media` 回應的 `Cache-Control: max-age`。設 `0` 就不加快取標頭 |
| `CITE_LAWS` | `True` | 摘要卡的關鍵數字若講到某部法律某一條，從 LYAPI 抓條文原文附在旁邊。只附來源、不判對錯；關掉只是沒有條文連結 |
| `LYAPI_BASE` | `https://ly.govapi.tw/v2` | 法條資料來源（公民科技社群整理的立法院資料，非官方；每筆來源同時附全國法規資料庫的連結） |
| `GPU_API_BASE` | `http://localhost:8800` | GPU 主機上的摘要 API |
| `GPU_API_KEY` | 空 | 對應 GPU 端的 `SLIDEBOX_API_KEY` |
| `GPU_JOB_TIMEOUT_SECONDS` | `1800` | 等單一支影片的上限 |
| `INGEST_DAILY_LIMIT` | `20` | **每次執行**最多處理幾段（一段約 3～5 分鐘）。回補多天只是多查幾天的清單，處理上限不變。 |
| `INGEST_HOUR` | `4` | 常駐排程每天幾點跑 |
| `TOPIC_DAILY_LIMIT` | `200` | 每晚最多替幾篇文章分政策領域（議題分布；一篇幾秒） |
| `FOLLOWUP_DAILY_LIMIT` | `200` | 每晚最多送幾個追問判斷（追問率；一對要求與後來那篇是一個，幾秒） |
| `BILL_TOPIC_DAILY_LIMIT` | `200` | 每晚最多替幾件委員提案分政策領域（提案與質詢一致率；一件幾秒，新的會期先） |
| `NTPC_ENABLED` | `True` | 每天也查新北市議會的質詢片段（`ingest_ivod --source ntpc` 不看這個設定） |
| `NTPC_INCLUDE_MIXED` | `True` | 新北的多黨混合時段（市長施政報告、總預算報告、專案報告）也收 |
| `NTPC_VOD_BASE` | `https://vod.ntp.gov.tw` | 新北市議會議事影音系統 |
| `NTPC_WEB_BASE` | `https://www.ntp.gov.tw` | 新北市議會官網（名冊：政黨、議長／副議長、黨團） |

## 每日匯入

```bash
# 預設抓「昨天」——立法院的 AI 逐字稿不是即時產生的，當天去抓通常是空的
uv run python manage.py ingest_ivod

uv run python manage.py ingest_ivod --date 2026-08-27
uv run python manage.py ingest_ivod --days 7        # 多查七天的清單（處理上限仍是 INGEST_DAILY_LIMIT）
uv run python manage.py ingest_ivod --discover-only # 只登記，不送去產生摘要
uv run python manage.py ingest_ivod --process-only  # 不查立法院，只把待處理的送出去
uv run python manage.py ingest_ivod --retry-imageless  # 重跑「一張截圖都沒有」的文章

# 新北市議會：回補第 4 屆第 6～8 次定期會（質詢在 2026-09-17 結束）
uv run python manage.py ingest_ivod --source ntpc --date 2026-09-17 --days 400 --discover-only
```

新北怎麼挑片段、講者怎麼認，見根目錄 README 的「新北市議會」一節與 `articles/ntpc_source.py`。

### 關於截圖

截圖是 GPU 主機上的 ffmpeg 直接從立法院的影片 CDN（`ivod-lyvod.cdn.hinet.net`）切片段。逐字稿走的是另一個端點，所以 CDN 拿不到畫面時摘要照樣產得出來，只有畫面會全缺，文章仍然會發佈（內文才是主體）。

**CDN 會擋 ffmpeg 預設的 User-Agent（`Lavf/…`），一律回 403**，換成瀏覽器的 UA 就是 200（2026-09-19 實測）。截圖程式已經改送瀏覽器 UA（`src/slidebox/infrastructure/ivod_sections.py`）。之前以為是 CDN「間歇性回 5xx」，很可能就是這個。如果又出現**每一篇都整批沒圖**，先比對這兩個指令的狀態碼，看是不是 CDN 改了規則：

```bash
curl -s -o /dev/null -w "%{http_code}\n" -A "Lavf/61.7.100" "<m3u8 網址>"
curl -s -o /dev/null -w "%{http_code}\n" -A "Mozilla/5.0"   "<m3u8 網址>"
```

m3u8 網址是 `https://ly.govapi.tw/v2/ivods/<IVOD_ID>` 回應裡的 `video_url`。

問題排除之後可以手動補：

```bash
uv run python manage.py ingest_ivod --retry-imageless --limit 5
```

刻意不放進每日排程：重跑會連摘要一起重做，每篇要花幾分鐘的 GPU 時間，而截圖失敗的原因不見得等一等就會自己好。

整個流程以 `ivod_id` 為準做 upsert，所以**重跑是安全的**：已完成的不會重做，失敗的下一輪會再試（立法院的逐字稿有時晚幾小時才出現）。

### 排程

兩種都可以，跑的是同一段程式碼：

```bash
# 一、常駐排程（不想碰 systemd 的話）
uv run python manage.py run_scheduler                   # 每天 04:10；每次都回補三天的清單，接著分政策領域、判斷追問、替委員提案分領域、重算人物側寫
uv run python manage.py run_scheduler --backfill-days 0 # 不要回補

# 二、系統排程（crontab -e）：匯入 → 分政策領域 → 判斷追問 → 議案分類 → 重算側寫；用 ; 而不是 &&，前一步失敗後一步照跑
10 4 * * * cd /home/pi/yt-downloader/services/news && /home/pi/.local/bin/uv run python manage.py ingest_ivod >> /var/log/ly-news-ingest.log 2>&1; /home/pi/.local/bin/uv run python manage.py classify_topics >> /var/log/ly-news-ingest.log 2>&1; /home/pi/.local/bin/uv run python manage.py check_followups >> /var/log/ly-news-ingest.log 2>&1; /home/pi/.local/bin/uv run python manage.py classify_bill_topics >> /var/log/ly-news-ingest.log 2>&1; /home/pi/.local/bin/uv run python manage.py compute_profiles >> /var/log/ly-news-ingest.log 2>&1
# 每週日：名單 → 立法院院內紀錄 → 黨團協商 → 重算側寫（常駐排程的 weekly 跑的就是這四步）
30 3 * * 0 cd /home/pi/yt-downloader/services/news && /home/pi/.local/bin/uv run python manage.py sync_members >> /var/log/ly-news-ingest.log 2>&1; /home/pi/.local/bin/uv run python manage.py sync_ly_records >> /var/log/ly-news-ingest.log 2>&1; /home/pi/.local/bin/uv run python manage.py sync_negotiations >> /var/log/ly-news-ingest.log 2>&1; /home/pi/.local/bin/uv run python manage.py compute_profiles >> /var/log/ly-news-ingest.log 2>&1
```

## YouTube 手動加入

使用者手動貼網址加進來的 YouTube 影片，來源代碼 `youtube`，跟立法院、臺中、新北並列，但**不當成議會**：不進每晚排程，也不算人物側寫、議題分類、追問、會期、人物名單。網站上的專屬頁面是 `/videos`。Pi 上怎麼跑（`sudo docker exec …`、背景執行、旗標表）見根目錄 README 的「YouTube 手動加入」；設計與每個決定的理由見 `docs/superpowers/specs/2026-10-31-youtube-videos-design.md`。

```bash
uv run python manage.py add_video 'https://www.youtube.com/watch?v=jNQXAC9IVRw' --dry-run   # 只預檢，什麼都不寫、不問 GPU
uv run python manage.py add_video 'https://www.youtube.com/watch?v=jNQXAC9IVRw'              # 預設：自動區分說話的人（多人影片）
uv run python manage.py add_video 'https://www.youtube.com/watch?v=jNQXAC9IVRw' --speakers 3 # 固定 3 位（連線進來的聲音也算一位；2～20）
uv run python manage.py add_video 'https://www.youtube.com/watch?v=jNQXAC9IVRw' --speakers 1 # 確定整支影片只有一個人：跳過區分，跟第一部分一樣
uv run python manage.py add_video 'https://www.youtube.com/watch?v=jNQXAC9IVRw' --start 10:00 --end 58:00  # 只處理影片的一段（多人模式；時間是原影片的時間）
uv run python manage.py add_video 'https://www.youtube.com/watch?v=jNQXAC9IVRw' --rerun      # 重做已發佈的（影片留在站上；說話者模式與處理範圍以這次的指令為準）
uv run python manage.py label_video jNQXAC9IVRw                                  # 印說話者對照表（每位附幾句話與可以跳到那一秒的連結）
uv run python manage.py label_video jNQXAC9IVRw --name S1=黃國昌 --role S1=主持人 --name S2=王小明
uv run python manage.py label_video jNQXAC9IVRw --merge S3=S1                    # S3 和 S1 其實是同一個人
uv run python manage.py label_video jNQXAC9IVRw --audit 5 --seed 7               # 抽查 5 個重點（每位說話者至少 2 個）：誰說的、依據、連結
uv run python manage.py remove_video yt-jNQXAC9IVRw --dry-run   # 下架：刪文章與截圖檔案
uv run python manage.py remove_video yt-jNQXAC9IVRw --force     # 緊急下架：不等進行中的 GPU 工作（它做完的結果會被丟棄）
```

一支影片經過的幾步（程式在 `articles/youtube_source.py`、`articles/ingest.py` 與兩個指令；Pi 的相依刻意最少，**不引進 yt-dlp**，抓取全用標準函式庫、用注入的函式測試）：

1. 嚴格解析網址：精確的主機名單、id 剛好 11 碼，換成正規網址 `https://www.youtube.com/watch?v=<id>`（同一支影片怎麼貼都是同一篇，GPU 的檢查點以網址為鍵，正規化之後重試才接得回去）。清單、頻道、搜尋、`/clip/` 拒絕並說明。
2. 讀影片資料：oEmbed（標題、頻道）→ 影片頁的 `ytInitialPlayerResponse`（日期、長度、播放狀態、是不是直播／不公開／音樂／Shorts）→ microdata → 正規表示式。**影片不存在時影片頁也回 200**，所以一定要看 `playabilityStatus`。一支影片最多兩個請求。影片頁是別人的網站：每一層各自攔下預期中的例外（型別不對、數字太大、巢狀太深…）、記成問題、換下一層，不讓一個壞欄位變成整個指令的 traceback；每次讀取除了逾時另有整體期限（影片頁 30 秒、oEmbed 15 秒），本文比 `Content-Length` 短算連線中斷。`VideoMeta.page_read` 是「讀到頁面、認得出某個欄位」，`player_read` 才是「播放器回應解出來、帶著 `playabilityStatus`」；只認有 `playabilityStatus` 或 `videoDetails` 的物件，影片標題取成 `var ytInitialPlayerResponse = {};` 也騙不過它。
3. 預檢：不存在、直播中、尚未首播、Shorts 拒絕；不公開、音樂、超過長度上限、剛結束的直播拒絕並寫出要加的旗標。**檢查不了也是拒絕**：影片頁沒讀到、沒有 `player_read`，或播放器回應解出來了、影片也能播，卻缺了 `isUnlisted`／`isShortsEligible`（`_missing_flags`：固定資料裡能播放的真實頁面每一頁都有這兩個旗標，所以缺了不能讀成「不是不公開」「不是 Shorts」；訊息點名缺的欄位），不公開、直播、Shorts、音樂與長度（缺旗標時只有那一項）都是「不知道」，預設拒絕，加 `--allow-unverified` 才放行（警告照舊）；只給 `--title`／`--speaker`／`--date` 不能代替它。已經知道的壞消息永遠先說；類別、日期、長度這類真實頁面本來就可能沒有的欄位不算，頂多是警告。標題與頻道名稱先過 `clean_text`（拿掉 Cc／Cf／Cs 字元與雙向覆寫、換行收成空白；ZWNJ 與 ZWJ 留著，表情符號的組合與波斯文需要它們；只剩連接符的文字當成空字串）才印、才存。
4. `ingest.register_video` 登記成 PENDING；`ingest.process_articles` 點名處理（claim、重試次數、接回 GPU 工作都跟其他文章同一套），頁數範圍依長度算。

**下架與處理不會互相踩到**：`remove_video` 在「處理中，或有 `gpu_job_id`（不管狀態，`--rerun` 的影片一直是已完成）而且 `updated_at` 還在 2 × `GPU_JOB_TIMEOUT_SECONDS` 之內」時拒絕（緊急下架加 `--force`：跳過這個守衛並印警告，GPU 上的工作不會被取消，它做完的結果會被丟棄）；`add_video` 在 `--rerun` 與接回舊工作之前先把 `updated_at` 更新成現在（兩條路不經過 claim）。守衛擋不到的空隙（例如剛好在送出工作之前下架），`save_result` 對 YouTube 影片在交易裡、任何寫入之前確認那一列還在，不在就丟 `ArticleDeleted`：結果丟掉、`add_video` 以非零結束並說「被下架」，不會讓 `save()` 把同一個 pk 又 INSERT 回來。議會文章的 `save_result` 不變。

| 欄位 | 值 |
|---|---|
| `source` | `youtube` |
| `ivod_id` | `yt-<11 碼影片 id>`（14 字） |
| `slug` | `<日期>-yt-<id>` |
| `ivod_url` | 一律是正規網址 `https://www.youtube.com/watch?v=<id>` |
| `speaker` | 頻道名稱；「、」換成「・」（「、」是聯合質詢的分隔字元，API 會把一個頻道拆成兩個講者） |
| `meeting` | 一律空：非空的會議名稱可能被 `parse_session` 解析成會期 |
| `date` | 直播開始（或上傳）當下的**台北時間**日期；影片頁的日期帶太平洋時區，台北白天上傳的會差一天 |
| `party`、`membership`、`session` | 空：不對任期、不掛會期（頻道叫「王立」不會借到立法院那位王立的政黨） |
| `speakers` | 多人影片：說話者清單（見下一節）；單人模式（`--speakers 1`）與議會是空清單 |
| `diarization` | 說話者區分結果的摘要（狀態、警告、引擎與模型版本、人數…）；沒有區分過（議會、單人模式）是 `NULL` |
| `speaker_count` | `NULL`＝自動區分（新登記影片的預設）、`1`＝操作者聲明單人、`2` 以上＝固定人數；議會忽略。唯讀，要改用 `add_video --rerun --speakers` |
| `range_start`、`range_end` | 只處理影片的哪一段（整數秒、原影片的時間）。兩個都 `NULL`＝整支影片；有範圍時 `range_start` 一定有值（`0` 也是），`range_end` 是 `NULL` 就是一直到影片結尾。記的是**最近一次送去 GPU 的設定**。唯讀，要改用 `add_video --rerun --start/--end`。`duration_seconds` 一直是整支影片的長度 |
| `Slide.points` | 多人影片每一頁每個重點是誰說的：`{speaker, turn, start, text, evidence}`；其他是空清單 |

### 多人影片：誰說了什麼

程式在 `articles/speaker_result.py`（結果的檢查與白名單清理）、`speakers.py`（記號換成名字）、`speaker_labels.py` 與 `speaker_sheet.py`（`label_video` 與對照表）。

**預設就是多人影片**：不加 `--speakers`，`add_video` 把影片當成可能有好幾個人在講話，請 GPU 主機用聲音區分說話的人，每個重點都標明是誰說的。正確區分「誰說了什麼」是這個功能最重要的品質，**寧可整支失敗，也不把話安給錯的人**：任何一個環節對不上，文章就不發佈，絕不退回成單人的「講者」。

| `--speakers` | 意義 | `Article.speaker_count` |
|---|---|---|
| 省略（預設） | 自動區分，人數由 GPU 判斷 | `NULL` |
| `2`～`20` | 固定人數（連線進來的聲音也算一位）；GPU 回的結果必須回報同一個人數 | 那個數字 |
| `1` | 操作者聲明整支影片只有一個人：跳過區分，沿用第一部分的單人流程（`speakers` 存空清單） | `1` |

- **指令列決定每一次新的送出**：省略 `--speakers` 就是自動區分，`--rerun` 或重試一支原本是單人（`1`）的影片也一樣；模式有變時會印「說話者模式：…（之前是：…）」。GPU 上還在跑（或已跑完、可以接回）的工作自己帶著送出時的模式，不能悄悄換掉：明確給了不一樣的 `--speakers` 會被拒絕；省略 `--speakers` 等於要求自動區分，所以接回的如果是上次用 `--speakers 1` 送出、還沒收的單人工作，一樣拒絕（否則「什麼都不加」會發佈把全部的話安給同一位「講者」的文章）：要收下那個單人的工作就明確加 `--speakers 1`，要多人區分就等它做完再 `--rerun`。每一種會接回舊工作的狀態（處理中、失敗過、已登記還沒處理、已發佈後 `--rerun` 中斷）都會在等待之前印出「GPU 上的工作 … 模式：…」，`--rerun` 的橫幅也只有真的重新送出時才說「重新送去 GPU 摘要」。已發佈的影片重做時，如果在 GPU 上沒有留下新的工作就失敗了（送出失敗、工作自己失敗），資料列上的說話者模式會還原成目前發佈的那一版。
- **先問 GPU 做不做得到**：要送多人工作之前，`add_video` 先 `GET /capabilities`，要求 `speaker_diarization` 是 `true` 而且 `speaker_contract` 是 `1`。沒有這個端點（舊版 GPU 主機）、回傳格式不對、版本不同（訊息裡照 GPU 回報的原樣印出，文字 `'1'` 與數字 `1` 看得出差別）、連不上（連線中斷、回應被截斷或根本不是 HTTP、被 GPU 以 422 拒絕，也都一樣），都在登記之前就停下來並說明原因，不會是一串 traceback：資料庫完全沒動，也沒有耗掉重試次數。`--dry-run`、`--speakers 1`、接回舊工作不問；一次加好幾支影片只問一次。
- `--speakers 1` 但標題或頻道名稱有「專訪、訪談、對談、座談、圓桌、來賓、podcast」：照樣執行，但會警告那多半不只一個人。

**結果落地之前先過 `check_speaker_result`**（`save_result` 在動資料庫與檔案之前呼叫；不合契約就丟 `JobFailed`：文章不發佈、重跑時舊內容原封不動、下次重試仍然要求多人區分）。全部成立才通過：

- 結果自己說 `speaker_mode` 是 `diarize`（舊版 GPU 的單人或逐句標記格式會說明「GPU 很可能還沒更新」）、`video_id` 與 `source_url` 都要有（缺了一樣說明 GPU 可能還沒更新）、而且都是這支影片的（`source_url` 只比影片 id，短網址或多一個時間參數都算同一支）；
- `diarization.status` 是 `ok` 或 `warn`、至少找到一位，`requested_speakers` 跟我們送出的一樣（自動是 `null`）；
- `speakers` 1～24 位（主要發言者加其他聲音；跟 GPU 的 `MAX_PUBLISHED_SPEAKERS`、網站的 `CONTRACT_MAX_SPEAKERS` 是同一個數字，三邊要一起改，GPU 的 `tests/slidebox_api/test_speaker_contract.py` 會比對。24 只是名單的大小界線，不是歸屬的品質門檻：能被引用的只有 participant，那個上限是下一條的 8 位）、編號 `S1`… 不重複、`kind` 是 `participant` 或 `minor`、至少一位 `participant`；`label` 只能是程式給的中性稱呼（participant 是「發言者 A」「發言者 B」…，minor 是「其他聲音 1」…，形狀要跟 `kind` 一致）：人名、「主持人」這類的字一律拒絕，網頁上顯示的名字只來自操作者的 `label_video`；
- 名單與區分報告互相對得上：`found_speakers`／`minor_speakers` 就是名單裡 participant／minor 的人數；participant 不超過 8 位、指定 2 人以上時至少 2 位（這兩種情況 GPU 會直接判定不可靠、不產出結果，還是被送過來就是兩邊版本沒對上）；`kept_points` 不超過 `proposed_points`；每位至少說過一段（`turns` ≥ 1）、`first_seen` 不晚於 `last_seen`；每位的秒數加起來不超過 `speech_seconds`（各自四捨五入到小數一位的誤差不算）。**警告也由 Pi 自己從名單算**：人數與要求不符（`count_mismatch`）、無法判斷的說話時間超過 25%（`high_unassigned`）、其他聲音 4 個以上（`many_minor`）、自動模式只找到一位（`single_found`）；GPU 沒給的補上、狀態改成 `warn`（網站的警示條看狀態，不能只信 GPU 有沒有說）；
- 每一頁至少一個重點；重點的說話者必須是列出來的 **participant**（只講了幾句的「其他聲音」與無法判斷的段落不能被引用），同一個發言段落不能被標成兩個人，重點的時間也要落在這位說話者出現的時間裡（第一次開口到最後一次說完，前後各留 1 秒的餘地）；
- 逐字稿每一行是 `mm:ss [[Sn]]：內容`；每個重點引用的發言段落（`turn`＝逐字稿的第 turn 行，從 0 算）要真的在逐字稿裡，而且那一行的說話者與時間（`mm:ss`，捨去小數）就是重點寫的，所以其他聲音與 `S0` 的段落不可能被引用，重點的 `start` 也不會跟逐字稿差得遠（`label_video --audit` 的連結用它）；每頁條列正好是前 4 個重點各一項 `[[Sn]]：重點`，完整敘述正好是連續同一位說話者的重點併成一段 `[[Sn]]：甲；乙。`（段與段之間一個空格）——GPU 就是這樣從重點排出來的，三處寫得不一樣（不知道哪一邊才對）就整支拒絕；
- 所有數字有限且在範圍內（NaN、無限大、布林、10^9 都拒絕）；所有文字先過 `clean_text` 再檢查（零寬字元夾出來的 `[[` 也擋得到），重點、條列、小標的內容不能有 `[[` 或 `]]`，長得像的也不行（全形的 `［［`，或兩個方括號中間夾了零寬連接字元、組合符號的寫法；`clean_text` 留著 ZWJ 與 ZWNJ，所以光比對原字串擋不住）——單個的全形方括號、書名號、引號仍是一般文字；每頁的小標要是 1～300 字的文字（不是文字就拒絕，不再轉成字串存進去），存的是清理過的版本（小標在讀取時不會換成名字，記號會原樣漏到網頁上）；
- GPU 的摘要卡一律不收（`brief` 存 `NULL`：摘要卡的「要求與回應」不分說話者，會把主持人的前提寫成來賓的數字）。

存進去的是清理過的白名單版本，不認得的鍵一律丟掉。單人影片（`--speakers 1`）反過來：結果不該長得像多人結果（`check_single_result`），否則同樣不發佈。

**資料與顯示**：`Article.speakers` 是 GPU 回報的 `id`、`label`（中性的「發言者 A」）、`kind`、`seconds`、`turns`、`first_seen`、`last_seen`、`samples`、`flags`，加上 Pi 自己的 `name`、`role`、`basis`（`none` 或 `operator`）、`merged_into`。逐字稿、條列、完整敘述裡存的永遠是 `[[S1]]` 這樣的記號，**名字從來不寫進文字**：API 讀取時才把記號換成名字（有名字用名字，沒有就是標籤；`merged_into` 跟到底，有環不會無限迴圈；`S0` 顯示「（無法判斷）」，不認得的編號顯示「（未知發言者）」）。用 callback 換，名字裡的 `$1`、`A.*B`、反斜線加數字不會被當成樣板；換完仍殘留的 `[[` 或 `]]` 一律拿掉，不會漏到網頁上；`teaser` 先換再截斷。只有 YouTube 影片而且有說話者清單的文章才換，議會與單人影片的文字一個字都不碰，回應只多了 `speakers: []`、`diarization: null`、`points: []` 這些中性預設值。

**名字只由操作者設定，程式不猜**（`label_video`，不碰 GPU）：GPU 只知道「這是同一個聲音」，不知道那個人是誰。`add_video` 做完會印說話者對照表（每位的編號、標籤、發言時間與次數、幾句話與 `&t=` 連結）、警告（GPU 回報的，加上 Pi 從名單補算的：人數對不上、無法歸屬的比例偏高、其他聲音太多、只找到一個人）與下一步；聽過、確定了才用 `label_video <影片> --name S1=黃國昌 --role S1=主持人`。影片可以是 slug、11 碼影片 id 或網址。名字最多 40 字、角色最多 20 字，先過 `clean_text`，不能含 `[[`、`]]`、冒號、換行，不能長得像說話者編號；兩位說話者不能顯示成同一個字（真的是同一個人用 `--merge S3=S1`：只併一層，主要發言者不能併進其他聲音，被併的編號沒有自己的名字）。每一項先驗證完才套用，有一項不對就整批都不套用。`--audit N [--seed S]` 依說話者分層抽 N 個重點：每位說話者至少 2 個（不夠 2 個的全抽），剩下的名額才隨機補——均勻亂抽的話，只占 10% 重點的人在 `--audit 5` 裡有六成的機會一個都沒被抽到，而最容易被分錯的正是講得少的人。一開始先印每位抽到幾個；名額連每位一個都不夠時，說出是誰沒抽到，以及要每位至少 2 個時 `--audit` 至少要多少（種子印出來，同一批可以再抽）。每個重點印第幾頁、誰說的、依據的原話、跳到前 3 秒的連結。**驗證有沒有安對人唯一可靠的辦法是點進去聽；聽過沒問題只是證據，不是證明。**

**重跑（`add_video --rerun`）不保留名字與併法**：重跑之後說話者編號可能全部重新排，把舊名字掛到新編號上等於安錯人；指令在重跑之前先印出會丟掉的設定。同一道理，`label_video` 沒有版本檢查，編號是你看到那份對照表時的編號：重跑做完要重新看過對照表再取名字（設定完會印出被改的說話者與一句例子，方便對一下）。

**admin**：`speaker_count`、`range_start`、`range_end` 唯讀；說話者清單（`speakers`）、區分摘要（`diarization`）與每個重點是誰說的（`points`）都不在表單裡，名字與併法只能用 `label_video`。誰說的不只在 `points` 裡：條列、完整敘述與逐字稿裡的 `[[Sn]]` 記號在讀取時被換成名字，改掉一個記號就把那句話安給別人，而且沒有任何檢查。所以已經有說話者清單的影片，每頁的小標、條列、完整敘述，以及整篇的逐字稿與摘要卡（多人影片一律是空的）在 admin 裡都是唯讀的：看得到、改不動，POST 偷帶也不會被存，也不能手動加一頁（每一頁都來自通過驗證的 GPU 結果）；標題、頻道、狀態這些欄位，與每頁的順序、時間、圖照常可以改。單人影片與議會的文章沒有說話者清單，照舊全部可以修。判斷看的是說話者清單，不是 `source`：`source` 在表單裡改得動，不能順便把鎖打開。

**議會的範圍用白名單擋**（`models.COUNCIL_SOURCES`），不用「排除 youtube」，下次再加一個非議會的來源時不會又漏掉：`topics.base_articles()`（分類、抽樣、評估、追問都從它來）與 `followups.is_base()`、`topics` 與 `profiles` 裡逐來源的迴圈、`profiles.parse_session`、人物側寫的「沒有會期」查詢、`ingest.process_pending`／`imageless`／`rerun_ready`、API 沒給 `source` 時的預設範圍。`Membership`、`Session`、`TopicEvaluation` 的 `choices` 也只列議會，管理頁不會出現「YouTube」的任期。影片只由 `add_video` 處理：一支兩小時的影片會占住夜間批次，GPU 離線時還會白白燒掉它的重試次數。

### 只處理影片的一段（`--start`／`--end`）

程式在 `articles/video_range.py`（時間怎麼寫、什麼樣的範圍合理、`fit_problem`）、`add_video.py`、`youtube_source.py`（預檢）、`ingest.py` 與 `speaker_result.py`（送出與結果核對）；GPU 端在 `slidebox_api`。設計與每個決定的理由見 `docs/superpowers/specs/2026-11-14-video-range-design.md`。

用途：辯論影片前後常有不相干的訪談或廣告；整支影片的聲音太多會超過發佈上限（主要發言者 8 位、全部聲音 24 個；24 的來歷見 `docs/superpowers/specs/2026-11-15-voice-limit-design.md`），只處理要的那一段就不會碰到。

| 指令 | 意思 | `range_start`／`range_end` |
|---|---|---|
| 省略兩個（預設） | 整支影片 | `NULL`／`NULL` |
| `--start 10:00 --end 58:00` | 從 10:00 到 58:00 | `600`／`3480` |
| `--start 10:00` | 從 10:00 一直到影片結尾 | `600`／`NULL` |
| `--end 58:00` | 從頭到 58:00 | `0`／`3480` |
| `--start 0` | 整支影片：不算有範圍（指令印一行說明，不悄悄當成沒寫） | `NULL`／`NULL` |

- **時間怎麼寫**：秒數（`600`）、分:秒（`10:00`）、時:分:秒（`1:02:03`）；**只收整數秒**（範圍存成整數、送出去的也是整數，「10.5」被悄悄截成 10 的話，操作者以為的跟處理的會差半秒）。第一段不封頂（逐字稿會印 `125:30`），冒號之後的每一段要小於 60，最長一天，每一段只收阿拉伯數字。一律是**原影片的時間**。終點要比起點晚，範圍至少 5 秒。
- **只能多人模式、只能一個網址**：`--speakers 1`（單人，沒有範圍可以指定）或好幾個網址搭配 `--start`／`--end`（連 `--start 0` 也算）一律拒絕，不悄悄忽略。看不懂的時間、不合理的組合都在動任何東西之前就停下來。
- **先問 GPU 認不認得範圍**：帶範圍的請求，`add_video` 在登記之前先 `GET /capabilities`，要求 `video_range` **剛好是 `true`**（`"true"`、`1` 都不算）。舊版 GPU 不認得 `range_start`／`range_end`，會悄悄處理整支影片，那樣發佈出去的是整支影片的結果，而操作者以為只處理了一段；所以沒回報就停下來、說明要先更新 GPU 主機。沒帶範圍的指令一個字都不變，舊版 GPU 照樣可以用。`speaker_contract` 仍是 `1`，兩邊共用的契約範例檔不變。
- **預檢**：起點在影片結尾之後拒絕（沒有旗標可以蓋過）；夾進影片之後不到 5 秒拒絕；`--max-minutes` 與頁數範圍照**範圍的長度**算（一支五小時的影片只處理其中一小時，不需要把上限調成五小時），超過上限的訊息會寫出範圍；終點超過影片長度只是警告（GPU 會處理到結尾，終點已經到結尾而起點是 0 的話會說那就是整支影片）；影片頁沒給長度時沒辦法檢查，GPU 下載之後才會失敗。已經登記的影片用登記時記下的長度做同樣的檢查（`video_range.fit_problem`，新影片的預檢共用同一句話）。
- **時間軸一律是原影片的**：GPU 下載整支影片的聲音、剪出那一段給說話者區分與 Whisper 聽，再把起點加回去；逐字稿的 mm:ss、`&t=` 連結、每個重點的時間、截圖的時間都是原影片的時間。`duration_seconds` 一直是整支影片的長度；`source_note` 會多一句「只處理影片的 mm:ss–mm:ss」，說話者對照表與 `diarization` 也記著處理了哪一段。
- **結果核對（`check_speaker_result`）不信 GPU 說的**：沒要求範圍、結果卻說只處理了一段（接回了另一種設定的工作）失敗；要求了範圍、結果沒回報範圍失敗（舊版 GPU 悄悄處理整支影片）——唯一的例外是從 0 開始又有給終點的範圍：GPU 發現終點已經到了影片結尾就是整支影片、不回報範圍，這時結果仍然不能超過終點；回報的起點跟要求的差不到 1 秒，終點不能比要求的晚（比較早是 GPU 夾到影片結尾），沒給終點的不能超過影片頁給的長度（留 3 秒）。再**逐一檢查每個時間真的落在範圍裡**（前後各留 1 秒）：每位說話者首末出現的時間、逐字稿每一行、每張截圖的時間——這一關專門擋「GPU 忘了把起點加回去」：那樣的結果每一句話與每個連結都會跳到影片的別處，而且看起來完全正常。說話者的代表句子落在範圍外只丟掉那一句，不讓整支影片失敗。
- **已經登記的影片**：範圍跟說話者模式一樣，是「這支影片這次怎麼送去 GPU 的」，資料列記的是最近一次的設定。要送新工作時以這次的指令為準（省略＝整支影片），並印「處理範圍：…（之前是：…）」；已發佈的影片要換範圍得加 `--rerun`（沒加就只說明目前的範圍，旗標不一樣時警告）；`--rerun` 失敗而且 GPU 上沒有留下工作時，資料列的範圍（與說話者模式）還原成目前發佈的那一版。**接回 GPU 上還在跑（或已跑完）的工作時，範圍必須跟那個工作送出時的完全一樣**（兩邊都是整支影片也算一樣），不一樣就拒絕、說明要加哪些旗標才收得下，或等它做完再 `--rerun`——省略旗標也算不一樣：不能悄悄把有範圍的工作當成整支影片接回（發佈出來的就不是這次要的那一段）。
- **這一版沒做的**：一支影片只有一段範圍（同一支影片換一段範圍重做會覆蓋前一次的結果，不支援兩段並存）。

### 部署第一版之後（0014）

**整個 stack 一起重新部署**（`migrate` 在容器啟動時跑），等 api healthy、web 重建完成**之後**才跑 `add_video`；兩個映像之間沒有先後。GPU 主機這一版不需要更新，但第一次真的加影片之前，要在 GPU 主機做一次煙霧測試，確認容器裡的 yt-dlp 抓得到 YouTube（先短的 `jNQXAC9IVRw`，再長的 `f4r2yWk4LV0`）：失敗時 `add_video` 會把錯誤原樣顯示。

```bash
uv run python manage.py migrate    # 0014：Article.source 多一個 youtube 的選項（SQL 上是 no-op），加 Article.speakers（JSON，預設空）；
                                   # SQLite 加欄位會把 article 表重建一次，既有的文章原樣帶過去（在真實資料庫的副本上驗證過）
uv run python manage.py add_video 'https://www.youtube.com/watch?v=jNQXAC9IVRw' --dry-run
```

等待 GPU 的時間用 `GPU_JOB_TIMEOUT_SECONDS`，指令沒有 `--timeout`：夜間批次用同一個數字判斷「卡住」，指令等得比它久，夜間會把還在跑的工作取消掉。長影片要在 `api` 與 `scheduler` 兩個容器都調大這個環境變數。

### 部署多人影片這一版之後（0015）

**順序：先更新 GPU 主機，再更新 Pi。** 舊版 Pi 不帶任何說話者的鍵，更新過的 GPU 主機照舊走單人流程，所以 GPU 先更新是安全的；反過來，新版 Pi 對舊版 GPU 主機的 `add_video` 會被能力檢查擋下來（「GPU 服務還沒更新到支援多人區分的版本」），預設的多人影片一支都加不進去（`--speakers 1` 照常可以）。

1. GPU 主機：更新程式與說話者區分需要的套件和模型，重啟摘要 API；`GET /capabilities` 要回 `speaker_diarization: true` 與 `speaker_contract: 1`。
2. Pi：整個 stack 一起重新部署（`migrate` 在容器啟動時跑）。先備份資料庫檔案：0015 對 `articles_article` 加 `speaker_count` 與 `diarization`、對 `articles_slide` 加 `points`，SQLite 加欄位會把這兩張表各重建一次，重建期間寫入會短暫被鎖住。**既有的資料列 `speaker_count` 一律填 1**（既有的影片全都是 `--speakers 1` 做的，行為不變；議會的資料列忽略這個欄位），新登記的影片預設 `NULL`＝自動區分。
3. 長影片要在 `api` 與 `scheduler` 兩個容器都把 `GPU_JOB_TIMEOUT_SECONDS` 調大（例如 `5400`）：區分說話者比單人流程慢，夜間批次用同一個數字判斷「卡住」。
4. 驗證：先 `add_video <短影片> --dry-run`（不問 GPU），再真的加一支兩個人講話的短影片，看對照表、用 `label_video <影片> --audit 6`（數字至少是主要發言者人數的 2 倍，每位才抽得到 2 個）點連結聽那幾個重點，確定沒有安錯人（聽過沒問題是證據，不是證明）之後再加其他影片。

```bash
uv run python manage.py migrate    # 0015：Article.speaker_count（既有的列填 1）、Article.diarization、Slide.points
uv run python manage.py makemigrations --check --dry-run   # 要乾淨
```

### 部署處理範圍這一版之後（0016）

**順序：先更新 GPU 主機，再更新 Pi。** 反過來的話，沒帶範圍的指令不受影響；帶範圍的會被能力檢查擋下來（「GPU 主機還不認得處理範圍」），不會悄悄處理整支影片。

1. GPU 主機：更新程式、重啟摘要 API；`GET /capabilities` 要多回 `video_range: true`（`speaker_contract` 仍是 `1`）。
2. Pi：整個 stack 一起重新部署（`migrate` 在容器啟動時跑）。先備份資料庫檔案：0016 對 `articles_article` 加 `range_start` 與 `range_end`（可為空、沒有預設值；既有的列都是 `NULL`＝整支影片，行為不變），SQLite 加欄位會把這張表重建一次，重建期間寫入會短暫被鎖住。
3. 驗證：先 `add_video <影片> --start … --end … --dry-run`（不問 GPU，看「處理範圍」與頁數有沒有照範圍的長度算），再真的加一支（例如一支兩個人講話的影片取其中一小段），看對照表開頭的「處理範圍」、用 `label_video <影片> --audit 6` 點連結，確認連結跳到的是**原影片**那一秒、聽到的真的是那個人。這一步是 Pi 這邊沒辦法用假資料代替的：GPU 的下載、剪音訊、說話者區分、Whisper 在真實影片與真實 CUDA 上帶著範圍跑一次，才算驗證過。

```bash
uv run python manage.py migrate    # 0016：Article.range_start、Article.range_end（既有的列 NULL＝整支影片）
uv run python manage.py makemigrations --check --dry-run   # 要乾淨
```

## 人物側寫（投入量、具體度）

設計見 issue #24 與 `docs/superpowers/specs/2026-10-01-profile-indicators-step1-design.md`。原則：不加總、不排名、只跟同一議會同一會期的人比、樣本不足不給百分位、每個數字都能點回那幾篇文章。

```bash
uv run python manage.py compute_profiles
```

做三件事，整批重算、重跑是安全的：

1. 替還沒掛會期的文章掛上會期（從 `meeting` 解析：立法院 `第11屆第5會期`，臨時會併入所屬會期；議會 `第4屆第8次定期會`／`第4屆第2次臨時會`），並更新每個會期的**資料涵蓋範圍**（掛在那個會期的文章最早與最晚的日期，不是官方起訖）。解析不出來的（例如「立法院朝野黨團協商」）不掛、不計入，報告會列出各來源有幾篇已完成的文章因此沒算到。新文章在匯入登記時就會掛上。
2. 逐會期算每個人的指標，存進 `ProfileStat`（同一個 transaction 裡刪掉舊的、寫入新的）。母體是**同一屆**、任期與會期涵蓋範圍重疊的所有人，去掉新北名冊上那一屆的議長、副議長（只主持、不質詢）；母體裡沒發言的人投入量是 0。議會的任期沒有起訖日期，所以要看屆別：`sync_members` 遇到換屆（連任也算）會結束舊的一段、開新的一段，不會改寫舊任期的屆別與職位。新的一段從來源給的到職日開始，沒有就用那一屆的就職日（直轄市議會 12 月 25 日、立法院 2 月 1 日，每四年一屆）；已經提前離職的人，原本的離職日不會被改掉。立法院換屆（下一次是 2028-02-01）時要把 `LY_TERM` 改成新的屆別，否則新屆的名冊不會同步，新會期沒有同儕。只算已完成的文章。
3. 印出每個會期的人數，以及**對不到任期的講者**與篇數——講者是用「同來源、任期的姓名、任期涵蓋文章日期」對的（人物的別名不參與），對不到通常是名冊的寫法跟影音系統不同、或任期起訖沒涵蓋那篇的日期，要到 admin 的任期核對，再跑一次。對得到人、卻不在那個會期母體裡的講者（通常是任期的屆別或起訖不對）也會列出來。

立法院有一部分片段（全院委員會、公聽會，約 6%）沒有「會議資料」，舊版匯入時會議名稱是空的、掛不上會期。新匯入的會改用頂層的「會議名稱」；既有的文章跑一次回補：

```bash
uv run python manage.py backfill_meetings   # 逐篇向 LYAPI 查，一秒一個請求；補完再跑 compute_profiles
```

| 區塊 | 指標 | 公式 | n |
|---|---|---|---|
| 投入量 | 發言次數 | 講者包含他的文章數（聯合質詢每人各算一次） | 同值 |
| 投入量 | 發言總時長 | Σ（時長 ÷ 該篇講者人數）÷ 60，四捨五入到小數一位（用分數精確計算，同樣長的人才會同值） | 發言次數 |
| 具體度 | 每篇落地數字數 | 摘要卡 `key_numbers` 總數 ÷ 基礎文章數 | 基礎文章數 |
| 具體度 | 每篇帶期限的要求數 | `asks` 中期限非空的項數 ÷ 基礎文章數 | 基礎文章數 |
| 具體度 | 有來源的數字占比 | 有 `sources` 的數字 ÷ 數字總數 × 100 | 數字總數 |

具體度的基礎文章：單獨發言、而且有摘要卡（聯合質詢的卡片分不出是誰講的）。具體度 n < 5 時不給百分位；任何一項的同儕（母體中這一項樣本夠的人）少於 5 人時，誰都不給百分位。百分位 =（比他低的人數 ＋ 0.5 × 同值人數）÷ 同儕人數 × 100。

排程：`run_scheduler` 每晚匯入之後接著跑一次，包在自己的 try 裡，失敗只記 log、不影響匯入。部署這一版之後先手動跑一次，把既有的文章掛上會期。

## 人物側寫：議題分布

設計見 `docs/superpowers/specs/2026-10-03-profile-topics-step2-design.md`。模型只做一件事：把一篇報導分到 12 個固定政策領域的其中一個（主領域，外加可有可無的次領域）；篇數、占比、聚焦度、廣度都是程式算的。**模型參與的指標要有人工標註集，準確率不到門檻就不上線**——所以這一節有三段：每晚分類、標註與評估、上線條件。

### 分類器

- 政策領域寫在 `articles/topics.py`（`TOPICS`），是唯一的來源：代碼用在資料庫與網址，名稱給模型看、給讀者看。GPU 端不寫死，每次送工作時把清單帶過去（`POST /jobs`，`kind="topic"`、`text`、`labels`）。
- 分類器讀的文字是摘要卡的**一句話＋各段小標**，**不放會議名稱**：「財政委員會」幾乎會直接決定答案，立委的委員會職掌比對就變成自己比自己。admin 的標註頁顯示的是同一段文字（同一個函式產生）。
- 只分**基礎文章**：已完成、單獨發言、有摘要卡（跟具體度同一批）。聯合質詢分不出每個人講了哪個議題，沒有摘要卡就沒有一句話可讀。
- 結果存在 `Topic`，連同 GPU 回來的 `classifier`（模型＋提示詞版本，例如 `qwen3:14b#topic-v1`）。文章重產時 `Topic` 會被刪掉，下一輪重分；人工標註不刪。
- 分類失敗只記 log、不動文章；GPU 連不上就整輪停止（同摘要）。

```bash
uv run python manage.py classify_topics                # 只分還沒有 Topic 的，上限 TOPIC_DAILY_LIMIT（預設 200）
uv run python manage.py classify_topics --limit 50
uv run python manage.py classify_topics --reclassify   # 連已經有的也重分：沒有的先、再來是分得最久的
```

### 標註與評估

1. **抽樣**：每個來源從基礎文章裡隨機抽，建立空白的標註。已經抽過的不重抽，只補到每個來源 N 篇；同樣的資料、同樣的種子抽到同樣的文章。

   ```bash
   uv run python manage.py sample_topic_labels                 # 每個來源補到 20 篇，種子 0
   uv run python manage.py sample_topic_labels --per-source 30 --seed 7
   ```

2. **標註**：到 admin 的「議題標註」頁（`/admin/articles/topiclabel/`）。清單上直接顯示分類器會讀到的那段文字與文章連結（admin 的文章頁有完整的摘要與逐字稿，旁邊還有原始影片），主領域用下拉選單在清單上直接選，選完按最下面的「儲存」。右邊可以篩「還沒標」。這一頁**刻意不顯示模型的分類**（盲標）：看得到模型的答案，人就會跟著它標。標註只能靠抽樣產生，不能在 admin 手動新增——人手挑的文章會偏向好分的。

3. **評估**：把已標註的文章用現在的模型與提示詞重分一次，逐來源比對主領域。

   ```bash
   uv run python manage.py eval_topics
   ```

   - 準確率 = 主領域相同的篇數 ÷ 已標註篇數（分類失敗的那篇算錯）。
   - 通過 = 已標註至少 20 篇（`TOPIC_MIN_LABELS`），而且準確率 ≥ 80%（`TOPIC_MIN_ACCURACY`）。
   - 每個有標註的來源存一筆 `TopicEvaluation`，印出各來源的結果與每一筆判錯的（文章、人工、模型）。
   - 一次評估裡 GPU 回來的分類器必須都一樣，不一樣就中止、什麼都不存（中途換了模型）。GPU 連不上也一樣。
   - 評估不會改動任何文章的 `Topic`。上線的分類器因此換了的話，會立刻重算一次人物側寫，分布與證據清單才不會兜不攏。

### 上線條件

某來源的議題指標**只用**「該來源最新一筆**通過的**評估」的分類器分出來的 `Topic`。沒有通過的評估，這個來源完全沒有議題指標、API 不給這個區塊。之後試一個新模型沒通過，不會讓已經驗過的舊版本下架；但新分出來的 `Topic` 版本對不上，就不算，直到重新評估通過。

所以**換模型或提示詞**（GPU 端的提示詞改了就要升 `topic-vN`）的順序是：

```bash
uv run python manage.py eval_topics                                 # 先用新版本評估，不動既有的 Topic
uv run python manage.py classify_topics --reclassify --limit 100000 # 通過了才把全部重分成新版本
uv run python manage.py compute_profiles
```

新版本評估通過的那一刻起，舊版本分的 `Topic` 就不算了（`eval_topics` 會當場重算）：重分跑完之前，側寫上的議題分布是每個領域 0 篇、n＝0。所以重分要一口氣跑完，不要交給每晚 200 篇的排程慢慢補——那樣每晚重算出來的都是只算了一部分的分布。反過來先重分更糟：重分過的那幾篇被蓋成還沒通過的新版本，就不算了，重分到一半時排程重算，出來的是只算了一部分、看起來卻像完整的分布，直到新版本評估通過為止。

在 admin 刪掉通過的評估（例如發現標註有誤）：上線條件因此變了——退回較舊的通過版本，或整個下架——的話，也會當場重算側寫。

### 指標（區塊 `topics`）

基礎文章：該會期、已完成、單獨發言、有摘要卡、而且有「通過版本」的 `Topic`。

| 指標 | 公式 | n |
|---|---|---|
| 分布（`topic:<代碼>` 共 12 列） | 各領域的篇數；占比 = 篇數 ÷ 基礎文章數 × 100。不給百分位 | 基礎文章數 |
| 聚焦度 `topic_focus` | 最大占比 × 100（%） | 基礎文章數 |
| 廣度 `topic_breadth` | 占比 ≥ 10% 的領域數（個；用整數比較，剛好 10% 的算） | 基礎文章數 |
| 委員會職掌內的比例 `committee_alignment`（只有立法院） | 主領域落在他「那個會期」所屬委員會職掌的篇數 ÷ 有委員會資料的基礎文章數 × 100（%） | 有委員會資料的基礎文章數 |

最小樣本（n < 5 不給百分位）、同儕不足 5 人誰都不比、mid-rank 百分位，都跟投入量與具體度一樣。

委員會職掌對照（`topics.COMMITTEE_AREAS`，方法頁公開）。委員會資料來自 LYAPI `/legislators` 的「委員會」（「第11屆第5會期：財政委員會」），`sync_members` 每週同步時存進任期的 `committees`；一個會期可能同時在好幾個委員會，職掌取聯集。程序、修憲、經費稽核委員會沒有政策職掌；那個會期沒有委員會資料（或只有這三個）的，不算進分母。

| 委員會 | 領域 |
|---|---|
| 內政委員會 | 內政治安 |
| 外交及國防委員會 | 國防外交 |
| 經濟委員會 | 財政經濟、農業、環境能源 |
| 財政委員會 | 財政經濟 |
| 教育及文化委員會 | 教育文化、數位科技 |
| 交通委員會 | 交通建設、數位科技 |
| 司法及法制委員會 | 司法法制 |
| 社會福利及衛生環境委員會 | 衛生福利、勞動、環境能源 |

### 部署這一版之後

**先更新 GPU 主機**（重建映像、重啟 `serve_api.py`），再部署新聞服務。舊的 GPU 不認得 `topic` 工作，每篇都回 422；分類那一輪開頭連續三篇被拒就會停下來並在 log 說明，不會整晚重複同一個錯誤。

```bash
uv run python manage.py migrate
uv run python manage.py sync_members --source ly   # 補上立委的委員會（不然要等週日）
uv run python manage.py classify_topics            # 積壓很多的話每晚的排程會分批補完
uv run python manage.py sample_topic_labels
# 到 admin 標完之後
uv run python manage.py eval_topics
```

## 人物側寫：追問率

設計見 `docs/superpowers/specs/2026-10-03-profile-followups-step3-design.md`。模型只判斷一件事：後來那篇有沒有再提**同一件具體的事**，並附一句引用；引用必須在後來那篇的逐字稿裡。到期日、候選、狀態、比率都是程式算的。跟議題分布一樣：**判斷器沒通過人工標註集的門檻，就只給待追蹤清單、不給比率**。

### 哪些要求算、期限怎麼換算

基礎文章（已完成、單獨發言、有摘要卡）摘要卡 `asks` 裡期限非空的每一項，存成 `FollowUp`（鍵是文章＋第幾項）。聯合質詢分不出要求是誰提的，不算。到期日由 `articles/followups.py` 的 `parse_deadline` 從發言日算出來（全形數字、中文數字都讀得懂）：

| 寫法 | 到期日 |
|---|---|
| N 天內／N 日內 | 發言日 + N 天 |
| N 週內／N 周內／N 星期內／N 個禮拜內 | + 7N 天 |
| N 個月內／N 月內 | + N 個月（同日，月底夾住：1/31 + 1 個月 = 2/28） |
| 半年內 | + 6 個月 |
| N 年內 | + N 年（「115年內」「民國115年內」「2026年內」寫的是年份、不是年數，換不出來） |
| 本月底／月底前 | 發言當月最後一天 |
| 下個月 N 日（號）前／下月 N 日 | 次月第 N 天（那個月沒有這一天就取月底）；「下個月初」「下個月中（旬）」沒有確定的一天，換不出來 |
| 下個月 | 次月最後一天 |
| 年底前／今年底／今年內 | 當年 12 月 31 日 |
| X 月 X 日前、X 月底前（沒寫年） | 今年那一天；已經過了就是明年 |
| 本會期／這個會期／會期內／會期結束前（只有立法院） | 單數會期 5 月 31 日、雙數會期 12 月 31 日（會期開議那年：雙數會期上半年講的，是前一年九月開議、拖過年的延會或臨時會，換不出來）；議會不換算 |
| 儘快、盡速、立即、馬上、下次、預算審查前…… | 無法換算 |

「之內」「以內」跟「內」一樣。換不出來的（包括寫了年份的「明年 3 月底」「115年內」、講者自己沒定的範圍「一兩個月內」「1到2個月內」「三至六個月內」「2~3週內」、算出來比發言還早的「本會期」、算出來超出日期範圍的）到期日是空的：不計入追問率、不進清單，頁面另外列「期限寫法無法換算」的數量。

### 候選、判斷與落地檢查

- **候選**：同一個人（任期對到同一個人；對不到任期的看講者寫法，但對到別人的同名者不算）、同一個來源、日期在（發言日, 到期日 + 90 天］的基礎文章，而且要有逐字稿（沒有就無從落地檢查）。發言之後、期限之前再提也算追問。
- **程式篩選**：要求的文字跟候選的一句話＋各段小標＋它自己的要求比字元雙字組（停用字除外），取重疊最高的**前 3 篇**、至少要有 1 個重疊。依重疊高到低送判斷，**第一篇判定有追問就停**。
- **送給 GPU**（`POST /jobs`，`kind="followup"`）：`request`、`response`（當時的回應）、`card`（後來那篇的一句話＋要求＋各段小標）、`excerpt`（後來那篇逐字稿裡含最多種要求詞的 1500 字；詞跟程式篩選同一套：中文雙字組加上「TPASS」這種英數字詞，全形半形、大小寫不分）。GPU 回 `{followed_up, quote, classifier}`。
- **落地檢查**：模型說有追問時，`quote` 去掉空白與標點後至少 6 個字、而且出現在後來那篇的逐字稿裡，才算數；否則當成沒有追問，報告裡記一筆「引用對不上逐字稿」。
- **每一對只判斷一次**，記在 `FollowUp.checked`；之後只判斷新出現的候選。一項要求的判斷永遠出自同一個判斷器：GPU 回來的判斷器換了，那一項就整項重來。
- 文章重產時，它當來源的要求刪掉重建，它當候選的判斷從別的要求裡拿掉，下一輪用新內容重判。

```bash
uv run python manage.py check_followups              # 建立／更新要求、判斷新的候選對與待重判的要求，上限 FOLLOWUP_DAILY_LIMIT（預設 200）
uv run python manage.py check_followups --limit 50
uv run python manage.py check_followups --recheck    # 待重判的要求排在新的候選前面（新版本評估通過之後想一次補完時用）
uv run python manage.py check_followups --retry-failed   # 失敗 2 次而跳過的對重新排隊（GPU 端修好之後用）
```

失敗處理同議題分類：失敗只記 log、下一輪再判；GPU 連不上整輪停；開頭連續 3 個被拒（GPU 端還沒更新）也停；等 GPU 的時候兩篇文章任何一篇被重產，結果不存。判不完的會留到下一晚，報告會列出還有候選沒判斷的要求數。

一對一直失敗不能卡住整個佇列，所以失敗記在**那一對**身上（`FollowUp.failures`：`{"候選文章 id": 次數}`）：

- 每一輪先判沒失敗過的對，再判之前失敗過一次的（這一輪才失敗的不在同一輪重送）；失敗 2 次就跳過、不再送。有跳過的對，那一項就判不完，**不會變成未追問**，停在觀察中，直到別的候選判出有追問。報告會列出這種要求的數量。
- 送出去之後等不到結果（逾時、輪詢一直連不上、GPU 不認得那個工作）也算那一對失敗一次，而且會要求 GPU 取消那個工作（追問判斷不接回舊工作，留著只會在佇列裡占位），這一輪照樣停；送不出去是 GPU 的事，不記在那一對頭上。
- 「開頭連續 3 個被拒就停」只數沒失敗過的對：之前就失敗過的再失敗，不代表 GPU 端沒更新。
- 判出結果、那篇被重產、要求的文字改了、或換了判斷器，那一對的失敗次數就清掉。GPU 端或提示詞修好之後，用 `--retry-failed` 讓跳過的對全部重新排隊。

### 狀態

依今天的日期決定（到期日當天還算「還沒到期」，觀察期是到期日之後的 90 天）：

| 狀態 | 條件 |
|---|---|
| `pending` 待追蹤 | 還沒到期、也還沒找到追問 |
| `watching` 觀察中 | 已到期、在觀察期內、還沒找到追問；觀察期過了但還有候選沒判斷完的也是（包括有一對失敗 2 次而跳過的） |
| `followed` 已追問 | 找到追問（不管在觀察期的哪個時候） |
| `rejudging` 待重判 | 有通過的判斷器，但這一項是別的判斷器版本判的（換了模型或提示詞）：不管到期了沒有、舊版本說了什麼都不算，等上線的判斷器重判 |
| `not_followed` 未追問 | 觀察期結束、而且結束之後確認過所有候選都判斷完了，都沒有追問；同一個人在觀察期裡還有沒做完的文章（等待處理、處理中，或失敗但還會重試）時不算，等它們做完 |

「確認過所有候選都判斷完了」記在 `FollowUp.checked_at`：還沒看完不能說沒有。同一個人＝講者欄位正好是他在那個來源的某個名字（任期上的名字，或來源文章的講者寫法）；觀察期結束之後才補匯入他觀察期裡的質詢，已經記下的確認會收回來，等那幾篇做完再判。期限改短、觀察期跟著縮的話，落在新觀察期之外的追問不算了，那一項重新開始找。

### 標註與評估

1. **抽樣**：從「通過程式篩選的候選對」抽，一半取那項要求重疊最高的那一篇、一半在它的候選裡隨機取（只取最高的，抽到的幾乎都是真的追問，量不到模型會不會把同領域的別件事誤判成追問）。已經抽過的要求不重抽，只補到 N 對；同樣的資料、同樣的種子抽到同樣的對。

   ```bash
   uv run python manage.py sample_followup_labels                  # 補到 30 對，種子 0
   uv run python manage.py sample_followup_labels --pairs 40 --seed 7
   ```

2. **標註**：到 admin 的「追問標註」頁（`/admin/articles/followuplabel/`）。清單上直接顯示舊的要求與期限、當時的回應、後來那篇的一句話與挑出來的那段逐字稿（跟送給判斷器的是同一段），還有兩篇文章與原始影片的連結；「有沒有追問」用下拉選單在清單上直接選，選完按最下面的「儲存」。這一頁**刻意不顯示模型的判斷**（盲標），也不能手動新增。只有**同一件具體的事**（同一個要求、同一個案子）才算追問，同一個領域的別件事不算。

3. **評估**：把已標註的對用現在的判斷器重判一次（含落地檢查），跟人工的答案比。

   ```bash
   uv run python manage.py eval_followups
   ```

   - 準確率 = 判對的對數 ÷ 已標註對數（判斷失敗的算錯）；通過 = 已標註至少 30 對、而且準確率 ≥ 85%。
   - 存一筆 `FollowUpEvaluation`，印出判錯的每一對。一次評估裡判斷器必須都一樣，不一樣就中止、什麼都不存；GPU 連不上也一樣。
   - 摘要重產之後那一項要求的文字變了、或文章已經不是基礎文章的標註，會略過（不能拿新的要求去比舊的人工答案）。
   - 上線條件同議題分布：每個判斷器只看**它自己最新的一次**評估，最新那次通過的判斷器裡取評估得最晚的。上線的判斷器因此換了，會立刻重算一次人物側寫；在 admin 刪掉通過的評估也一樣。

換模型或提示詞（GPU 端升 `followup-vN`）的順序：

```bash
uv run python manage.py eval_followups               # 先用新版本評估，不動既有的判斷
uv run python manage.py check_followups --recheck --limit 100000   # 通過了想一次補完舊版本判的（不跑也會每晚補）
uv run python manage.py compute_profiles
```

新版本通過之後，舊版本判的要求都是**待重判**：每晚的 `check_followups` 在上限內重判它們（新的候選先、再來是待重判的、發言早的先；`--recheck` 讓待重判的排最前面），舊的判斷不先清掉——清掉就看不出誰還沒重判完。一項要求重判出第一個結果時整項換成新的判斷器（舊版本的追問、確認都不算了）。GPU 回來的判斷器不是上線的那個時，重判出來的還是別的版本，那一輪就不再重判下去。舊版本判過的候選都不在了（不再是基礎文章）的要求，沒有東西可重判，照「一個候選都沒有」算。

### 指標與清單（區塊 `followup`，標題「追問」）

| 指標 | 公式 | n |
|---|---|---|
| 追問率 `followup_rate`（%） | 該會期他當來源的要求（依來源文章的會期）裡，已追問 ÷（已追問＋未追問）× 100 | 已追問＋未追問的項數 |

只算判斷都出自通過的判斷器的要求（一個候選都沒有、從來不必判斷的也算——那是程式篩出來的）；n < 5 不給百分位，同儕是母體中 n ≥ 5 的人，不足 5 人誰都不比。存進 `ProfileStat` 時 `classifier` 欄記下判斷器，API 只在它等於現在上線的判斷器時才給比率。

**他還有待重判的要求時，整個不給比率**（值是空的、n 是 0、不進同儕）：舊版本找到的追問不算、新的判斷器又還沒判到，只用判完的那幾項算，比率會往 0% 掉而且看起來像真的。API 看的是當下的清單，不靠側寫重算過沒有。

API 的 `followup` 區塊永遠在：

- `indicators`：`[followup_rate]`，判斷器沒通過（或側寫還沒用上線的判斷器重算）時是空清單。證據網址指到發言者頁的 `#followups`。他有待重判的要求時照樣有這一項，但 `value` 是 `null`、`n` 是 0、`reason` 是 `"rejudging"`。
- `asks`：該會期他的要求（來源文章要有頁面），每項 `{article: {slug, title, date}, request, deadline, due_date, state, followed_by, quote}`，依到期日排序；已追問的附上追問的那篇與引用。`state` 是 `pending`／`watching`／`followed`／`not_followed`／`rejudging`。**判斷器沒通過時只有 `pending`**：到期之後是不是追了要靠判斷，不給。
- `unparsed`：期限寫法無法換算的要求數。
- `judge`：`{name, accuracy, labeled, evaluated_at}`，沒有通過的判斷器是 `null`。

### 部署這一版之後

**先更新 GPU 主機**（認得 `followup` 工作），再部署新聞服務。舊的 GPU 每個都回 422，判斷那一輪開頭連續三個被拒就會停下來並在 log 說明。

```bash
uv run python manage.py migrate
uv run python manage.py check_followups              # 積壓很多的話每晚的排程會分批補完
uv run python manage.py sample_followup_labels
# 到 admin 標完之後
uv run python manage.py eval_followups
```

## 人物側寫：院內紀錄（出席、提案、表決；只有立法院）

設計見 `docs/superpowers/specs/2026-10-03-profile-records-steps4-5-design.md`。**不打模型**：資料是 LYAPI 的結構化紀錄，指標是程式計數。市議會沒有結構化的出席與表決資料，不做。

### 同步（`articles/ly_records.py`，指令 `sync_ly_records`）

```bash
uv run python manage.py sync_ly_records               # 這一屆（LY_TERM）的全部會期：約 30 個請求、一分鐘左右
uv run python manage.py sync_ly_records --session 5   # 只同步第 5 會期
uv run python manage.py sync_ly_records --term 11
uv run python manage.py compute_profiles              # 同步完要重算，網站才看得到
```

- **會議**：`/meets` 的「院會」「委員會」「聯席會議」（聯席會議是另一個會議種類；存成委員會，單位是參加的全部委員會）。每個會議代碼一筆：一場會議可以開好幾天，算一場，出席名單上有他就算出席那一場。**出席名單以「議事錄」的出席委員為準**（正式紀錄；議事錄的「列席委員」——不是那個委員會的人——不算）。院會「會議資料」每一天的出席委員不是簽到：院會-11-5-2 每天都是 114 人，把議事錄寫著請假的 7 位與 2026-04-22 才到職的委員都列了進去（議事錄是 106 人），所以只有還沒有議事錄時才退回每一天的名單；不管用哪一份，議事錄的「請假委員」一律扣掉。LYAPI 的委員會「會議資料」沒有出席名單（2026-10 實測，歷屆都是），只能等議事錄。還沒有議事錄的會議，出席是「不知道」，不算進任何人的分母。全院委員會、公聽會、黨團協商、考察不算。經費稽核委員會的會議在 LYAPI 標成會期 0，對不到會期，不收（報告會舉例列出）。
- **議案**：`/bills?提案來源=委員提案`：主提案人、連署人、議案狀態、提案日期、議事網連結。**一件提案算在一讀那一次院會的會期**（「會議代碼」，例如「院會-11-1-10」），不用「會期」欄位——那是最新進度的會期：第 1 會期提、第 5 會期撤案的案子寫 5（第 11 屆 7,402 件裡有 176 件不同）。LYAPI 的會期篩選也是看最新進度，所以議案抓整屆（只同步一個會期時，抓最新進度在那個會期以後的）、在這裡篩。連署人在清單加 `output_fields=連署人` 就拿得到，翻完全部委員提案（第 11 屆十來頁）就有每一件的連署人，不必逐人逐會期查 `連署人=<姓名>`（那要上百個請求；實測兩種做法的件數相同）。
- **表決**：`/votes`（第 11 屆全部是記名表決）：每位委員的贊成、反對、棄權。`/votes` 不支援用會期篩選，`--session` 時整屆抓回來在這裡篩。表決時間有幾筆沒有年（「中華民國年1月21日」），用那場會議的日期補；也有年份寫錯的（1150601_00002_718 寫「中華民國114年1月2日」，院會-11-4-16 卻開在 2026-01-02 與 01-06）：原文的日期不在會議第一天到最後一天的隔天（過了午夜）之間，就當年份打錯，改用會議裡同月同日的那一天，沒有就用會議第一天的年份（跟沒有年的一樣）。一張記名的票都沒有的表決（第 11 屆有一筆：投票委員是空的）照樣存、報告會點出來，但那是「不知道誰投了什麼」，不算進任何人的投票出席率（跟還沒有出席紀錄的會議一樣）。
- 一秒一個請求、429 退避（伺服器給 `Retry-After` 就照它）。**全部抓完才寫、在同一個 transaction 裡寫**：任何一頁失敗、或翻完的筆數比 LYAPI 說的少（翻頁途中資料有變動），整次失敗、資料庫不動、指令以非零結束，下次排程再來。以唯一鍵（會議代碼、議案編號、表決代碼）upsert，重跑是安全的；同步的範圍（整屆或那個會期）裡 LYAPI 已經沒有的紀錄一起刪掉——LYAPI 改了代碼的那一筆才不會被算兩次（這次一筆都沒抓到的種類不刪，多半是 LYAPI 出了狀況）。委員提案按 LYAPI 的「會期」分批抓：一次查詢最多翻到第 10,000 筆（再翻回 413），第 11 屆的委員提案到屆末會超過。
- **會期**：每筆紀錄的「第{屆}屆第{會期}會期」就是第 1 步的會期；還沒有就建立。涵蓋範圍（起訖）仍以文章為準，沒有文章的會期留空。會期超出 1～8 的是 LYAPI 的資料錯誤，不收。
- **名字**：比對一律去空白、去間隔號（`ly_records.name_key`）：會議資料寫「伍麗華Saidhai Tahovecahe」，名冊與表決寫「伍麗華Saidhai‧Tahovecahe」。報告會列出對不到任何一段立法院任期的姓名（黨團提案的「…立法院黨團」不算）；先跑 `sync_members`，還對不到就是寫法不同，到 admin 核對任期的名字。
- **黨團**：`sync_members` 把 LYAPI 名冊的「黨團」存進任期的 `caucus`（「0無」存成空字串）。黨團不一定等於政黨：第 11 屆有 2 位無黨籍參加國民黨團。
- **排程**：`run_scheduler` 每週日 03:30 依序跑 `sync_members`、`sync_ly_records`、`sync_negotiations`、`compute_profiles`，每一步各包各的，前一步失敗後一步照跑。

### 黨團協商（`articles/negotiation_source.py`，指令 `sync_negotiations`）

```bash
uv run python manage.py sync_negotiations   # 要在 sync_ly_records 之後；第一次約十分鐘（逐字紀錄一場一個請求），之後只抓新的
```

協商場次、公報逐字紀錄，並把記名表決接回法案（`LyVote.law`）。網站 `/negotiations` 用的，不影響人物側寫，也不打模型。

- **接回法案寧可留空、不能接錯**：只用三條路——議題開頭的法名；議題的「討論事項第 N 案」查同一場會議的案由；只寫條次的用公報位置，而且那一案裡沒有任何表決跟它矛盾。理由與實測到的錯誤寫在模組開頭。第 11 屆 1,370 次裡接得上約三成，其餘多半是預算、議程與復議。
- **新法草案的名稱**：各黨團常常各取一個名字，併案審查的一律換成官方的法律名稱。
- **三讀**是段落標記與院會「三讀法案」清單的聯集，兩邊各有缺漏。
- 場次與連結全部抓完才寫；逐字紀錄存好一場算一場，中途失敗或筆數不足的下次再抓。

### 指標（區塊 `chamber`「院內紀錄」）

都以「該會期、他在任期間」為準：任期是名冊的到職日、離職日。中途遞補、中途離職的人，不在任的那幾場會議、那幾次表決不算進分母。院會多半開兩、三天（週五、下週二）：會議的任何一天他在任，那一場就是他在任期間的會議（週一到職、簽了週二的到，那一場算出席）。母體＝任期跟這個會期的紀錄期間（會議與表決的最早到最晚；剛開議、還沒有會議與表決的會期用提案日期）有重疊的立委。提案日期不算進期間：休會期間提、或卡在程序委員會的案子，提案日期可能比一讀早好幾個月，算進去的話早就離職的人也會跑進這個會期的母體。百分位、最小樣本（n < 5 不給百分位）、同儕不足 5 人誰都不比，都跟投入量一樣。

| 指標 | 公式 | n | 最小樣本 |
|---|---|---|---|
| 院會出席率 `plenary_attendance` | 出席的院會 ÷ 在任期間、有出席紀錄的院會 × 100（%） | 分母（場） | 套 |
| 委員會出席率 `committee_attendance` | 出席的「他那個會期所屬委員會」的會議 ÷ 那些會議 × 100（%）；聯席會議只要單位裡有他的委員會就算。名冊上沒有他這個會期的委員會（中途離職的人常常沒有）時沒有值，API 的 `reason` 是 `no_committee_data` | 分母（場） | 套 |
| 主提案數 `bills_proposed` | 他是提案人的委員提案件數 | 同值 | 不套 |
| 連署數 `bills_cosigned` | 他是連署人的件數 | 同值 | 不套 |
| 三讀數 `bills_passed` | 他主提案、議案狀態含「三讀」的件數（「審查完畢(三讀)」也算） | 同值 | 不套 |
| 投票出席率 `vote_participation` | 他有投票的記名表決 ÷ 在任期間的記名表決 × 100（%） | 分母（次） | 套 |
| 與所屬黨團一致率 `caucus_agreement` | 他的票跟所屬黨團多數相同的表決 ÷ 他有投票、而且黨團有多數的表決 × 100（%） | 分母（次） | 套 |
| 跨黨投票數 `caucus_defections` | 他的票跟所屬黨團多數不同的表決數 | 同值 | 不套 |

- **黨團多數**：那次表決中，同黨團有投票的人裡票數最多的選項（贊成、反對、棄權）；並列就沒有多數，那次不算進一致率與跨黨投票。黨團看他「那一天」那段任期上的 `caucus`。**沒有參加黨團**的人，一致率與跨黨投票沒有值（n＝0），API 的 `reason` 是 `no_caucus`（compute 把他的跨黨投票數存成 null，有黨團、從不跨黨的人是 0）。
- 提案算在一讀的會期：休會期間提的案在下一個會期一讀。休會期間就離職的人不在下一個會期的母體裡，那幾件不會出現在任何人的側寫上（他在那個會期不是立委）。
- 只有院內紀錄、還沒有任何文章的會期（例如剛開議的），側寫只給 `chamber` 區塊：投入量不是 0，是沒有資料。
- 不加總、不排名照舊。出席、投票多不代表比較好，跟黨團不一致也不代表好或壞。
- 提案組還有第九張卡「提案與質詢一致率」：要用到模型，另有門檻，見下面「人物側寫：提案與質詢一致率」。
- **限制**：院長、副院長主持院會、依慣例不投票，名冊上卻掛在一個委員會——他們的投票出席率與委員會出席率會接近 0（第 11 屆第 5 會期：韓國瑜 0% 與 2.9%）。LYAPI 名冊沒有職位，目前沒有排除，要在方法頁說明。名冊只給現在的黨團：同一段任期內換黨團（但沒有換黨）的人，以前的表決也用現在的黨團算；這一版之前就因為換黨切段、已經結束的舊任期沒有黨團資料，那段期間的表決不算進一致率與跨黨投票。院內紀錄的清單是即時算的、指標是重算時存的：同步之後到下一次重算之間（每週日同步完會立刻重算），清單筆數可能跟指標差幾筆。LYAPI 的紀錄有延遲（委員會的議事錄常晚好幾週）。

### 紀錄清單（證據）

`GET /api/people/{id}/records?session=&kind=`：一個人、一個會期、一類紀錄，新的在前。每個院內紀錄指標的 `evidence_url` 是網站的 `/records/{person_id}?session={id}&kind=…`，網站照它呼叫這個端點。筆數 `count` 等於對應指標的 n 或值（兩邊用同一個 `chamber.SessionRecords` 算，測試逐人逐項驗）。

| kind | 對應指標 | 筆數等於 | 每筆附 |
|---|---|---|---|
| `plenary` | 院會出席率 | n | 會議代碼、日期、名稱、議事網的會議頁、`attended` |
| `committee` | 委員會出席率 | n | 同上 |
| `proposed` | 主提案數 | 值 | 議案編號、提案日期、名稱、議事網的議案頁、`status`、`proposers`；議案分類通過評估時另有 `topic`（`{key, label}`，沒分過類是 `null`） |
| `cosigned` | 連署數 | 值 | 同上 |
| `passed` | 三讀數 | 值 | 同上 |
| `votes` | 投票出席率 | n | 表決代碼、日期、表決議題、會議代碼、那場院會的會議頁、`vote`（他的票，沒投是 null）、`caucus_majority`（他黨團的多數，並列或沒有黨團是 null） |
| `caucus_votes` | 與所屬黨團一致率 | n | 同上 |
| `defections` | 跨黨投票數 | 值 | 同上 |

`caucus_votes`（他有投票、黨團有多數的表決）是設計列的七類之外加的：一致率的 n 跟投票出席率的 n 不一樣，沒有這一類就點不回「n 筆」。回應另有 `label`（這一類的名稱）、`indicator`（對應的指標 key）、`caucus`（他在這個會期的黨團，空字串是沒有）。人或會期不存在、不是立法院的會期、這個會期沒有他的院內紀錄：404；`kind` 打錯：422。

### 部署這一版之後

```bash
uv run python manage.py migrate
uv run python manage.py sync_members --source ly   # 補上黨團（不然要等週日）
uv run python manage.py sync_ly_records
uv run python manage.py compute_profiles
```

## 人物側寫：提案與質詢一致率（只有立法院）

設計見 `docs/superpowers/specs/2026-10-03-profile-proposal-alignment-design.md`。問的是「提的案跟問的事是不是同一個方向」：同一個會期裡，他**主提案**的領域分布跟他**質詢**的領域分布重疊多少。要替議案名稱分領域，而議題分類器只在質詢摘要上評估過，所以議案另有自己的標註集與門檻，**兩道門檻都過才計算**。

### 定義

- 提案的分布：他主提案、議案分類過（通過版本）的委員提案，各領域件數 ÷ 件數。提案算給誰、算在哪個會期，跟院內紀錄的主提案數同一套（`chamber.SessionRecords`）。
- 質詢的分布：議題分布的那一份（單獨發言、有摘要卡、通過版本分類的基礎文章，主領域）。
- 一致率 ＝ Σ 各領域 min(提案占比, 質詢占比) × 100（%）：兩個分布重疊的部分。完全一樣是 100%、完全沒有交集是 0%。例：提案財經 50%、衛福 50%，質詢財經 75%、勞動 25%：只有財經重疊，min(50%, 75%) ＝ 50%。用分數算再轉成小數，分布一樣的兩個人值就一樣。
- n ＝ 分過類的主提案件數，套最小樣本（n < 5 不給百分位）；質詢的基礎文章也要至少 5 篇，不夠就不給值（API 的 `reason` 是 `few_speeches`）。同儕是該會期兩邊樣本都夠的立委，不足 5 人誰都不比。
- 不是好壞：提案跟質詢方向不同可能是分工，不代表言行不一。

### 議案分類（`articles/bill_topics.py`）

- 沿用 GPU 的 `topic` 工作與 `topics.TOPICS` 的 12 個領域，送的文字是「議案名稱：<議案名稱>」（超過 4000 字截掉，公投案的主文整段都在名稱裡）。不送案由：議案清單裡沒有，要逐件查。
- 只分**有立委是主提案人**的委員提案（提案人對得到立法院的任期，名字比對同院內紀錄；黨團提案不分）。新的會期先分。
- 結果存在 `BillTopic`，連同 GPU 回來的 `classifier`。每週同步時議案名稱變了，那一件的 `BillTopic` 刪掉、下一輪重分（同步報告會列出件數）；人工標註不刪。
- 失敗處理同議題分類：失敗只記 log；GPU 連不上整輪停；開頭連續三件被拒（GPU 端還沒更新）也停；等 GPU 的時候名稱被改掉了，結果不存、下一輪重分。

```bash
uv run python manage.py classify_bill_topics                # 只分還沒有 BillTopic 的，上限 BILL_TOPIC_DAILY_LIMIT（預設 200）
uv run python manage.py classify_bill_topics --limit 50
uv run python manage.py classify_bill_topics --reclassify   # 連已經有的也重分：沒有的先、再來是分得最久的
```

排程：`run_scheduler` 每晚在判斷追問之後、重算之前跑一次（包在自己的 try 裡，失敗不影響重算）。

### 標註與評估

1. **抽樣**：從已同步、有立委主提案的委員提案（也就是會被分類的那一批）隨機抽，建立空白的 `BillTopicLabel`。已經抽過的不重抽，只補到 N 件；同樣的資料、同樣的種子抽到同樣的議案。

   ```bash
   uv run python manage.py sample_bill_topic_labels                  # 補到 20 件，種子 0
   uv run python manage.py sample_bill_topic_labels --count 30 --seed 7
   ```

2. **標註**：到 admin 的「議案議題標註」頁（`/admin/articles/billtopiclabel/`）。清單上直接顯示議案名稱（分類器讀到的就是這段文字）、會期與議事網的議案頁，主領域用下拉選單在清單上直接選，選完按最下面的「儲存」。這一頁**刻意不顯示模型的分類**（盲標），也不能手動新增。

3. **評估**：

   ```bash
   uv run python manage.py eval_bill_topics
   ```

   - 準確率 = 主領域相同的件數 ÷ 已標註件數（分類失敗的算錯）；通過 = 已標註至少 20 件、而且準確率 ≥ 80%。
   - 存一筆 `BillTopicEvaluation`，印出每一筆判錯的。一次評估裡分類器必須都一樣，不一樣就中止、什麼都不存；GPU 連不上也一樣。評估不會改動任何議案的 `BillTopic`。
   - 上線條件同議題分布：每個分類器只看**它自己最新的一次**評估，最新那次通過的分類器裡取評估得最晚的。上線的議案分類器因此換了，會立刻重算一次人物側寫；在 admin 刪掉通過的評估也一樣。

換模型或提示詞的順序同議題分布：先 `eval_bill_topics`，通過了再 `classify_bill_topics --reclassify --limit 100000`，最後 `compute_profiles`。

### 上線條件、指標與證據

- **兩道門檻都過**才算：立法院的議題分類（`eval_topics`，質詢摘要）與議案分類（`eval_bill_topics`）。兩個分類器的名字可以不同。任何一道沒過，就沒有一致率。
- 指標在 `chamber` 區塊、提案組（主提案、連署、三讀）的最後一張：`proposal_alignment`「提案與質詢一致率」（%），n 的單位是件，另有 `speech_n`（質詢的基礎文章數，卡片說明寫「提案 n 件、質詢 speech_n 篇」；其他指標是 `null`）。兩道門檻沒過時這張卡整個不出現。
- 存進 `ProfileStat` 時 `classifier` 記「議案分類器｜質詢分類器」，API 只在兩個都等於現在上線的版本時給這張卡：評估剛換版本、還沒重算的空窗裡，不把舊版本的數字掛上新版本的名字。
- 重算時一致率算不出來（例如 SD 卡上的 SQLite 鎖住）只少這一張卡，院內紀錄的另外八張照給；重算報告那個會期的一行會寫「提案與質詢一致率計算失敗」，下一次重算（每晚，或 `eval_bill_topics` 看到少了一致率列時）補回來。
- 只有院內紀錄、還沒有任何文章的會期，質詢是 0 篇：卡片照給，值是 `null`、`reason` 是 `few_speeches`。
- 證據網址是 `/records/{person_id}?session={id}&kind=proposed`：主提案清單上每件分過類的議案標出領域（`topic`），標了領域的筆數就是 n；回應另有 `bill_classifier`（`{name, accuracy, labeled, evaluated_at}`）。標領域只要議案分類通過就給，不看議題分類。
- **限制**：議案名稱很短，「○○法部分條文修正草案」只看得出是哪一部法；委員常一次提一系列同領域的案，提案的分布會被同一件事撐大；質詢只算有通過版本分類的單獨發言。

### 部署這一版之後

**先更新 GPU 主機**（認得 `topic` 工作；議題分布那一版已經更新過的就不必），再部署新聞服務。

```bash
uv run python manage.py migrate
uv run python manage.py classify_bill_topics --limit 100000   # 一屆七千多件，一件幾秒；不跑的話每晚的排程分批補完
uv run python manage.py sample_bill_topic_labels
# 到 admin 標完之後
uv run python manage.py eval_bill_topics
```

## API

| 端點 | 說明 |
|---|---|
| `GET /api/health` | 文章數（`articles`，含 YouTube 影片）與最新日期（`latest_date`，**只算議會的文章**）。`latest_date` 是監控夜間匯入有沒有停擺的訊號，手動加的影片（日期可以是「今天」或 `--date` 打的任何一天）不能讓它看起來是新的 |
| `GET /api/articles?date=&speaker=&q=&source=&party=&session=&solo=&has_brief=&topic=&page=&page_size=` | 已完成的文章清單。`session`（會期 id）、`solo=1`（只要單獨發言）、`has_brief=1`（只要有摘要卡）、`topic`（領域代碼，或 `any`＝哪個領域都可以）是側寫的證據篩選：證據網址查出來的篇數等於指標的 n。`topic` 只認各來源通過評估的那個分類器分出來的領域；打錯的代碼回 422。**省略 `source` 時只回議會的來源**，YouTube 影片要 `source=youtube`（`ly`、`tccc`、`ntpc`、`youtube`，其他回 422）；影片依加入的時間排（新的在前），不依它的上傳日期 |
| `GET /api/articles/{slug}` | 單篇，含摘要卡（`brief`：一句話、關鍵數字、要求與回應；GPU 端產不出來時為 `null`）、每段的條列與完整敘述、完整逐字稿。多人影片多三樣：`speakers`（每位的 `id`、`label`、`name`、`role`、`display`、`kind`、`seconds`、`turns`、`basis`、`flags`）、`diarization`（`status`、`warnings`、`requested_speakers`、`found_speakers`）與每段的 `points`（`speaker`、`display`、`start`、`text`）；文字裡的 `[[S1]]` 在這裡換成名字（`display`）。議會與單人影片是 `speakers: []`、`diarization: null`、`points: []`，文字一個字不變 |
| `GET /api/speakers?source=` | 委員與篇數（省略 `source` 只算議會；`source=youtube` 列頻道）；`person_id` 是同來源、同名任期所屬的人（查無任期為 `null`，頻道永遠是 `null`） |
| `GET /api/people/{person_id}/profile?source=&session=` | 人物側寫：一個會期的投入量與具體度，每項附 n、百分位、同儕人數與證據網址（網站的相對路徑）。那個來源有通過的議題評估時多一個 `topics` 區塊：`distribution`（12 個領域都列，依篇數由多到少、同數依領域表的順序；`share` 是 0～100）、`classifier`（`name`、`accuracy` 是 0～1、`labeled`、`evaluated_at`）。最後永遠有一個 `followup` 區塊（見「人物側寫：追問率」）。省略 `source` 用他最近一個有統計的會期的來源；省略 `session` 用他有發言的最近一個會期。沒有統計回 404。立法院同步過院內紀錄的會期多一個 `chamber` 區塊（見上面「院內紀錄」；議案分類與議題分類都通過時多一張 `proposal_alignment`，見「提案與質詢一致率」）；只算過院內紀錄的會期不給投入量與具體度 |
| `GET /api/people/{person_id}/records?session=&kind=` | 院內紀錄的證據清單（院會、委員會會議、主提案、連署、三讀、記名表決、黨團有多數的表決、跨黨投票），每筆附議事網連結；筆數等於對應指標的 n 或值。主提案清單在議案分類通過時每件標出領域（`topic`）並附 `bill_classifier` |
| `GET /api/caucus-votes?session=` | 黨團表決關係：最新一屆的記名表決（`session` 是第幾會期，省略是整屆）裡，各黨團兩兩都有立場的次數（`both`）、立場相同（`same`、`percent`）、一贊成一反對（`opposed`），與各黨團單獨提案時其他黨團的立場。黨團立場是當天在任成員過半數的投法（`yes`、`no`、`abstain`、`absent`；沒有過半是 `split`），跟側寫的黨團多數（只看有投票的人）不同。提案黨團從議題文字認（復議案算給動議的黨團，要求全案表決不算提案），聯合提案（`joint`）與認不出來的（`unattributed`）另計。沒有同步過表決回 404 |
| `GET /api/caucus-votes/items?session=&a=&b=&relation=&proposer=&stance=&page=` | 上面每個數字的證據清單，一頁 50 筆：`a`、`b`、`relation`（`both`、`same`、`opposed`）對應兩兩比較；`proposer` 加 `b`、`stance` 對應提案表。不認得的黨團回 404 |
| `GET /api/negotiations` | 最新一屆協商過的每一部法：協商場數、接得上的記名表決次數、起訖日期、院會階段（宣讀協商結論、三讀）、併案的其他草案名稱（`drafts`）。`without_law` 是沒有法律名稱的協商（預算、人事、決議案），`votes_linked` 是全部表決裡接得上法案的次數。沒有同步過回 404 |
| `GET /api/negotiations/law?name=` | 一部法的時間軸（舊的在前）：協商（各黨團發言段數；公報還沒出是 null）、院會（日期、階段、記名表決與各黨團立場），與這部法的兩兩比較 |
| `GET /api/negotiations/meeting?code=&caucus=&page=` | 一場協商的公報逐字紀錄，一頁 100 段；`caucus` 只看那個黨團的委員 |

清單裡每張卡片的 `teaser` 優先用摘要卡的一句話，沒有卡片才退回第一段的完整敘述。

摘要卡裡的關鍵數字若帶 `law` 與 `article`（GPU 端已確認講者自己講了法律名稱與條號），落地後會從 LYAPI 抓發言當天有效版本的條文原文，放進 `sources`：講者引的那一條，加上最多兩條「內文提到它」的罰則條文（委員說第 24 條，罰鍰其實在第 106 條）。LYAPI 取不到時文章照常發佈，只是沒有 `sources`。

圖片欄位回的是**相對路徑**（`/media/articles/<ivod_id>/<批次>/01.webp`），由前端接上自己的 API base——回絕對網址要猜對外主機名，在反向代理後面很容易猜錯。

## 部署到 Raspberry Pi

三個 unit 各自獨立，**名字不要重複**（前端那份文件用的是 `ly-news-web`）：

```ini
# /etc/systemd/system/ly-news-api.service
[Unit]
Description=立法院質詢摘要 API（Django）
After=network-online.target

[Service]
User=pi
WorkingDirectory=/home/pi/yt-downloader/services/news
Environment=DJANGO_SECRET_KEY=換成一串隨機字元
Environment=DJANGO_ALLOWED_HOSTS=localhost,127.0.0.1,pi.local
Environment=GPU_API_BASE=http://192.168.1.50:8800
ExecStart=/home/pi/.local/bin/uv run gunicorn newsroom.wsgi:application --bind 0.0.0.0:8000 --workers 2 --threads 2 --timeout 30
Restart=always

[Install]
WantedBy=multi-user.target
```

```ini
# /etc/systemd/system/ly-news-scheduler.service
[Unit]
Description=立法院質詢摘要每日匯入
After=ly-news-api.service

[Service]
User=pi
WorkingDirectory=/home/pi/yt-downloader/services/news
Environment=GPU_API_BASE=http://192.168.1.50:8800
ExecStart=/home/pi/.local/bin/uv run python manage.py run_scheduler
Restart=always

[Install]
WantedBy=multi-user.target
```

啟動前跑一次 `uv run python manage.py collectstatic --noinput`：admin 的 CSS／JS 由 WhiteNoise 從 `staticfiles/` 服務，不必再用 `runserver --insecure`。Docker 映像在建置時已經做了這一步。

對外流量真正碰到 Django 的是截圖（Cloudflare 把 `media/*` 轉到這裡）。`/media` 的回應帶 `Cache-Control: public, max-age=86400, immutable`（`DJANGO_MEDIA_CACHE_SECONDS` 可調，設 0 關掉）：每次重跑都寫進新的子資料夾、網址跟著換，所以同一個網址的內容永遠不變，Cloudflare 邊緣快取一天之後 Pi 幾乎不再被圖片打到。

## 架構

```
articles/
├─ models.py        實體：Article / Slide / Person / Membership / Session / ProfileStat / Topic / TopicLabel / TopicEvaluation / LyMeeting / LyBill / LyVote / BillTopic / BillTopicLabel / BillTopicEvaluation / FollowUp / FollowUpLabel / FollowUpEvaluation
├─ ivod_source.py   adapter：立法院開放資料
├─ youtube_source.py adapter：YouTube 的網址解析、oEmbed 與影片頁、預檢、頁數範圍（標準函式庫）
├─ gpu_client.py    adapter：GPU 主機上的摘要 API（含 `/capabilities`）
├─ speakers.py      [[Sn]] 記號換成名字、併人、給 API 的顯示規則（不碰資料庫）
├─ video_range.py   處理範圍（add_video --start/--end）：時間怎麼寫、什麼樣的範圍合理、跟影片長度怎麼對（純規則）
├─ speaker_result.py 多人結果的白名單清理與 check_speaker_result（落地前的契約檢查，含處理範圍的核對）
├─ speaker_labels.py label_video 的規則：名字、角色、併人、清除（全有或全無）
├─ speaker_sheet.py 說話者對照表、GPU 警告、重跑會丟掉的設定（add_video 與 label_video 共用）
├─ ingest.py        use case：發現 → 處理 → 落地（相依都用注入的）
├─ profiles.py      use case：會期解析、人物側寫指標的計算與快取
├─ topics.py        use case：政策領域、分類、標註集與評估、上線條件、委員會職掌
├─ ly_records.py    adapter：LYAPI 的會議出席、委員提案、記名表決（同步與寫入）
├─ chamber.py       use case：院內紀錄的指標與證據清單（含提案與質詢一致率）
├─ caucuses.py      use case：黨團表決關係（黨團立場、兩兩比較、提案黨團的辨認、證據清單）
├─ negotiation_source.py  adapter：LYAPI 的黨團協商與逐字紀錄、把表決接回法案（同步與寫入）
├─ negotiations.py  use case：黨團協商時間軸（協商、院會處理、記名表決）與逐字紀錄
├─ bill_topics.py   use case：議案分類、標註集與評估、上線條件（提案與質詢一致率用）
├─ followups.py     use case：期限換算、追問的候選與判斷、落地檢查、狀態、標註集與評估、上線條件
├─ api.py           presentation：django-ninja 端點
└─ management/commands/
   ├─ ingest_ivod.py    composition root：從 settings 組出 adapter 再注入
   ├─ add_video.py      手動加入 YouTube 影片
   ├─ label_video.py    替多人影片的說話者取名字、併人、抽查（不碰 GPU）
   ├─ remove_video.py   下架 YouTube 影片（文章與截圖檔案）
   ├─ compute_profiles.py
   ├─ sync_ly_records.py
   ├─ sync_negotiations.py
   ├─ classify_topics.py
   ├─ sample_topic_labels.py
   ├─ eval_topics.py
   ├─ check_followups.py
   ├─ sample_followup_labels.py
   ├─ eval_followups.py
   ├─ classify_bill_topics.py
   ├─ sample_bill_topic_labels.py
   ├─ eval_bill_topics.py
   ├─ backfill_meetings.py
   └─ run_scheduler.py
```

兩個 adapter 都可以注入替身，所以 `ingest.py` 的測試不碰網路。

## 測試

```bash
uv run python manage.py test articles
```

多人影片的契約範例 `articles/tests/fixtures/speaker_contract_v1.json` 與 GPU 端 `tests/slidebox_api/fixtures/speaker_contract_v1.json` 必須是同一份：兩邊的測試各自拿它當對方會送來／收到的樣子。兩個目錄在同一個 checkout 裡時，`test_speaker_contract` 會比對（換行符號不算分歧）；只有後端時跳過。所有測試都用假的 GPU 客戶端，不碰網路。
