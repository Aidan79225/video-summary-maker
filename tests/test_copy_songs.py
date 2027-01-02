"""依序複製到隨身碟：順序、命名、失敗與取消的清理（用真實暫存資料夾）。"""
import os

import pytest

from musicbox.domain.entities import RenameItem, RenamePlan
from musicbox.domain.errors import DestinationHasSongs, OperationCancelled
from musicbox.infrastructure.filesystem_renamer import FilesystemGateway
from musicbox.usecases.copy_songs import CopySongsUseCase


class RecordingGateway(FilesystemGateway):
    def __init__(self):
        self.created: list[str] = []

    def copy_file(self, src, dst):
        self.created.append(os.path.basename(dst))
        super().copy_file(src, dst)


@pytest.fixture
def src(tmp_path):
    folder = tmp_path / "歌單"
    folder.mkdir()
    for n in ("a.mp3", "b.mp3", "c.mp3"):
        (folder / n).write_bytes(n.encode())
    return folder


@pytest.fixture
def usb(tmp_path):
    folder = tmp_path / "usb"
    folder.mkdir()
    return folder


def _plan(src):
    # 清單順序刻意和來源檔名順序不同
    return RenamePlan(str(src), (
        RenameItem("c.mp3", "01-c.mp3"),
        RenameItem("a.mp3", "02-a.mp3"),
        RenameItem("b.mp3", "03-b.mp3"),
    ))


def test_copies_straight_into_destination_in_list_order(src, usb):
    gw = RecordingGateway()
    in_order = CopySongsUseCase(gw).execute(_plan(src), str(usb))

    assert in_order is True
    assert gw.created == ["01-c.mp3", "02-a.mp3", "03-b.mp3"]
    assert sorted(os.listdir(usb)) == ["01-c.mp3", "02-a.mp3", "03-b.mp3"]
    assert (usb / "01-c.mp3").read_bytes() == b"c.mp3"
    assert sorted(os.listdir(src)) == ["a.mp3", "b.mp3", "c.mp3"]


@pytest.mark.parametrize("name", ["old.mp3", "old.WAV", "old.wma"])
def test_refuses_destination_that_already_has_songs(src, usb, name):
    (usb / name).write_bytes(b"old")
    with pytest.raises(DestinationHasSongs):
        CopySongsUseCase(FilesystemGateway()).execute(_plan(src), str(usb))
    assert os.listdir(usb) == [name]


def test_other_files_and_folders_on_the_drive_are_fine(src, usb):
    (usb / "readme.txt").write_bytes(b"hi")
    (usb / "System Volume Information").mkdir()
    CopySongsUseCase(FilesystemGateway()).execute(_plan(src), str(usb))
    assert len(os.listdir(usb)) == 5


def test_refuses_source_folder_as_destination(src):
    with pytest.raises(DestinationHasSongs):
        CopySongsUseCase(FilesystemGateway()).execute(_plan(src), str(src))
    assert sorted(os.listdir(src)) == ["a.mp3", "b.mp3", "c.mp3"]


def test_failure_removes_partial_copy_only(src, usb):
    (usb / "readme.txt").write_bytes(b"hi")
    (src / "b.mp3").unlink()
    with pytest.raises(OSError):
        CopySongsUseCase(FilesystemGateway()).execute(_plan(src), str(usb))
    assert os.listdir(usb) == ["readme.txt"]


def test_cancel_stops_and_removes_partial_copy(src, usb):
    gw = RecordingGateway()
    with pytest.raises(OperationCancelled):
        CopySongsUseCase(gw).execute(_plan(src), str(usb), is_cancelled=lambda: len(gw.created) >= 1)
    assert gw.created == ["01-c.mp3"]
    assert os.listdir(usb) == []


def test_reports_when_disk_order_differs(src, usb):
    """FAT 可能把新檔補進刪檔留下的空位；列出的順序不對就要回報。"""
    class Shuffled(FilesystemGateway):
        def list_files(self, folder):
            return list(reversed(super().list_files(folder)))

    assert CopySongsUseCase(Shuffled()).execute(_plan(src), str(usb)) is False


def test_reports_progress_to_completion(src, usb):
    seen = []
    CopySongsUseCase(FilesystemGateway()).execute(_plan(src), str(usb), lambda f, s: seen.append(f))
    assert seen == sorted(seen)
    assert seen[-1] == 1.0
