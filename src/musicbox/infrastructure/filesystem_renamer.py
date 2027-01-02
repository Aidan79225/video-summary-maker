"""FileSystemGateway 與 FileCopyGateway 的檔案系統實作。"""
from __future__ import annotations

import os
import shutil


class FilesystemGateway:
    def list_files(self, folder: str) -> list[str]:
        if not os.path.isdir(folder):
            return []
        return [
            f for f in os.listdir(folder)
            if os.path.isfile(os.path.join(folder, f))
        ]

    def rename(self, folder: str, src_name: str, dst_name: str) -> None:
        os.rename(os.path.join(folder, src_name), os.path.join(folder, dst_name))

    def copy_file(self, src: str, dst: str) -> None:
        with open(src, "rb") as fin, open(dst, "xb") as fout:
            shutil.copyfileobj(fin, fout, 1024 * 1024)
            fout.flush()
            os.fsync(fout.fileno())  # 隨身碟有寫入快取，寫完才算數

    def remove_files(self, paths: list[str]) -> None:
        for path in paths:
            try:
                os.remove(path)
            except OSError:
                pass
