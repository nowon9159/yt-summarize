from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

from .env import (
    DEFAULT_PYTORCH_ENABLE_MPS_FALLBACK,
    ENV_ANTHROPIC_API_KEY,
    ENV_LLM_API_KEY,
    ENV_OPENAI_API_KEY,
    ENV_PYTORCH_ENABLE_MPS_FALLBACK,
)
from .transcript import extract_transcript_body
from .utils import detect_number_prefix, sanitize_filename, slugged_markdown_name, split_lines_into_chunks


REPORT_SYSTEM_PROMPT = """당신은 한국어 전문 리서치 에디터다.
주어진 유튜브 스크립트를 절대 누락 없이 정리해라.
출력은 반드시 markdown만 사용한다.
과장하지 말고, 원문에 없는 내용을 추정으로 추가하지 말라.
부동산·경제 맥락에서 '집을 사다'는 주택 매입을 뜻한다. '사기(詐欺)'로 읽지 말 것.
핵심 요구:
1) 3줄 요약
2) 주제별 블록 정리
3) 각 블록마다 '무엇인지 → 왜 중요한지 → 어떻게/특징 → 예시/케이스(있을 때만)' 순서 유지
4) 빠짐없이 포괄적으로 작성
5) 목록만 나열하지 말고 설명형 문장으로 정리"""


CHUNK_ANALYSIS_PROMPT = """다음은 유튜브 스크립트의 일부 구간이다.
이 구간에 나온 사실, 주장, 설명, 예시, 비교, 절차, 주의점, 결론을 빠짐없이 정리하라.
중복 표현은 줄여도 되지만 정보는 절대 누락하지 말라.

반드시 아래 markdown 형식으로만 답하라.

### 구간 핵심 내용
- ...

### 구간 세부 포인트
- ...
- ...
- ...

### 구간 예시/케이스
- 없으면 `- 없음`
"""


LOCAL_JSON_EXTRACT_SYSTEM = """역할:
당신은 요약가가 아니라 정보 추출기다.

목표:
주어진 유튜브 스크립트 청크에서 중요한 정보를 빠짐없이 구조화 JSON으로 추출한다.

규칙:
- 문체를 다듬지 말 것
- 정보 누락 금지
- 같은 내용이 겹쳐도 유지
- 추정하지 말 것
- 예시, 숫자, 경고, 비교, 조건, 예외를 별도 보존
- 한국어로 작성
- 반드시 지정 JSON만 출력 (설명 문장·마크다운 코드펜스 없이 순수 JSON 권장)

JSON 키 (모두 포함):
- chunk_id: 문자열
- main_topics: 문자열 배열
- claims: 객체 배열. 각 객체는 topic, claim, why_important, how_or_features(배열), examples(배열), numbers(배열), warnings(배열), source_span_hint
- entities, terms_to_keep, open_questions: 문자열 배열
- summary_3_lines_draft: 정확히 3개 문자열 배열"""


FINAL_REPORT_PROMPT = """다음은 유튜브 전체 스크립트를 여러 구간으로 나누어 분석한 메모다.
이 메모들을 합쳐서 완전한 최종 보고서를 작성하라.

반드시 아래 markdown 구조를 그대로 지켜라.

# {title}

## 3 Line Key Points
- 정확히 1줄
- 정확히 1줄
- 정확히 1줄

## 전체 개요
원문이 무엇을 말하는지 1~3문단으로 압축 정리.

## 주제별 정리
### 1. [주제명]
**무엇인지**  
설명

**왜 중요한지**  
설명

**어떻게 / 특징**  
설명

**예시 / 케이스**  
있으면 설명하고, 없으면 `해당 없음`이라고 쓸 것.

### 2. [주제명]
같은 형식 반복

## 빠짐없이 담은 세부 메모
- 중요한 사실/주장/비교/방법/주의점/결론을 가능한 한 빠짐없이 bullet로 정리

## 한 줄 결론
한 문장

주의:
- 원문 커버리지가 최우선이다.
- 주제 순서는 원문 흐름을 최대한 따른다.
- 중요한 숫자, 조건, 비교, 경고, 예시는 빼먹지 말라.
- markdown 외 텍스트 금지.

구간 메모:
{notes}
"""


@dataclass
class ReportConfig:
    engine: str = "local"
    model: str = "Qwen/Qwen2.5-7B-Instruct"
    openai_model: str = "gpt-4.1-mini"
    anthropic_model: str = "claude-3-7-sonnet-latest"
    base_url: str | None = None
    api_key: str | None = None
    max_chunk_chars: int = 4000
    max_new_tokens: int = 900
    temperature: float = 0.2
    # local 엔진 전용: transformers generate() 튜닝 (openai/anthropic 은 무시)
    local_top_p: float = 0.9
    local_repetition_penalty: float = 1.08
    local_top_k: int | None = 50
    # hybrid: 청크 문자 겹침 비율(약 0.10~0.15), API 누락 검수 패스, 로컬 JSON 추출 시 토큰 상한
    overlap_ratio: float = 0.12
    coverage_pass: bool = True
    extract_max_new_tokens: int | None = None
    work_dir: Path | None = None


class BaseReportEngine:
    def __init__(self, config: ReportConfig) -> None:
        self.config = config

    def generate_report(self, title: str, transcript_text: str) -> str:
        chunks = split_lines_into_chunks(transcript_text, max_chars=self.config.max_chunk_chars)
        if not chunks:
            raise ValueError("스크립트 본문이 비어 있습니다.")
        notes = []
        for idx, chunk in enumerate(chunks, start=1):
            notes.append(self.analyze_chunk(idx, len(chunks), chunk))
        merged_notes = "\n\n".join(notes)
        return self.synthesize_report(title=title, notes=merged_notes)

    def analyze_chunk(self, index: int, total: int, chunk_text: str) -> str:
        raise NotImplementedError

    def synthesize_report(self, title: str, notes: str) -> str:
        raise NotImplementedError


class OpenAICompatibleReportEngine(BaseReportEngine):
    def __init__(self, config: ReportConfig) -> None:
        super().__init__(config)
        api_key = config.api_key or os.getenv(ENV_OPENAI_API_KEY) or os.getenv(ENV_LLM_API_KEY)
        if not api_key:
            raise ValueError(f"{ENV_OPENAI_API_KEY} 또는 {ENV_LLM_API_KEY} 또는 --api-key 가 필요합니다.")
        kwargs = {"api_key": api_key}
        if config.base_url:
            kwargs["base_url"] = config.base_url
        from openai import OpenAI

        self.client = OpenAI(**kwargs)
        self.model = config.openai_model if config.engine == "openai" else config.model

    def _complete(self, prompt: str) -> str:
        return self._complete_with_system(REPORT_SYSTEM_PROMPT, prompt)

    def _complete_with_system(self, system: str, user: str) -> str:
        response = self.client.responses.create(
            model=self.model,
            temperature=self.config.temperature,
            input=[
                {"role": "system", "content": [{"type": "input_text", "text": system}]},
                {"role": "user", "content": [{"type": "input_text", "text": user}]},
            ],
            max_output_tokens=self.config.max_new_tokens,
        )
        return response.output_text.strip()

    def analyze_chunk(self, index: int, total: int, chunk_text: str) -> str:
        prompt = f"[전체 {total}개 구간 중 {index}번째]\n\n{CHUNK_ANALYSIS_PROMPT}\n\n[스크립트 구간]\n{chunk_text}"
        return f"## Chunk {index}\n\n{self._complete(prompt)}"

    def synthesize_report(self, title: str, notes: str) -> str:
        prompt = FINAL_REPORT_PROMPT.format(title=title, notes=notes)
        return self._complete(prompt)


class AnthropicReportEngine(BaseReportEngine):
    def __init__(self, config: ReportConfig) -> None:
        super().__init__(config)
        api_key = config.api_key or os.getenv(ENV_ANTHROPIC_API_KEY)
        if not api_key:
            raise ValueError(f"{ENV_ANTHROPIC_API_KEY} 또는 --api-key 가 필요합니다.")
        from anthropic import Anthropic

        self.client = Anthropic(api_key=api_key)
        self.model = config.anthropic_model

    def _complete(self, prompt: str) -> str:
        message = self.client.messages.create(
            model=self.model,
            system=REPORT_SYSTEM_PROMPT,
            temperature=self.config.temperature,
            max_tokens=self.config.max_new_tokens,
            messages=[{"role": "user", "content": prompt}],
        )
        parts = []
        for item in message.content:
            if getattr(item, "type", None) == "text":
                parts.append(item.text)
        return "\n".join(parts).strip()

    def analyze_chunk(self, index: int, total: int, chunk_text: str) -> str:
        prompt = f"[전체 {total}개 구간 중 {index}번째]\n\n{CHUNK_ANALYSIS_PROMPT}\n\n[스크립트 구간]\n{chunk_text}"
        return f"## Chunk {index}\n\n{self._complete(prompt)}"

    def synthesize_report(self, title: str, notes: str) -> str:
        prompt = FINAL_REPORT_PROMPT.format(title=title, notes=notes)
        return self._complete(prompt)


class LocalTransformersReportEngine(BaseReportEngine):
    """transformers 로컬 추론. 튜닝 순서 권장: 모델 크기 → temperature(0~0.3) → repetition_penalty → chunk 크기.

    - 작은 instruct(1.5B)는 환각·동음이의 반복이 잦으면 더 큰 Qwen2.5(3B/7B 등) 또는 temperature=0(탐욕) 시도.
    - 반복 문장만 도는 경우: repetition_penalty 1.1~1.15, top_p 0.85~0.95.
    - 맥락 끊김: max_chunk_chars 를 2500~3500으로 낮춰 구간 수를 늘리거나 max_new_tokens 상향.
    가중치 미세조정(LoRA)은 (스크립트, 요약) 쌍 데이터와 학습 루프가 별도로 필요하다.
    """

    def __init__(self, config: ReportConfig) -> None:
        super().__init__(config)

        os.environ.setdefault(ENV_PYTORCH_ENABLE_MPS_FALLBACK, DEFAULT_PYTORCH_ENABLE_MPS_FALLBACK)

        import torch
        from transformers import AutoModelForCausalLM, AutoTokenizer

        self.torch = torch
        self.device = self._pick_device(torch)
        self.dtype = torch.float16 if self.device in {"cuda", "mps"} else torch.float32
        self.tokenizer = AutoTokenizer.from_pretrained(config.model, trust_remote_code=True)
        self.model = AutoModelForCausalLM.from_pretrained(
            config.model,
            torch_dtype=self.dtype,
            trust_remote_code=True,
        )
        self.model.to(self.device)
        self.model.eval()

    @staticmethod
    def _pick_device(torch) -> str:
        if hasattr(torch.backends, "mps") and torch.backends.mps.is_available():
            return "mps"
        if torch.cuda.is_available():
            return "cuda"
        return "cpu"

    def _build_chat(self, prompt: str) -> str:
        messages = [
            {"role": "system", "content": REPORT_SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ]
        return self.tokenizer.apply_chat_template(
            messages,
            tokenize=False,
            add_generation_prompt=True,
        )

    def generate_with_system_user(self, system: str, user: str) -> str:
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        chat_text = self.tokenizer.apply_chat_template(
            messages,
            tokenize=False,
            add_generation_prompt=True,
        )
        model_inputs = self.tokenizer(chat_text, return_tensors="pt")
        model_inputs = {key: value.to(self.device) for key, value in model_inputs.items()}

        gen_kwargs: dict = {
            "max_new_tokens": self.config.max_new_tokens,
            "do_sample": self.config.temperature > 0,
            "repetition_penalty": self.config.local_repetition_penalty,
            "eos_token_id": self.tokenizer.eos_token_id,
            "pad_token_id": self.tokenizer.eos_token_id,
        }
        if self.config.temperature > 0:
            gen_kwargs["temperature"] = self.config.temperature
            gen_kwargs["top_p"] = self.config.local_top_p
            if self.config.local_top_k is not None:
                gen_kwargs["top_k"] = self.config.local_top_k

        with self.torch.no_grad():
            generated = self.model.generate(**model_inputs, **gen_kwargs)

        output_ids = generated[0][model_inputs["input_ids"].shape[1] :]
        text = self.tokenizer.decode(output_ids, skip_special_tokens=True).strip()
        return text

    def _complete(self, prompt: str) -> str:
        chat_text = self._build_chat(prompt)
        model_inputs = self.tokenizer(chat_text, return_tensors="pt")
        model_inputs = {key: value.to(self.device) for key, value in model_inputs.items()}

        gen_kwargs: dict = {
            "max_new_tokens": self.config.max_new_tokens,
            "do_sample": self.config.temperature > 0,
            "repetition_penalty": self.config.local_repetition_penalty,
            "eos_token_id": self.tokenizer.eos_token_id,
            "pad_token_id": self.tokenizer.eos_token_id,
        }
        if self.config.temperature > 0:
            gen_kwargs["temperature"] = self.config.temperature
            gen_kwargs["top_p"] = self.config.local_top_p
            if self.config.local_top_k is not None:
                gen_kwargs["top_k"] = self.config.local_top_k

        with self.torch.no_grad():
            generated = self.model.generate(**model_inputs, **gen_kwargs)

        output_ids = generated[0][model_inputs["input_ids"].shape[1] :]
        text = self.tokenizer.decode(output_ids, skip_special_tokens=True).strip()
        return text

    def analyze_chunk(self, index: int, total: int, chunk_text: str) -> str:
        prompt = f"[전체 {total}개 구간 중 {index}번째]\n\n{CHUNK_ANALYSIS_PROMPT}\n\n[스크립트 구간]\n{chunk_text}"
        return f"## Chunk {index}\n\n{self._complete(prompt)}"

    def synthesize_report(self, title: str, notes: str) -> str:
        prompt = FINAL_REPORT_PROMPT.format(title=title, notes=notes)
        return self._complete(prompt)


class ReportGenerator:
    def __init__(self, config: ReportConfig) -> None:
        self.config = config
        self.engine = self._build_engine(config)

    @staticmethod
    def _build_engine(config: ReportConfig) -> BaseReportEngine:
        if config.engine == "local":
            return LocalTransformersReportEngine(config)
        if config.engine == "openai":
            return OpenAICompatibleReportEngine(config)
        if config.engine == "anthropic":
            return AnthropicReportEngine(config)
        if config.engine == "hybrid":
            from .hybrid import HybridReportEngine

            return HybridReportEngine(config)
        raise ValueError(f"지원하지 않는 engine 입니다: {config.engine}")

    def generate_from_script_file(self, script_path: Path, output_dir: Path) -> Path:
        markdown_text = script_path.read_text(encoding="utf-8")
        title = self._extract_title(script_path, markdown_text)
        transcript_body = extract_transcript_body(markdown_text)
        number = detect_number_prefix(script_path) or 1

        if self.config.engine == "hybrid":
            from .hybrid import HybridReportEngine

            assert isinstance(self.engine, HybridReportEngine)
            self.engine.set_script_context(markdown_text, sequence_number=number)

        report_markdown = self.engine.generate_report(title=title, transcript_text=transcript_body)

        if self.config.engine == "hybrid" and self.config.work_dir:
            from .hybrid import HybridReportEngine, write_ledger_json

            if isinstance(self.engine, HybridReportEngine) and self.engine.last_ledger is not None:
                write_ledger_json(self.config.work_dir, number, title, self.engine.last_ledger)

        filename = slugged_markdown_name(number, title, suffix="report")
        output_path = output_dir / filename
        output_path.write_text(report_markdown.strip() + "\n", encoding="utf-8")
        return output_path

    @staticmethod
    def _extract_title(script_path: Path, markdown_text: str) -> str:
        match = re.search(r"^#\s+\d{3}\.\s+(.+)$", markdown_text, flags=re.MULTILINE)
        if match:
            return match.group(1).strip()
        stem = script_path.stem
        stem = re.sub(r"^\d{3}\s*-\s*", "", stem)
        stem = re.sub(r"\s*-\s*report$", "", stem, flags=re.IGNORECASE)
        return sanitize_filename(stem)


def render_manifest(paths: list[Path]) -> str:
    return json.dumps([str(path) for path in paths], ensure_ascii=False, indent=2)
