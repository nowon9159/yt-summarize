"""로컬 JSON 추출 + API 리라이트 + 누락 검수(hybrid) 파이프라인.

로컬: transformers + MPS/CUDA/CPU (MLX-LM 미사용 시 동일 스택).
중간 산출물: work 디렉터리에 ledger JSON 저장.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .reporting import (
    FINAL_REPORT_PROMPT,
    LOCAL_JSON_EXTRACT_SYSTEM,
    BaseReportEngine,
    ReportConfig,
    LocalTransformersReportEngine,
    OpenAICompatibleReportEngine,
)
from .utils import split_lines_into_chunks


HYBRID_API_FINAL_SYSTEM = """당신은 기술/지식 보고서 편집자다.
입력된 ledger(JSON)는 유튜브 스크립트에서 추출한 구조화 정보다.
원문에 없는 사실·숫자·인과를 추가하지 말고, ledger와 coverage_index를 최대한 반영해 읽기 좋은 Markdown 보고서를 작성한다.
부동산·경제 맥락에서 '집을 사다'는 주택 매입을 뜻한다. '사기(詐欺)'로 읽지 말 것."""

HYBRID_COVERAGE_SYSTEM = """당신은 편집 검수자다.
ledger에 있는 핵심 claim이 최종 보고서에 빠졌는지 확인하고, 빠진 내용만 자연스럽게 보강한 전체 Markdown을 출력한다.
새로운 추정이나 원문에 없는 내용은 넣지 말 것."""


def parse_video_id_from_script(markdown: str) -> str:
    m = re.search(r"youtube\.com/watch\?v=([A-Za-z0-9_-]{6,})", markdown)
    if m:
        return m.group(1)
    m = re.search(r"youtu\.be/([A-Za-z0-9_-]{6,})", markdown)
    if m:
        return m.group(1)
    return "unknown"


def parse_json_object(raw: str) -> dict[str, Any]:
    text = raw.strip()
    if "```" in text:
        start = text.find("```")
        after = text[start + 3 :]
        if after.lower().startswith("json"):
            after = after[4:].lstrip("\n")
        end = after.rfind("```")
        if end != -1:
            text = after[:end].strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        pass
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(text[start : end + 1])
        except json.JSONDecodeError:
            pass
    return {
        "chunk_id": "parse-error",
        "main_topics": [],
        "claims": [],
        "entities": [],
        "terms_to_keep": [],
        "open_questions": [f"JSON 파싱 실패, 원문 일부: {text[:200]}"],
        "summary_3_lines_draft": ["", "", ""],
    }


def merge_ledger(
    chunk_docs: list[dict[str, Any]],
    *,
    video_id: str,
    title: str,
) -> dict[str, Any]:
    topic_blocks: dict[str, dict[str, Any]] = {}
    coverage_index: list[str] = []

    for doc in chunk_docs:
        cid = str(doc.get("chunk_id") or "?")
        claims = doc.get("claims") if isinstance(doc.get("claims"), list) else []
        for i, claim in enumerate(claims):
            if not isinstance(claim, dict):
                continue
            coverage_index.append(f"{cid} claim {i + 1}")
            topic = (claim.get("topic") or "기타").strip() or "기타"
            if topic not in topic_blocks:
                topic_blocks[topic] = {
                    "topic": topic,
                    "all_claims": [],
                    "merged_examples": [],
                    "merged_numbers": [],
                    "merged_warnings": [],
                }
            tb = topic_blocks[topic]
            tb["all_claims"].append(claim)
            for key, merged_key in (
                ("examples", "merged_examples"),
                ("numbers", "merged_numbers"),
                ("warnings", "merged_warnings"),
            ):
                vals = claim.get(key)
                if isinstance(vals, list):
                    tb[merged_key].extend(str(v) for v in vals if v is not None and str(v).strip())
                elif vals is not None and str(vals).strip():
                    tb[merged_key].append(str(vals))

    return {
        "video_id": video_id,
        "title": title,
        "raw_chunks": chunk_docs,
        "topic_blocks": list(topic_blocks.values()),
        "coverage_index": coverage_index,
    }


def _extract_max_tokens(config: ReportConfig) -> int:
    if config.extract_max_new_tokens is not None:
        return int(config.extract_max_new_tokens)
    return max(1200, config.max_new_tokens)


class HybridReportEngine(BaseReportEngine):
    """로컬: 청크별 JSON 추출 / API: 최종 Markdown + 선택적 커버리지 패스."""

    def __init__(self, config: ReportConfig) -> None:
        from dataclasses import replace

        super().__init__(config)
        self.local = LocalTransformersReportEngine(config)
        api_cfg = replace(config, engine="openai")
        self.api = OpenAICompatibleReportEngine(api_cfg)
        self.last_ledger: dict[str, Any] | None = None
        self.last_draft_report: str | None = None
        self._video_id: str = "unknown"
        self._sequence_number: int | None = None

    def set_script_context(self, markdown: str, sequence_number: int | None = None) -> None:
        self._video_id = parse_video_id_from_script(markdown)
        self._sequence_number = sequence_number

    def analyze_chunk(self, index: int, total: int, chunk_text: str) -> str:
        raise NotImplementedError("hybrid 엔진은 analyze_chunk를 사용하지 않습니다.")

    def synthesize_report(self, title: str, notes: str) -> str:
        raise NotImplementedError("hybrid 엔진은 synthesize_report를 사용하지 않습니다.")

    def generate_report(self, title: str, transcript_text: str) -> str:
        overlap_chars = int(self.config.max_chunk_chars * self.config.overlap_ratio)
        chunks = split_lines_into_chunks(
            transcript_text,
            max_chars=self.config.max_chunk_chars,
            overlap_chars=overlap_chars,
        )
        if not chunks:
            raise ValueError("스크립트 본문이 비어 있습니다.")

        chunk_docs: list[dict[str, Any]] = []
        extract_tokens = _extract_max_tokens(self.config)
        old_max = self.local.config.max_new_tokens
        self.local.config.max_new_tokens = extract_tokens
        try:
            base = self._sequence_number
            for idx, chunk in enumerate(chunks, start=1):
                if base is not None:
                    chunk_id = f"{base:03d}-{idx:02d}"
                else:
                    chunk_id = f"{idx:02d}"
                user = (
                    f"[전체 {len(chunks)}개 청크 중 {idx}번째]\n\n"
                    f'chunk_id는 반드시 "{chunk_id}" 로 설정하라.\n\n'
                    f"[스크립트 청크]\n{chunk}"
                )
                raw = self.local.generate_with_system_user(LOCAL_JSON_EXTRACT_SYSTEM, user)
                doc = parse_json_object(raw)
                doc.setdefault("chunk_id", chunk_id)
                chunk_docs.append(doc)
        finally:
            self.local.config.max_new_tokens = old_max

        video_id = self._video_id
        ledger = merge_ledger(chunk_docs, video_id=video_id, title=title)
        self.last_ledger = ledger

        ledger_json = json.dumps(ledger, ensure_ascii=False, indent=2)
        final_user_plain = (
            f"영상 제목: {title}\nvideo_id: {video_id}\n\n"
            f"다음은 추출된 ledger JSON이다.\n{ledger_json}\n\n"
            "위 정보를 모두 반영하여 최종 보고서 Markdown을 작성하라. "
            "아래 템플릿의 제목·섹션명·순서를 정확히 지켜라.\n\n"
            + FINAL_REPORT_PROMPT.format(
                title=title,
                notes="(ledger의 topic_blocks·claims·숫자·경고·예시를 빠짐없이 반영할 것)",
            )
        )

        draft = self.api._complete_with_system(HYBRID_API_FINAL_SYSTEM, final_user_plain)
        self.last_draft_report = draft

        if self.config.coverage_pass:
            cov_user = (
                "다음 [ledger JSON]과 [draft_report Markdown]을 비교하라.\n\n"
                "[ledger JSON]\n"
                f"{ledger_json}\n\n"
                "[draft_report]\n"
                f"{draft}\n\n"
                "ledger에 있으나 draft에 빠진 핵심 claim·숫자·경고·예시가 있으면 보강하고, "
                "전체를 한 번에 출력하는 revised_report Markdown만 작성하라. "
                "서두에 분석 설명을 달지 말고, 보고서 본문만 출력한다."
            )
            final = self.api._complete_with_system(HYBRID_COVERAGE_SYSTEM, cov_user)
            return final.strip()

        return draft.strip()


def write_ledger_json(work_dir: Path, number: int, title: str, ledger: dict[str, Any]) -> Path:
    from .utils import sanitize_filename

    safe = sanitize_filename(title)
    path = work_dir / f"{number:03d} - {safe} - ledger.json"
    work_dir.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(ledger, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path
