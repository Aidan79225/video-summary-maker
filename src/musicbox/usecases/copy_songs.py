"""依清單順序把歌曲逐首複製到隨身碟的 use case。

有些擴音機／車機不看檔名也不看標籤，只照檔案在磁碟目錄裡的先後播放，
所以這裡一首寫完才寫下一首，最後再核對磁碟上的實際順序。
"""
from __future__ import annotations

import os

from ..domain.entities import RenamePlan
from ..domain.errors import DestinationHasSongs, OperationCancelled
from ..domain.ports import CancelCheck, FileCopyGateway, ProgressCallback

# 播放器會播的格式；目的地已有這些檔案就不能保證順序
_SONG_EXTENSIONS = frozenset({".mp3", ".wav", ".wma"})


class CopySongsUseCase:
    def __init__(self, gateway: FileCopyGateway):
        self._gateway = gateway

    def execute(
        self,
        plan: RenamePlan,
        destination: str,
        progress: ProgressCallback | None = None,
        is_cancelled: CancelCheck | None = None,
    ) -> bool:
        """直接複製到 destination，檔名用計畫的新檔名；來源檔案不會改動。

        回傳磁碟上的實際順序是否與清單一致（FAT 可能把新檔補進刪檔留下的空位）。
        失敗或取消時刪掉這次已複製的部分。
        """
        cb: ProgressCallback = progress or (lambda frac, status: None)
        cancelled: CancelCheck = is_cancelled or (lambda: False)

        if any(
            os.path.splitext(f)[1].lower() in _SONG_EXTENSIONS
            for f in self._gateway.list_files(destination)
        ):
            raise DestinationHasSongs(f"「{destination}」裡已有歌曲，請先刪除再複製，否則順序會亂。")

        started: list[str] = []
        total = len(plan.items)
        try:
            for i, it in enumerate(plan.items):
                if cancelled():
                    raise OperationCancelled()
                cb(i / total, f"複製 {i + 1}/{total}：{it.new_name}")
                dst = os.path.join(destination, it.new_name)
                started.append(dst)
                self._gateway.copy_file(os.path.join(plan.folder, it.old_name), dst)
        except BaseException:
            self._gateway.remove_files(started)
            raise
        cb(1.0, f"完成，已依序複製 {total} 個檔案")

        expected = [it.new_name for it in plan.items]
        copied = set(expected)
        return [f for f in self._gateway.list_files(destination) if f in copied] == expected
