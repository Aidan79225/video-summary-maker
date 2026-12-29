"""同步立法院的黨團協商（場次、公報逐字紀錄），並把記名表決接回法案。

    python manage.py sync_negotiations             # 這一屆（LY_TERM）
    python manage.py sync_negotiations --term 11

要在 sync_ly_records 之後跑：接的是資料庫裡已經有的表決。第一次要抓兩百多場逐字紀錄（一秒一個請求），之後
只抓新的。排程（run_scheduler）每週日跑一次；重跑是安全的。
"""
from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError

from articles.ly_records import RecordsUnavailable
from articles.negotiation_source import sync_negotiations


class Command(BaseCommand):
    help = "從 LYAPI 同步立法院的黨團協商與逐字紀錄，並把記名表決接回法案"

    def add_arguments(self, parser) -> None:
        parser.add_argument("--term", type=int, default=None, help="第幾屆（預設 LY_TERM）")

    def handle(self, *args, **options) -> None:
        try:
            report = sync_negotiations(term=options["term"])
        except RecordsUnavailable as e:
            raise CommandError(f"黨團協商這次沒有同步（資料庫沒有改動）：{e}") from e
        self.stdout.write(str(report))
