from __future__ import annotations

import http.cookiejar
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable
from urllib.parse import parse_qs, urlparse

from .env import (
    DEFAULT_YOUTUBE_SUBTITLE_LANG_RETRY_DELAY_SEC,
    ENV_YOUTUBE_COOKIES_FILE,
    ENV_YOUTUBE_SCRIPT_DELAY_SEC,
    ENV_YOUTUBE_SUBTITLE_LANG_RETRY_DELAY_SEC,
)
from .utils import add_sentence_breaks, normalize_transcript_text, now_kst, slugged_markdown_name

_PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _resolved_cookie_file_path() -> str:
    """``.env``의 상대 경로는 CWD가 아니라 프로젝트 루트 기준으로 본다."""
    raw = os.environ.get(ENV_YOUTUBE_COOKIES_FILE, "").strip()
    if not raw:
        return ""
    if os.path.isabs(raw):
        return raw
    return str((_PROJECT_ROOT / raw).resolve())


_HTTP_COOKIE_OPENER: urllib.request.OpenerDirector | None = None
_HTTP_COOKIE_OPENER_LOADED = False


def _get_http_cookie_opener() -> urllib.request.OpenerDirector | None:
    """브라우저 Netscape cookies.txt를 urllib 요청에도 씌운다 (yt-dlp와 동일 파일)."""
    global _HTTP_COOKIE_OPENER, _HTTP_COOKIE_OPENER_LOADED
    if _HTTP_COOKIE_OPENER_LOADED:
        return _HTTP_COOKIE_OPENER
    _HTTP_COOKIE_OPENER_LOADED = True
    p = _resolved_cookie_file_path()
    if not p or not os.path.isfile(p):
        return None
    try:
        jar = http.cookiejar.MozillaCookieJar(p)
        jar.load(ignore_discard=True, ignore_expires=True)
        _HTTP_COOKIE_OPENER = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        return _HTTP_COOKIE_OPENER
    except Exception:
        return None


def _is_http_429(exc: BaseException) -> bool:
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code == 429
    s = str(exc)
    return "429" in s and "Too Many Requests" in s


def _ytdlp_cookie_options() -> dict:
    """브라우저에서 내보낸 Netscape cookies.txt 경로. IP/로그인 차단 완화에 사용."""
    p = _resolved_cookie_file_path()
    if p and os.path.isfile(p):
        return {"cookiefile": p}
    return {}


def _ytdlp_info_only_options() -> dict:
    """``extract_info(..., download=False)`` 전용.

    쿠키·지역·연령 제한 등으로 **가용 스트림 목록이 비거나** 기본 포맷이 맞지 않으면
    yt-dlp가 ``Requested format is not available`` 로 중단한다. 영상은 받지 않고 자막
    메타만 필요하므로 ``ignore_no_formats_error`` 로 포맷 단계 오류를 무시한다.
    """
    base: dict = {
        "no_config": True,
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "ignore_no_formats_error": True,
    }
    base.update(_ytdlp_cookie_options())
    return base


def canonical_youtube_watch_url(url: str) -> str:
    """playlist/index/pp 등이 붙은 URL을 watch?v= 단일 영상 URL로 맞춘다.

    yt-dlp는 ``watch?v=A&list=...&index=k`` 형태에서 ``v``가 아니라 플레이리스트의
    k번째 항목을 집어 다른 영상(예: 멤버 전용) 메타를 가져오는 경우가 있어,
    브라우저와 동일하게 ``v``만 사용하도록 정규화한다.
    """
    raw = url.strip()
    parsed = urlparse(raw)
    host = (parsed.hostname or "").lower()
    if host == "youtu.be":
        vid = parsed.path.strip("/").split("/")[0]
        if vid:
            return f"https://www.youtube.com/watch?v={vid}"
        return raw
    if host and ("youtube.com" in host):
        qs = parse_qs(parsed.query)
        v = qs.get("v", [None])[0]
        if v:
            return f"https://www.youtube.com/watch?v={v}"
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) >= 2 and parts[0] in {"shorts", "embed", "live"}:
            return f"https://www.youtube.com/watch?v={parts[1]}"
    return raw


def _vtt_url_from_info(info: dict, lang: str) -> tuple[str, str] | None:
    """info['subtitles'] / ['automatic_captions'] 에서 해당 언어 VTT 직링크를 찾는다."""
    for bucket in (info.get("subtitles") or {}, info.get("automatic_captions") or {}):
        keys = [
            k
            for k in bucket
            if k == lang or k.startswith(f"{lang}-") or (k.split("-")[0] == lang)
        ]
        keys.sort(key=len)
        for key in keys:
            for fmt in bucket[key] or []:
                ext = (fmt.get("ext") or "").lower()
                url = fmt.get("url")
                if url and ext == "vtt":
                    return url, lang
    return None


def _http_get_text(url: str) -> str:
    """VTT URL GET. ``YOUTUBE_COOKIES_FILE``이 있으면 동일 쿠키를 붙인다."""
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:128.0) "
                "Gecko/20100101 Firefox/128.0"
            ),
            "Accept": "*/*",
        },
    )
    opener = _get_http_cookie_opener()
    open_fn = opener.open if opener else urllib.request.urlopen
    with open_fn(req, timeout=60) as resp:
        return resp.read().decode("utf-8", errors="replace")


def _vtt_text_via_ytdlp(ydl: object, vtt_url: str) -> str:
    """``YOUTUBE_COOKIES_FILE`` 등이 적용된 yt-dlp 세션으로 자막 본문을 받는다."""
    data = ydl.urlopen(vtt_url).read()
    return data.decode("utf-8", errors="replace")


def _vtt_fetch_with_429_retries(fetch: Callable[[], str], _label: str = "") -> str:
    """HTTP 429 시 재시도. 쿠키 미사용 시 YouTube가 거의 항상 동일 응답이라 재시도하지 않는다."""
    try:
        return fetch()
    except Exception as e:
        if not _is_http_429(e):
            raise
        if not _ytdlp_cookie_options():
            raise
        delay = 4
        time.sleep(delay)
        return fetch()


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
        url = canonical_youtube_watch_url(url)
        metadata = self._get_video_metadata(url)
        transcript, language_code, source = self._fetch_transcript(url, metadata.video_id)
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

    @staticmethod
    def _extract_video_id(url: str) -> str:
        parsed = urlparse(url)
        if parsed.hostname in {"youtu.be"}:
            return parsed.path.lstrip("/").split("/")[0]
        if parsed.hostname and "youtube" in parsed.hostname:
            video_id = parse_qs(parsed.query).get("v")
            if video_id:
                return video_id[0]
            parts = [part for part in parsed.path.split("/") if part]
            if len(parts) >= 2 and parts[0] in {"shorts", "embed", "live"}:
                return parts[1]
        raise ValueError(f"유효한 YouTube URL에서 video id를 찾지 못했습니다: {url}")

    def _get_video_metadata_oembed(self, url: str) -> VideoMetadata | None:
        """포맷 선택 없이 제목만 가져온다 (oEmbed)."""
        try:
            vid = self._extract_video_id(url)
        except ValueError:
            return None
        q = urllib.parse.urlencode({"url": url, "format": "json"})
        oembed_url = "https://www.youtube.com/oembed?" + q
        req = urllib.request.Request(
            oembed_url,
            headers={"User-Agent": "Mozilla/5.0 (compatible; yt-summarize/1.0)"},
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.load(resp)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            return None
        title = data.get("title") or vid
        return VideoMetadata(title=title, url=url, video_id=vid)

    def _get_video_metadata(self, url: str) -> VideoMetadata:
        o = self._get_video_metadata_oembed(url)
        if o is not None:
            return o

        options = {
            "extract_flat": False,
            **(_ytdlp_info_only_options()),
        }
        import yt_dlp

        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(url, download=False)

        title = info.get("title") or self._extract_video_id(url)
        webpage_url = info.get("webpage_url") or url
        video_id = info.get("id") or self._extract_video_id(url)
        return VideoMetadata(title=title, url=webpage_url, video_id=video_id)

    def _fetch_transcript_via_api(self, video_id: str, preferred_languages: list[str]) -> tuple[list[str], str | None, str]:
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

    def _fetch_transcript_via_ytdlp(self, page_url: str, preferred_languages: list[str]) -> tuple[list[str], str | None, str]:
        """``extract_info``로 VTT URL만 얻고, ``YoutubeDL.urlopen``으로 본문 수신(쿠키·세션 일치)."""
        import yt_dlp

        retry_raw = os.environ.get(
            ENV_YOUTUBE_SUBTITLE_LANG_RETRY_DELAY_SEC,
            str(DEFAULT_YOUTUBE_SUBTITLE_LANG_RETRY_DELAY_SEC),
        )
        retry_delay = float(retry_raw or "0")
        opts = _ytdlp_info_only_options()
        last_err: Exception | None = None

        with yt_dlp.YoutubeDL(opts) as ydl:
            try:
                info = ydl.extract_info(page_url, download=False)
            except Exception as e:
                raise RuntimeError(f"yt-dlp extract_info 실패: {e}") from e

            for attempt, lang in enumerate(preferred_languages):
                if attempt and retry_delay > 0:
                    time.sleep(retry_delay)
                picked = _vtt_url_from_info(info, lang)
                if picked is None:
                    last_err = RuntimeError(f"yt-dlp info에 언어 {lang!r} VTT URL이 없습니다.")
                    continue
                vtt_url, resolved = picked
                try:
                    raw = _vtt_fetch_with_429_retries(
                        lambda: _vtt_text_via_ytdlp(ydl, vtt_url),
                        "ydl.urlopen",
                    )
                except Exception as e1:
                    last_err = e1
                    try:
                        raw = _vtt_fetch_with_429_retries(
                            lambda: _http_get_text(vtt_url),
                            "urllib",
                        )
                    except Exception as e2:
                        last_err = e2
                        continue
                snippets = _vtt_to_snippets(raw)
                if not snippets:
                    last_err = RuntimeError(f"VTT 파싱 실패 (언어 {lang!r})")
                    continue
                return snippets, resolved, "yt-dlp subtitles (vtt url + ydl.urlopen)"

        if last_err:
            raise last_err
        raise RuntimeError("yt-dlp: 시도한 언어에서 자막을 가져오지 못했습니다.")

    def _fetch_transcript(self, page_url: str, video_id: str) -> tuple[list[str], str | None, str]:
        preferred_languages = ["ko", "en", "ja"]
        api_err: Exception | None = None
        try:
            return self._fetch_transcript_via_api(video_id, preferred_languages)
        except Exception as exc:
            api_err = exc
        try:
            return self._fetch_transcript_via_ytdlp(page_url, preferred_languages)
        except Exception as ytdlp_exc:
            api_name = type(api_err).__name__ if api_err else ""
            hint = ""
            if "429" in str(ytdlp_exc) or api_name in {"IpBlocked", "RequestBlocked"}:
                hint = (
                    f"\n\n[안내] IP/요청 제한 가능성: `.env`의 `{ENV_YOUTUBE_COOKIES_FILE}`에 "
                    f"브라우저에서 내보낸 Netscape cookies.txt 절대 경로를 넣고, "
                    f"여러 URL을 연속 처리할 때는 `{ENV_YOUTUBE_SCRIPT_DELAY_SEC}`(초)로 간격을 두세요."
                )
            msg = (
                f"youtube-transcript-api 실패: {api_err}\n"
                f"yt-dlp 자막 폴백 실패: {ytdlp_exc}"
                f"{hint}"
            )
            raise RuntimeError(msg) from ytdlp_exc


def _vtt_to_snippets(raw: str) -> list[str]:
    """WEBVTT에서 타임코드·태그를 제거하고 큐 단위 문자열 목록으로 만든다."""
    out: list[str] = []
    for block in raw.split("\n\n"):
        lines = [ln.rstrip() for ln in block.splitlines()]
        lines = [ln for ln in lines if ln.strip()]
        if not lines:
            continue
        if lines[0].startswith("WEBVTT") or lines[0].startswith("NOTE"):
            continue
        cue_lines: list[str] = []
        seen_arrow = False
        for line in lines:
            if "-->" in line:
                seen_arrow = True
                continue
            if not seen_arrow:
                continue
            s = line.strip()
            if s.isdigit():
                continue
            s = re.sub(r"<[^>]+>", "", s)
            if s:
                cue_lines.append(s)
        if cue_lines:
            out.append(" ".join(cue_lines))
    if not out:
        stripped = re.sub(r"<[^>]+>", "", raw)
        stripped = re.sub(r"\s+", " ", stripped).strip()
        if stripped:
            return [stripped]
    return out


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
