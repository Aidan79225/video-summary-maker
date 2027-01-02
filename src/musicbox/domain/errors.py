"""領域層例外。"""
from __future__ import annotations


class OperationCancelled(Exception):
    """使用者主動取消操作（例如中止下載）。"""


class DestinationHasSongs(Exception):
    """複製目的地已有歌曲；混著寫會打亂播放順序。"""
