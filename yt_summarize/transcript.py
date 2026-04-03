from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable
from urllib.parse import parse_qs, urlparse

from .utils import add_sentence_breaks, normalize_transcript_text, now_kst, slugged_markdown_name


@dataclass
class VideoMetadata:
    title: str
    url: str
    video_id: str


@dataclass
class TranscriptResult:
    metadata: VideoMetadata
    extracted_at: str
    transcript_text: str
    transcript_language: str | None
    transcript_source: str


class TranscriptExtractor:
    def __init__(self) -> None:
        from youtube_transcript_api import YouTubeTranscriptApi

        self._api = YouTubeTranscriptApi()

    def extract(self, url: str) -> TranscriptResult:
        metadata = self._get_video_metadata(url)
        transcript, language_code, source = self._fetch_transcript(metadata.video_id)
        extracted_at = now_kst().strftime("%Y-%m-%d %H:%M:%S %Z")
        normalized = normalize_transcript_text(transcript)
        formatted = add_sentence_breaks(normalized)
        return TranscriptResult(
            metadata=metadata,
            extracted_at=extracted_at,
            transcript_text=formatted,
            transcript_language=language_code,
            transcript_source=source,
        )

    def _get_video_metadata(self, url: str) -> VideoMetadata:
        options = {
            "quiet": True,
            "skip_download": True,
            "extract_flat": False,
            "no_warnings": True,
        }
        import yt_dlp

        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(url, download=False)

        title = info.get("title") or self._extract_video_id(url)
        webpage_url = info.get("webpage_url") or url
        video_id = info.get("id") or self._extract_video_id(url)
        return VideoMetadata(title=title, url=webpage_url, video_id=video_id)

    def _fetch_transcript(self, video_id: str) -> tuple[list[str], str | None, str]:
        preferred_languages = ["ko", "en", "ja"]

        try:
            fetched = self._api.fetch(video_id, languages=preferred_languages)
            language_code = getattr(fetched, "language_code", None)
            return [snippet.text for snippet in fetched], language_code, "youtube-transcript-api.fetch"
        except Exception:
            transcript_list = self._api.list(video_id)
            transcript = None
            strategy = ""

            try:
                transcript = transcript_list.find_manually_created_transcript(preferred_languages)
                strategy = "manual transcript"
            except Exception:
                try:
                    transcript = transcript_list.find_generated_transcript(preferred_languages)
                    strategy = "auto-generated transcript"
                except Exception:
                    transcript = transcript_list.find_transcript(preferred_languages)
                    strategy = "preferred transcript"

            fetched = transcript.fetch()
            snippets = [snippet.text for snippet in fetched]
            return snippets, getattr(transcript, "language_code", None), strategy

    @staticmethod
    def _extract_video_id(url: str) -> str:
        parsed = urlparse(url)
        if parsed.hostname in {"youtu.be"}:
            return parsed.path.lstrip("/")
        if parsed.hostname and "youtube" in parsed.hostname:
            video_id = parse_qs(parsed.query).get("v")
            if video_id:
                return video_id[0]
            parts = [part for part in parsed.path.split("/") if part]
            if len(parts) >= 2 and parts[0] in {"shorts", "embed", "live"}:
                return parts[1]
        raise ValueError(f"유효한 YouTube URL에서 video id를 찾지 못했습니다: {url}")


def render_script_markdown(result: TranscriptResult, number: int) -> str:
    title = result.metadata.title
    lang = result.transcript_language or "unknown"
    return f"""# {number:03d}. {title}

- YouTube Link: {result.metadata.url}
- 추출 날짜: {result.extracted_at}
- 자막 언어: {lang}
- 추출 방식: {result.transcript_source}

## 스크립트 본문 전체

{result.transcript_text}
"""


def save_script_markdown(result: TranscriptResult, number: int, script_dir: Path) -> Path:
    output_path = script_dir / slugged_markdown_name(number, result.metadata.title)
    output_path.write_text(render_script_markdown(result, number), encoding="utf-8")
    return output_path


def extract_transcript_body(markdown_text: str) -> str:
    marker = "## 스크립트 본문 전체"
    if marker not in markdown_text:
        return markdown_text.strip()
    return markdown_text.split(marker, 1)[1].strip()


def iter_script_files(script_dir: Path, selected_paths: Iterable[str] | None = None) -> list[Path]:
    if selected_paths:
        return [Path(item).expanduser().resolve() for item in selected_paths]
    return sorted(script_dir.glob("*.md"))
