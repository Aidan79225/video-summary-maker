"""yt-dlp 選項的單元測試；不連網、不執行實際下載。"""
from __future__ import annotations

from musicbox.domain.entities import DownloadFormat, DownloadRequest
from musicbox.infrastructure.ytdlp_downloader import YtDlpDownloader


def _request(**kwargs) -> DownloadRequest:
    return DownloadRequest(
        url="https://youtu.be/example",
        fmt=kwargs.pop("fmt", DownloadFormat.MP3),
        output_dir="/out",
        **kwargs,
    )


def test_mp3_uses_loudnorm_at_requested_target():
    opts = YtDlpDownloader(ffmpeg_dir="/ffmpeg")._build_opts(
        _request(normalize_volume=True, target_lufs=-16.5)
    )
    assert opts["postprocessor_args"] == {
        "extractaudio+ffmpeg_o": [
            "-af",
            "loudnorm=I=-16.5:TP=-1.0:LRA=11",
        ],
    }


def test_mp3_can_disable_loudnorm():
    opts = YtDlpDownloader(ffmpeg_dir="/ffmpeg")._build_opts(
        _request(normalize_volume=False)
    )
    assert "postprocessor_args" not in opts


def test_mp4_never_gets_loudnorm_options():
    opts = YtDlpDownloader(ffmpeg_dir="/ffmpeg")._build_opts(
        _request(fmt=DownloadFormat.MP4, normalize_volume=True)
    )
    assert "postprocessor_args" not in opts
