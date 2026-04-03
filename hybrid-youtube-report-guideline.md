# 로컬 12B/14B + 상위 API 모델 하이브리드 파이프라인 지침

## 개요

고품질 유튜브 스크립트 분석/정리 결과를 얻으려면, **로컬 모델은 정보 손실 없이 구조화 추출**에 집중시키고, **상위 API 모델은 최종 문서화와 누락 검수**에 집중시키는 방식이 가장 안정적이다.

핵심 역할 분리는 아래와 같다.

- **로컬 모델**
  - 긴 스크립트를 청크 단위로 읽음
  - 각 청크에서 사실, 주장, 예시, 숫자, 경고, 결론, 맥락을 JSON으로 구조화
  - “좋은 문장”을 쓰려 하지 않고, 누락 없는 추출에 집중
- **상위 API 모델**
  - 로컬이 만든 구조화 결과를 받아 주제별 재구성
  - 3줄 핵심 요약 작성
  - 최종 Markdown 보고서 생성
  - 누락 검수 및 보강

---

## 1. 가장 중요한 원칙

좋은 결과를 내려면 다음 원칙을 지켜야 한다.

1. 로컬 모델에게는 **요약**이 아니라 **구조화된 정보 추출**만 맡긴다.
2. 최종 보고서 작성은 상위 API 모델이 맡는다.
3. 한 번에 통째로 요약하지 않고, **청크 분할 → 추출 → 통합 → 리라이트 → 누락 검수** 순서로 처리한다.
4. 최종 품질은 모델 크기뿐 아니라 **파이프라인 설계**에 크게 좌우된다.

---

## 2. 추천 아키텍처

### Stage A. 스크립트 정제

입력:
- 유튜브 제목
- URL
- 추출 날짜
- 전체 스크립트

처리:
- 불필요한 공백 제거
- 문장 경계 보정
- 가능하면 타임스탬프 보존
- 원문은 그대로 두고 별도 `normalized_text` 생성

산출물:
- `script/001 - 제목.md`
- `work/001.raw.json`

---

### Stage B. 로컬 1차 구조화 추출

긴 스크립트를 청크 단위로 나눈다.

권장값:
- 청크 크기: **2,000~4,000 토큰**
- 겹침: **10~15%**
- 긴 영상은 계층형 처리 고려

각 청크마다 로컬 모델이 아래 형태의 JSON만 출력하게 한다.

```json
{
  "chunk_id": "001-03",
  "main_topics": ["...", "..."],
  "claims": [
    {
      "topic": "...",
      "claim": "...",
      "why_important": "...",
      "how_or_features": ["...", "..."],
      "examples": ["..."],
      "numbers": ["..."],
      "warnings": ["..."],
      "source_span_hint": "대략 원문 위치나 첫 문장 일부"
    }
  ],
  "entities": ["..."],
  "terms_to_keep": ["..."],
  "open_questions": ["..."],
  "summary_3_lines_draft": ["...", "...", "..."]
}
```

이 단계의 목표:
- 예쁘게 쓰지 말 것
- 정보 누락 최소화
- 항목별로 구조화할 것
- 중복 허용
- 추론 최소화

---

### Stage C. 로컬 통합

청크별 JSON을 합쳐서 중간 지식 장부(ledger)를 만든다.

예시:

```json
{
  "video_id": "...",
  "title": "...",
  "topic_blocks": [
    {
      "topic": "...",
      "all_claims": [...],
      "merged_examples": [...],
      "merged_numbers": [...],
      "merged_warnings": [...]
    }
  ],
  "coverage_index": [
    "chunk 1 claim 2",
    "chunk 1 claim 5",
    "chunk 2 claim 1"
  ]
}
```

이 단계에서 하는 일:
- 같은 주제끼리 묶기
- 중복 claim 병합
- 숫자/예시/경고 따로 정리
- 각 정보가 어느 청크에서 왔는지 추적 가능하게 유지

`coverage_index`는 나중에 누락 검수의 핵심 근거가 된다.

---

### Stage D. 상위 API 모델 최종 리라이트

이 단계에서 비로소 읽기 좋은 문서를 만든다.

입력:
- 영상 메타데이터
- 전체 주제 블록
- coverage index
- 필요 시 원문 일부 발췌

출력:
- 3줄 핵심 요약
- 주제별 블록 정리
- 각 블록마다:
  - 무엇인지
  - 왜 중요한지
  - 어떻게 작동하는지 / 어떤 특징이 있는지
  - 필요한 경우 예시
- 누락 없는 최종 Markdown 보고서

---

### Stage E. 마지막 누락 검수

최종 보고서를 만든 뒤, ledger와 비교하여 누락된 claim이 있는지 다시 점검한다.

권장 절차:
1. 초안 생성
2. 누락 검수
3. 보강본 생성

즉, **초안 한 번으로 끝내지 않고 반드시 보강 패스**를 넣는다.

---

## 3. 추천 모델 조합

### 로컬 모델

Apple Silicon / MacBook Pro / 32GB 기준 추천:

- **Qwen2.5-14B-Instruct 4bit**
- **Gemma 3 12B IT 4bit**

권장 기준:
- 7B~8B: 짧은 영상 요약은 가능하지만 누락이 잦음
- 12B~14B: 전체 흐름 유지 + 주제별 블록화 + 세부 설명 가능
- 27B: 더 좋아질 수 있으나 32GB에서는 속도와 여유가 빡빡할 수 있음

### API 모델

정말 고품질이 필요하면:
- 최종 리라이트: 상위 모델
- 누락 검수: 동일 상위 모델 1회 추가

비용 절감이 필요하면:
- 로컬이 90% 정보 추출
- API는 문서화와 검수만 수행

---

## 4. 프롬프트 설계 지침

### 로컬 추출 프롬프트

```text
역할:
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
- 반드시 지정된 JSON만 출력
```

---

### API 최종 문서 프롬프트

```text
역할:
당신은 기술/지식 보고서 편집자다.

목표:
입력된 topic_blocks와 coverage_index를 바탕으로,
정보 누락 없이 읽기 좋은 Markdown 보고서를 작성한다.

반드시 포함:
1. 3줄 핵심 요약
2. 주제별 블록
3. 각 블록마다
   - 무엇인지
   - 왜 중요한지
   - 어떻게 작동하는지 또는 어떤 특징이 있는지
   - 필요한 경우 예시
4. 빠진 claim이 없도록 coverage를 최대한 반영
5. 원문에 없는 내용 추가 금지
```

---

### API 누락 검수 프롬프트

```text
다음 두 입력을 비교하라:
1. ledger
2. draft_report

작업:
- ledger에는 있는데 report에 빠진 핵심 claim을 모두 찾아라
- 빠진 항목만 목록으로 출력하라
- 그 다음 report에 자연스럽게 보강한 revised_report를 작성하라
```

---

## 5. 추천 코드 구조

```text
main.py
app/
  config.py
  models.py
  transcript.py
  normalize.py
  chunking.py
  local_extract.py
  merge_ledger.py
  api_rewrite.py
  coverage_check.py
  markdown_writer.py
  utils.py
script/
output/
work/
```

---

## 6. CLI 설계 예시

```bash
uv run main.py --mode script <url1> <url2>
uv run main.py --mode output --engine hybrid
```

추천 추가 옵션:

```bash
--local-model qwen
--local-model-id mlx-community/Qwen2.5-14B-Instruct-4bit
--api-provider openai
--api-model gpt-4.1
--chunk-tokens 3000
--overlap-tokens 300
--coverage-pass true
```

---

## 7. Apple Silicon에서는 MLX 우선 고려

Apple Silicon 환경이라면 `transformers + torch.mps`도 가능하지만, 이 유스케이스에서는 **MLX / MLX-LM 우선**이 더 적합하다.

이유:
- Apple Silicon 최적화
- 양자화 모델 사용 편의성
- 긴 프롬프트 재사용 시 prompt cache 활용 가능
- 32GB 환경에서 12B/14B 4bit 운용 현실적

---

## 8. 품질이 안 나오는 대표 원인

대표 원인은 보통 아래 셋이다.

1. 작은 모델로 한 번에 통요약
2. 로컬 모델에게 “좋은 글 작성”까지 맡김
3. 누락 검수 패스 없음

따라서 순서는 반드시 아래처럼 잡는 것이 좋다.

**추출 → 통합 → 리라이트 → 누락검수 → 보강**

---

## 9. 운영 규칙

### 짧은 영상
- 15분 이하
- 로컬 추출 1패스 + API 리라이트 1패스

### 중간 길이 영상
- 15~60분
- 로컬 청크 추출
- 로컬 ledger 병합
- API 리라이트
- API coverage check

### 긴 영상 / 인터뷰 / 강의
- 60분 이상
- 2단계 청크링
- 주제 인덱스 별도 생성
- API 초안
- API 누락 검수
- API 최종 보강

---

## 10. 최소 구현 순서

우선 아래 4개부터 붙이면 체감 품질이 크게 오른다.

1. `--engine hybrid`
2. `local_extract.py`
3. `merge_ledger.py`
4. `coverage_check.py`

---

## 11. 최종 결론

원하는 품질을 얻으려면 다음 구조가 가장 안정적이다.

- **로컬 12B/14B 4bit + MLX**
- **청크별 JSON 추출**
- **ledger 병합**
- **상위 API 모델로 Markdown 리라이트**
- **마지막 coverage check 1회**

이 구조가 “전체 맥락 파악 + 누락 최소화 + 읽기 좋은 결과물”의 균형이 가장 좋다.
