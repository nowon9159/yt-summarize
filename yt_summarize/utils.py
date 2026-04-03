from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Iterable
from zoneinfo import ZoneInfo

KST = ZoneInfo("Asia/Seoul")


def now_kst() -> datetime:
    return datetime.now(tz=KST)


def ensure_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def sanitize_filename(value: str, max_length: int = 80) -> str:
    value = re.sub(r"[\\/:*?\"<>|]", " ", value)
    value = re.sub(r"\s+", " ", value).strip()
    value = re.sub(r"\.+$", "", value)
    if not value:
        value = "untitled"
    return value[:max_length].strip()


def detect_number_prefix(path: Path) -> int | None:
    match = re.match(r"^(\d{3})\b", path.stem)
    if match:
        return int(match.group(1))
    return None


def next_sequence_number(directory: Path) -> int:
    max_no = 0
    for path in directory.glob("*.md"):
        number = detect_number_prefix(path)
        if number is not None:
            max_no = max(max_no, number)
    return max_no + 1


def collapse_spaces(text: str) -> str:
    text = text.replace("\u200b", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def normalize_transcript_text(snippets: Iterable[str]) -> str:
    text = " ".join(part.strip() for part in snippets if part and part.strip())
    text = collapse_spaces(text)
    text = re.sub(r"\s+([,.!?])", r"\1", text)
    return text.strip()


def add_sentence_breaks(text: str) -> str:
    text = collapse_spaces(text)

    # Hard break after common punctuation.
    text = re.sub(r"(?<=[.!?])\s+", "\n", text)

    # Heuristic breaks for Korean sentence endings often seen in subtitles.
    text = re.sub(
        r"(?<=[가-힣])(습니다|니다|어요|아요|죠|요)(?=\s+[\"'“”‘’(\[A-Za-z가-힣0-9])",
        r"\1\n",
        text,
    )

    # Sometimes subtitles end with '다' without punctuation.
    text = re.sub(
        r"(?<=[가-힣])다(?=\s+[\"'“”‘’(\[A-Za-z가-힣0-9])",
        "다\n",
        text,
    )

    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def slugged_markdown_name(number: int, title: str, suffix: str = "") -> str:
    safe_title = sanitize_filename(title)
    tail = f" {suffix}".strip()
    if tail:
        return f"{number:03d} - {safe_title} - {tail}.md"
    return f"{number:03d} - {safe_title}.md"


def _tail_lines_within_budget(lines: list[str], max_chars: int) -> list[str]:
    if max_chars <= 0 or not lines:
        return []
    picked: list[str] = []
    total = 0
    for line in reversed(lines):
        add = len(line) + (1 if picked else 0)
        if total + add > max_chars and picked:
            break
        picked.insert(0, line)
        total += add
    return picked


def split_lines_into_chunks(
    text: str,
    max_chars: int = 4200,
    overlap_lines: int = 2,
    overlap_chars: int | None = None,
) -> list[str]:
    """줄 단위로 누적하다가 max_chars 초과 시 새 청크.

    overlap_chars 가 0보다 크면, 이전 청크 끝에서 문자 수 기준으로 겹침(권장 10~15%).
    overlap_chars 가 None 이면 overlap_lines 만큼만 줄 겹침(기존 동작).
    """
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return []

    use_char_overlap = overlap_chars is not None and overlap_chars > 0

    chunks: list[str] = []
    current: list[str] = []
    current_len = 0

    for line in lines:
        additional = len(line) + (1 if current else 0)
        if current and current_len + additional > max_chars:
            chunks.append("\n".join(current))
            if use_char_overlap:
                overlap = _tail_lines_within_budget(current, overlap_chars or 0)
            else:
                overlap = current[-overlap_lines:] if overlap_lines > 0 else []
            current = overlap.copy()
            current_len = len("\n".join(current)) if current else 0
        current.append(line)
        current_len += additional

    if current:
        chunks.append("\n".join(current))

    return chunks
