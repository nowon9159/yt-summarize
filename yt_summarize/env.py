"""`.env` / 셸 환경 변수 키 이름과 기본값(비밀 값은 넣지 않음).

실제 값은 프로젝트 루트 `.env` 또는 환경 변수로만 설정한다.
"""

from __future__ import annotations

# --- YouTube / 스크립트 추출 (transcript, main) ---
ENV_YOUTUBE_COOKIES_FILE = "YOUTUBE_COOKIES_FILE"
"""Netscape `cookies.txt` 절대 경로. yt-dlp 메타·자막 요청에 사용."""

ENV_YOUTUBE_SCRIPT_DELAY_SEC = "YOUTUBE_SCRIPT_DELAY_SEC"
DEFAULT_YOUTUBE_SCRIPT_DELAY_SEC = 3.0
"""script 모드에서 URL 여러 개 처리 시, 다음 요청 전 대기 초. 429 완화."""

ENV_YOUTUBE_SUBTITLE_LANG_RETRY_DELAY_SEC = "YOUTUBE_SUBTITLE_LANG_RETRY_DELAY_SEC"
DEFAULT_YOUTUBE_SUBTITLE_LANG_RETRY_DELAY_SEC = 1.0
"""yt-dlp 자막 폴백에서 ko→en→ja 시도 간 대기 초."""

# --- API 키 (reporting) ---
ENV_OPENAI_API_KEY = "OPENAI_API_KEY"
ENV_LLM_API_KEY = "LLM_API_KEY"
"""OpenAI 호환 게이트웨이용 대체 키 이름."""

ENV_ANTHROPIC_API_KEY = "ANTHROPIC_API_KEY"

# --- PyTorch / 로컬 엔진 (reporting.LocalTransformersReportEngine) ---
ENV_PYTORCH_ENABLE_MPS_FALLBACK = "PYTORCH_ENABLE_MPS_FALLBACK"
DEFAULT_PYTORCH_ENABLE_MPS_FALLBACK = "1"
