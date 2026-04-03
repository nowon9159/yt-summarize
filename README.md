# yt-summarize

YouTube 스크립트 전체 추출과 markdown 레포트 생성을 위한 Python CLI입니다.

## 디렉토리 규칙

- `script/`: 유튜브 스크립트 전체 출력본 저장
- `output/`: 분석 및 요약 레포트 저장

파일명은 모두 `001 - 영상 제목.md` 형식으로 넘버링됩니다.
레포트는 `001 - 영상 제목 - report.md` 형식으로 저장됩니다.

## 지원 기능

### 1) script 모드
- YouTube URL 1개 이상 입력 가능
- 영상 제목 기반 파일명 저장
- 추출 날짜 포함
- 전체 스크립트를 markdown으로 저장
- 자막 텍스트를 한국어 문장 흐름에 맞게 개행 보정

### 2) output 모드
- `script/` 폴더 전체 또는 특정 script 파일만 선택 분석
- 3 line key point 생성
- 주제별 블록 정리
- `무엇인지 → 왜 중요한지 → 어떻게/특징 → 예시/케이스` 구조로 정리
- markdown 레포트 저장

## 설치

```bash
cd yt-summarize
uv sync
```

## 실행 예시

### 스크립트 추출

```bash
uv run main.py --mode script "https://www.youtube.com/watch?v=VIDEO_ID_1" "https://www.youtube.com/watch?v=VIDEO_ID_2"
```

### 로컬 모델로 레포트 생성

```bash
uv run main.py --mode output --engine local
```

특정 모델 지정:

```bash
uv run main.py --mode output --engine local --model "Qwen/Qwen2.5-1.5B-Instruct"
```

### OpenAI 호환 API로 레포트 생성

```bash
export OPENAI_API_KEY="..."
uv run main.py --mode output --engine openai --openai-model "gpt-4.1-mini"
```

OpenRouter 등 base URL이 필요한 경우:

```bash
uv run main.py --mode output --engine openai --base-url "https://openrouter.ai/api/v1" --openai-model "openai/gpt-4.1-mini"
```

### Anthropic Claude로 레포트 생성

```bash
export ANTHROPIC_API_KEY="..."
uv run main.py --mode output --engine anthropic --anthropic-model "claude-3-7-sonnet-latest"
```

### 특정 script 파일만 레포트 생성

```bash
uv run main.py --mode output script/001\ -\ 영상\ 제목.md script/002\ -\ 다른\ 제목.md
```

## Apple Silicon(M4 포함) 메모

- 로컬 엔진은 CUDA가 아니라 `MPS`를 우선 사용합니다.
- `PYTORCH_ENABLE_MPS_FALLBACK=1`로 일부 미구현 연산은 CPU fallback을 허용합니다.
- Apple Silicon에서는 `transformers + PyTorch(MPS)` 조합으로 로컬 실행이 가능합니다.

## 환경변수

`.env.example` 참고:

```bash
cp .env.example .env
```

## 주의사항

- 유튜브에 자막이 없는 영상은 transcript 추출이 실패할 수 있습니다.
- 로컬 모델 품질보다 더 높은 커버리지가 필요하면 `--engine openai` 또는 `--engine anthropic` 사용을 권장합니다.
- 긴 영상은 output 생성 시간이 길어질 수 있습니다.
