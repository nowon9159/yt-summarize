"""YouTube 스크립트 추출 및 레포트 생성 CLI.

사용법 요약:
  # 1) 유튜브에서 스크립트 추출 → ./script/ 아래 마크다운 저장
  python main.py --mode script <YouTube_URL> [YouTube_URL ...]

  # 2) 저장된 스크립트로 요약/레포트 생성 → ./output/ 아래 저장
  python main.py --mode output                    # script 폴더의 전체 파일 처리
  python main.py --mode output <script.md ...>    # 지정한 파일만 처리

  # 레포트 엔진 예시 (기본: local)
  python main.py --mode output --engine openai --openai-model gpt-4.1-mini
  python main.py --mode output --engine anthropic --anthropic-model claude-3-7-sonnet-latest
  python main.py --mode output --engine hybrid --openai-model gpt-4.1-mini  # 로컬 JSON 추출 + API 리라이트
  python main.py --mode output --engine openai --base-url <OpenAI_호환_URL> --api-key <키>

  # 기타: --max-chunk-chars, --max-new-tokens, --temperature 등은 --help 참고
  python main.py --help

환경: 프로젝트 루트의 .env 를 로드합니다 (API 키 등).
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

from dotenv import load_dotenv
from rich.console import Console
from rich.table import Table

from yt_summarize.env import (
    DEFAULT_YOUTUBE_SCRIPT_DELAY_SEC,
    ENV_YOUTUBE_SCRIPT_DELAY_SEC,
)
from yt_summarize.reporting import ReportConfig, ReportGenerator
from yt_summarize.transcript import TranscriptExtractor, iter_script_files, save_script_markdown
from yt_summarize.utils import ensure_dir, next_sequence_number

console = Console()
BASE_DIR = Path(__file__).resolve().parent
SCRIPT_DIR = BASE_DIR / "script"
OUTPUT_DIR = BASE_DIR / "output"
WORK_DIR = BASE_DIR / "work"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="YouTube 스크립트 추출 및 분석/요약 레포트 생성기"
    )
    parser.add_argument(
        "--mode",
        required=True,
        choices=["script", "output"],
        help="script: 유튜브 스크립트 추출, output: 스크립트 기반 레포트 생성",
    )
    parser.add_argument(
        "inputs",
        nargs="*",
        help="script 모드에서는 YouTube URL, output 모드에서는 선택적 script 파일 경로",
    )
    parser.add_argument(
        "--engine",
        default="local",
        choices=["local", "openai", "anthropic", "hybrid"],
        help="output 모드에서 사용할 레포트 생성 엔진 (hybrid: 로컬 JSON 추출 + OpenAI 리라이트·누락 검수)",
    )
    parser.add_argument(
        "--model",
        default="Qwen/Qwen2.5-7B-Instruct",
        help="local 엔진용 transformers 모델명",
    )
    parser.add_argument(
        "--openai-model",
        default="gpt-4.1-mini",
        help="openai 호환 엔진용 모델명",
    )
    parser.add_argument(
        "--anthropic-model",
        default="claude-3-7-sonnet-latest",
        help="anthropic 엔진용 모델명",
    )
    parser.add_argument(
        "--base-url",
        default=None,
        help="OpenAI 호환 API base URL (예: OpenRouter, Cursor compatible gateway 등)",
    )
    parser.add_argument(
        "--api-key",
        default=None,
        help="엔진별 API 키. 미입력 시 환경변수 사용",
    )
    parser.add_argument(
        "--max-chunk-chars",
        type=int,
        default=4000,
        help="레포트 생성 시 구간 분할 문자 수",
    )
    parser.add_argument(
        "--max-new-tokens",
        type=int,
        default=900,
        help="모델 1회 생성 최대 토큰 수",
    )
    parser.add_argument(
        "--temperature",
        type=float,
        default=0.2,
        help="모델 생성 temperature",
    )
    parser.add_argument(
        "--local-top-p",
        type=float,
        default=0.9,
        help="local 엔진만: 샘플링 시 nucleus top_p (temperature>0 일 때)",
    )
    parser.add_argument(
        "--local-repetition-penalty",
        type=float,
        default=1.08,
        help="local 엔진만: 반복 억제(보통 1.05~1.15, 높을수록 같은 표현 반복 감소)",
    )
    parser.add_argument(
        "--local-top-k",
        type=int,
        default=50,
        help="local 엔진만: 샘플링 시 top_k. 0이면 비활성화",
    )
    parser.add_argument(
        "--overlap-ratio",
        type=float,
        default=0.12,
        help="hybrid: 청크 간 문자 겹침 비율 (약 0.10~0.15 권장)",
    )
    parser.add_argument(
        "--no-coverage-pass",
        action="store_true",
        help="hybrid: 마지막 누락 검수·보강 패스 생략",
    )
    parser.add_argument(
        "--extract-max-new-tokens",
        type=int,
        default=None,
        help="hybrid: 청크 JSON 추출 시 max_new_tokens (미지정 시 max(1200, --max-new-tokens))",
    )
    return parser


def handle_script_mode(urls: list[str]) -> int:
    if not urls:
        console.print("[red]script 모드에서는 최소 1개 이상의 YouTube URL이 필요합니다.[/red]")
        return 1

    ensure_dir(SCRIPT_DIR)
    extractor = TranscriptExtractor()
    next_no = next_sequence_number(SCRIPT_DIR)
    saved_paths: list[Path] = []
    skipped = 0
    delay_raw = os.environ.get(
        ENV_YOUTUBE_SCRIPT_DELAY_SEC,
        str(DEFAULT_YOUTUBE_SCRIPT_DELAY_SEC),
    ) or str(DEFAULT_YOUTUBE_SCRIPT_DELAY_SEC)
    delay_sec = float(delay_raw)

    for i, url in enumerate(urls):
        console.print(f"[cyan]추출 중:[/cyan] {url}")
        try:
            result = extractor.extract(url)
        except Exception as exc:  # noqa: BLE001 — 멤버 전용·비공개·자막 없음 등
            console.print(f"[yellow]건너뜀:[/yellow] {exc}")
            skipped += 1
        else:
            output_path = save_script_markdown(result, next_no, SCRIPT_DIR)
            saved_paths.append(output_path)
            console.print(f"[green]저장 완료:[/green] {output_path.name}")
            next_no += 1
        if delay_sec > 0 and i + 1 < len(urls):
            time.sleep(delay_sec)

    print_summary_table(saved_paths, title="script 결과")
    if skipped:
        console.print(f"[yellow]건너뜀 {skipped}건[/yellow]")
    if not saved_paths:
        console.print("[red]저장된 스크립트가 없습니다.[/red]")
        return 1
    return 0


def handle_output_mode(args: argparse.Namespace) -> int:
    ensure_dir(SCRIPT_DIR)
    ensure_dir(OUTPUT_DIR)
    if args.engine == "hybrid":
        ensure_dir(WORK_DIR)
    script_files = iter_script_files(SCRIPT_DIR, args.inputs or None)

    if not script_files:
        console.print("[red]분석할 script 파일이 없습니다. 먼저 --mode script 로 추출하세요.[/red]")
        return 1

    config = ReportConfig(
        engine=args.engine,
        model=args.model,
        openai_model=args.openai_model,
        anthropic_model=args.anthropic_model,
        base_url=args.base_url,
        api_key=args.api_key,
        max_chunk_chars=args.max_chunk_chars,
        max_new_tokens=args.max_new_tokens,
        temperature=args.temperature,
        local_top_p=args.local_top_p,
        local_repetition_penalty=args.local_repetition_penalty,
        local_top_k=None if args.local_top_k == 0 else args.local_top_k,
        overlap_ratio=args.overlap_ratio,
        coverage_pass=not args.no_coverage_pass,
        extract_max_new_tokens=args.extract_max_new_tokens,
        work_dir=WORK_DIR if args.engine == "hybrid" else None,
    )
    generator = ReportGenerator(config)
    saved_paths: list[Path] = []

    for path in script_files:
        console.print(f"[cyan]레포트 생성 중:[/cyan] {path.name}")
        output_path = generator.generate_from_script_file(path, OUTPUT_DIR)
        saved_paths.append(output_path)
        console.print(f"[green]저장 완료:[/green] {output_path.name}")

    print_summary_table(saved_paths, title="output 결과")
    return 0


def print_summary_table(paths: list[Path], title: str) -> None:
    table = Table(title=title)
    table.add_column("No.", justify="right")
    table.add_column("파일명")
    table.add_column("경로")
    for index, path in enumerate(paths, start=1):
        table.add_row(str(index), path.name, str(path))
    console.print(table)


def main() -> int:
    load_dotenv(BASE_DIR / ".env")
    parser = build_parser()
    args = parser.parse_args()

    try:
        if args.mode == "script":
            return handle_script_mode(args.inputs)
        if args.mode == "output":
            return handle_output_mode(args)
        parser.error(f"지원하지 않는 mode 입니다: {args.mode}")
        return 2
    except KeyboardInterrupt:
        console.print("[red]사용자에 의해 중단되었습니다.[/red]")
        return 130
    except Exception as exc:  # noqa: BLE001
        console.print(f"[red]오류:[/red] {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
