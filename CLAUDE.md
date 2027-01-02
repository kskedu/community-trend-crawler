# community-trend-crawler

커뮤니티 사이트 인기글을 수집해 Supabase에 저장하는 크롤러.
GitHub Actions로 주기적 실행.

## 참조 워크플로우

이 프로젝트는 StartHub 서비스의 커뮤니티/키워드/뉴스 크롤러로 운영된다.
작업 승인, 검증, diff review-only, allowed files stage, commit/push 기준은 StartHub의 워크플로우 문서를 따른다.

- [../StartHub/docs/workflow/ai-workflow.md](../StartHub/docs/workflow/ai-workflow.md)
- [../StartHub/docs/workflow/ai-workflow-git.md](../StartHub/docs/workflow/ai-workflow-git.md)

단, 운영 DB 마이그레이션, 운영 데이터 삭제/복구, secret/env 변경, 외부 서비스 설정 변경은 별도 사용자 확인 후 진행한다.

## merge 전 운영 호환 검사 (2026-12-22 · 필수)

운영 runner 는 **Python 3.11**(crawl.yml·naver-press-popular.yml `python-version`)이다. 2026-12-22 15:17 KST
full 실행은 로컬 3.12 시험을 통과한 f-string(식 안 백슬래시)이 3.11 문법 오류라 import 단계에서 통째로 멈췄다(#67 → 교정 #70).
**merge 전에 운영과 같은 Python 으로** 다음을 돌린다(추가 CI 없음 · 로컬 수 초):

```
<python3.11> -m ops.preflight            # 버전 일치·전체 .py compile·진입점과 모든 모듈 import·사이트 모듈 불러오기 실패 0·고정 의존성 버전
<python3.11> -m ops.preflight --tests    # + 전체 시험(시험·코드 변경 PR)
```

- 다른 Python 으로 실행하면 종료 코드 2로 거부한다(3.12 통과는 운영 통과가 아니다). 전체 시험을 3.11·3.12 둘 다 돌릴 필요는 없다 — 3.11 한 번.
- 로컬 3.11: Homebrew `python@3.11` 로 venv 를 만들고 `pip install -r requirements-dev.txt -c constraints.txt`.
- **PR 본문 체크리스트**(`.github/pull_request_template.md`)에 preflight 결과(HEAD·Python·통과 줄)를 붙인다 — 결과 없는 crawler PR 은 merge 하지 않는다(MAIN GO 요청 때 함께 확인).

### 의존성 고정·갱신 (2026-12-22)

- 운영·로컬 모두 `pip install -r requirements.txt -c constraints.txt`. `constraints.txt` = 직접+간접 46개, 출처는 정상 운영 run 의 설치 목록(이력은 파일 머리말).
  고정 전에는 간접 의존성이 실행마다 그날 최신판이었다(12-22 확인: 3.12 로컬 soupsieve 2.9.1 ↔ 운영 4.1.6) — 코드 변경 없이 운영이 바뀔 수 있었다.
- 갱신(보안 패치·필요한 업데이트만): 3.11 새 venv → `requirements.txt` 만 설치(또는 해당 패키지만 올림) → `pip freeze` 로 `constraints.txt` 갱신 →
  `python -m ops.preflight --tests` 통과 → 머리말 「변경 이력」 에 날짜·패키지·사유 → PR(MAIN GO) → merge 뒤 첫 운영 실행 결과 확인.
  정기 점검은 별도 CI 없이 필요할 때 `pip list --outdated`(3.11 venv) 로 본다.
- `requirements-pg.txt`(psycopg 3.3.10 · 해시 고정)는 전용 DB 역할이 켜진 운영 실행만 설치한다. 로컬 preflight 에는 필요하다:
  `pip install --no-deps --only-binary :all: --require-hashes -r requirements-pg.txt`
- `requirements-dev.txt`(PyYAML)는 시험 전용이라 constraints 밖이다.

### 사이트 모듈 장애 격리 (2026-12-22)

`main.py` 는 사이트 스크래퍼·키워드 모듈을 `_load_sources` 로 **하나씩** 불러온다. 한 모듈의 문법·import·클래스·초기화
오류는 그 소스만 빼고(`SCRAPER_LOAD_FAILED`·`KEYWORD_LOAD_FAILED`) 나머지 사이트·키워드·뉴스는 수집·저장한다.

| 상황 | 실행 결과 |
|---|---|
| 정상 | `OK` |
| 사이트 응답 실패·빈 결과 | `PARTIAL`(종료 0) — 알림 단계에서는 정상(필수 저장 성공)으로 본다. 키워드 source 는 source 별 장애 알림. 커뮤니티 사이트는 결과 파일 `site_status` 로 알림 단계가 사이트별 **연속 실패 횟수**를 이어 세어(artifact `crawl-site-streak` 최신 1개 · 2일 보관) **3회에 처음 닿을 때 1회·3회 이상이던 사이트의 첫 성공 1회** Telegram. skipped 는 횟수 그대로 · 직전 기록을 못 읽으면 1부터 다시 센다(영구 누락 대신 늦거나 1회 중복) · DB 조회 없음 · 메뉴 자동 숨김 없음. 실패 사이트는 실행마다 `::warning title=community sites failed` · 알림에 원인(결과 파일 `site_error`: 접속 거부(403)·요청 제한(429)·연결/응답 시간 초과·사이트 서버 오류·빈 결과·코드 오류)과 이번 실행 DB 저장 정상 여부를 함께 표시(2026-12-23) |
| 사이트 모듈 불러오기 실패(코드 결함) | `FAILED`(종료 1) — **다른 사이트·키워드·뉴스는 수집·저장한 뒤** 실패로 끝내 기존 연속 실패·복구 알림을 탄다. 결과 파일 `load_failed` · `::error title=crawler module load failed` · 알림 문구에 모듈명 |
| 의도된 중단(`PAUSED_SCRAPERS`·키워드 `active=False`) | `skipped` — 실패가 아니다 |
| 필수 DB 저장 실패·DB 무응답 | `FAILED`(종료 1) |
| 공통 모듈(db·news·processor·config·models) 오류 | 실행 전체 실패(결과 파일 없음 → 알림 단계는 '원인 미상 실패'로 센다) — 성공으로 숨기지 않는다. 장애 알림 제목은 「크롤러 실행 오류(예외 타입 · DB 장애로 확인된 것 아님)」 — 타입 이름은 crawler step stderr 사본(`CRAWL_STDERR_PATH` · runner 임시 폴더 · 업로드 안 함) 끝에서만 읽는다 |

요청 timeout 은 사이트별 `REQUEST_TIMEOUT` 10초 × `RETRY_COUNT` 3회라 한 사이트 지연이 전체를 오래 막지 않는다(12-22 기준 최근 200회 실행 중앙 2.4분·90% 5.2분, job 한도 20분).

**요청 재시도 기준(2026-12-22 · `scrapers/retry.py` `retry_wait`)**: 403·404 등 4xx 는 다시 보내지 않는다(접근 제한 우회 없음) ·
429 는 `Retry-After`(초·HTTP 날짜, 없으면 5초)를 지켜 **1번만** 더 — 안내가 30초를 넘으면 그 사이트는 이번 수집을 포기하고 다음 정기 실행에 맡긴다 ·
연결 timeout 은 1번만 더 · 5xx·읽기 timeout·연결 끊김은 기존처럼 3회. 사이트 fetch(`scrapers/base.py`)·키워드 fetch(`keywords/base.py`·`nate.py`) 공통.

## 트리거 방식 (2026-05-05~, 2026-07 단일화)

정기 실행원은 **cron-job.org → GitHub `workflow_dispatch` API** 하나로 **단일화**한다.
GitHub Actions 무료 정시 cron 큐 지연(최대 3시간+) 회피가 도입 배경이다.

**2026-07 변경**: crawl.yml 의 GitHub 자체 `on.schedule`(`17`/`47`)을 **제거**했다.
cron-job.org 와 동일 :17/:47·동일 모드로 **이중 트리거**되어 news_top 을 연속 저장
(last-write-wins)·movement 왜곡·큐 적체를 유발했기 때문이다(실운영 재현). 이제
정기 실행은 cron-job.org 의 workflow_dispatch 만이 권위 실행원이다.

- **권위 정기 실행원 = cron-job.org**: 매시 KST HTTP POST → workflow_dispatch
  - **호출 endpoint**: `POST https://api.github.com/repos/kskedu/community-trend-crawler/actions/workflows/crawl.yml/dispatches`
  - **Headers**: `Authorization: Bearer <PAT>` + `Accept: application/vnd.github.v3+json` + `Content-Type: application/json`
  - **PAT**: classic, scopes: `repo` (private 레포)
  - **Body 계약(중요)**: **`:17` 호출 → `{"ref":"main","inputs":{"mode":"full"}}` / `:47` 호출 → `{"ref":"main","inputs":{"mode":"news_top_only"}}`**.
    - crawl.yml 은 `inputs.mode` 로만 모드를 판정한다(schedule 제거로 `github.event.schedule` 분기 소멸). mode 를 생략(`{"ref":"main"}`)하면 crawl.yml 이 안전하게 `full` 로 정규화하지만, 그러면 :47 의 news_top_only 갱신 cadence 가 사라지므로 **두 job 이 각각 올바른 mode 를 전달해야 한다.**
    - ⚠️ cron-job.org 실제 설정은 이 저장소로 확인할 수 없다 → 아래 "외부 확인 게이트" 참조.
- **보조 실행원 = healthcheck.yml (stale 복구 전용)**: 매시 :23, `community_posts` 의 최신 `collected_at`(기존 `idx_community_posts_collected_at` 인덱스로 LIMIT 1 조회 — `created_at` 은 인덱스가 없어 전체 스캔+정렬이 됐다. `collected_at=not.is.null` 로 NULL 행을 제외하고, 최신값이 runner 시각보다 5분 넘게 미래면 판정하지 않고 step 을 실패시킨다) 기준 stale(≥120m)/down 시에만 crawl.yml 을 workflow_dispatch. **dispatch 전 crawl.yml 의 queued/in_progress run 을 확인**해 이미 실행 중이면 생략한다(중복 완화, check-then-act·비원자적). run 조회 실패 시 **fail-closed**(dispatch 생략). 텔레그램 알림 유지.
  - **2026-11-05 변경(장애 알림 V1)**: Supabase 조회는 `curl -m 20`, 응답 없음·오류 응답은 판정 불가로 step 실패(재촉발·알림 없음, 응답 원문 비출력). dispatch 전에 **main 브랜치 crawl.yml 직전 완료 실행**을 먼저 본다 — `failure` 이고 60분 안에 끝났으면 '저장 실패 중'으로 보고 재촉발·healthcheck 알림을 생략한다(장애 알림은 crawl.yml 알림 단계 담당, 중복 방지). 60분보다 오래된 실패는 크롤러 정지로 보고 정상 경로. dispatch 단계는 결과(`dispatched`·`skipped_active`·`skipped_lookup_failed`·`skipped_crawler_failing`·`dispatch_failed`)를 출력하고, Telegram 문구는 그 결과만 쓴다(요청 전송 ≠ 실행 완료). 알림 단계는 `always()` 라 요청 실패 때도 나가며, Telegram 전송 결과를 HTTP 코드로 확인해 실패는 step 실패로 드러낸다.
- **장애 알림 = crawl.yml 마지막 단계(`ops/crawl_alert.py`, 2026-11-05)**: 새 Cron 없음. 이번 실행 결과 파일(`CRAWL_OUTCOME_PATH`)과 main 브랜치 직전 실행 결론(완료 순)으로 판단해 **실행 2회 연속 실패(필수 저장 실패 또는 원인 미상 실패 — 설치 실패·timeout 포함) 진입 시 Telegram 1회, 그 뒤 첫 필수 저장 성공 시 1회**. 장애 알림 제목에 분류(코드 오류 · DB 저장 장애(DB 응답 없음) · DB 저장 실패 · 크롤러 실행 오류)를 붙이고, 복구 알림은 「크롤러 정상 실행 복구」로 직전 실패를 DB 장애로 단정하지 않는다(2026-12-23 · 12-22 문법 오류 뒤 「DB 저장 복구」 오해). 결과 파일 누락·손상·이력 조회 실패·취소는 알리지 않는다(근거 없는 복구 금지). `if: always()`·`continue-on-error`·항상 exit 0(실행 결론 불변), 알림 미전달·판정 불가는 `::warning` 주석. 권한 `actions: read` 만 추가. 자동 재실행·DB 재시작 없음. 한계(동시 완료 시 누락·중복, step timeout outcome 미실측, job 미시작은 healthcheck 담당)는 모듈 docstring 참조.
- **수동 실행 = 비상·검증 전용**: crawl.yml workflow_dispatch(UI 또는 `gh workflow run`, mode 선택, default full).

### 장애 시 복구 절차
1. GitHub Actions 상태(githubstatus.com Actions)가 partial_outage/major_outage 면 **두 workflow 를 Disable**(`gh workflow disable crawl.yml healthcheck.yml`)해 큐 적체·유입을 멈춘다.
2. 정체된 queued/in_progress run 을 확인(`gh run list --status queued/in_progress`)하고 필요 시 취소.
3. Actions 가 Operational 로 복귀하고 queued/in_progress 0 인지 확인.
4. cron-job.org 설정(아래 게이트)을 확인한 뒤 crawl.yml 만 Enable → 다음 cron-job.org dispatch 1건 자연 관찰 → 정상 확인 후 healthcheck.yml Enable.

### 외부 확인 게이트 (merge·Enable 전 필수)
cron-job.org 설정은 코드로 검증 불가. 재활성화 전 **사용자가 cron-job.org 콘솔에서** 확인:
- `:17` job 이 `inputs.mode=full` 을 전달하는지
- `:47` job 이 `inputs.mode=news_top_only` 를 전달하는지
- 대상 `ref=main` 인지
- 동일 시각 중복 등록된 cron job 이 없는지
- 인증 PAT 가 유효한지

### 잔여 P2 후속 과제 (이번 단일화로 미해소)
1. **healthcheck 중복 확인의 비원자성**: check-then-act 라 두 호출 동시 관측 시 이중 dispatch 가능(정상 케이스 완화일 뿐, 0건 보장 아님).
2. **full ↔ news_top_only shared news_top 경합 — 앱단 freshness guard 로 완화 완료 (2026-07-20, `e7240e3`)**: 아래 "news_top freshness guard" 절 참조. **완전 원자화는 미해소**(TOCTOU 잔존, 항목 3 참조).
3. **DB optimistic guard / 실행 세대 보호 — 근본(원자) 해결은 미착수**: 현재는 앱단에서 "실행 시작 시점에 읽은 previous" 와 비교하는 **best-effort** 뿐이라, read~write 사이 다른 run 이 더 최신을 write 하는 순수 TOCTOU 는 못 막는다. 근본 해결은 upsert 를 **DB RPC 조건부 write**(`generated_at` compare-and-set)로 바꾸는 것 — service_role/migration 동반하는 별도 PR. concurrency(모드별 group, `cancel-in-progress:false`)는 **healthcheck 복구 dispatch 의 pending 취소(유실) 위험** 때문에 채택하지 않기로 결정함(2026-07-20 계획 리뷰, GitHub Actions 표준 concurrency 는 새 pending 이 기존 pending 을 취소).

### news_top freshness guard (2026-07-20, `e7240e3`)
`run_news_briefing()` 이 upsert 직전 새 payload 의 `generated_at` 을 직전에 읽은 `previous.generated_at` 과 비교해, **새 값이 previous 보다 명확히 과거일 때만** upsert 를 건너뛴다(오래된 실행이 최신 news_top 을 덮어쓰는 것 방지). 동일 시각·최신·결측·비문자열·파싱 실패는 전부 write 허용(fail-open) — 정상 신선 실행을 막지 않는다.
- helper: `main.py` `_parse_generated_at` / `_is_stale_news_top_write` (순수 함수, 테스트 가능).
- stale 시: news_top upsert 만 생략. `keyword_cache`·`community_posts` 경로는 영향 없음. 후보/decisions/rejection_counts 는 그대로 진단 DB 에 보존되고, `status=skipped` / `skip_reason=STALE_WRITE_SKIPPED`(`news/diagnostics.py` `SKIP_REASON_STALE_WRITE`) 로 기록돼 **발행 성공 집계에서 제외**된다.
- 근거는 `thresholds` JSONB 의 `stale_write_v1` namespace 에 저장(`previous_generated_at`/`new_generated_at`/`mode`/`run_id`/`comparison`/`result`, secret·기사 본문 없음).
- **선행조건**: StartHub `news_keyword_runs.skip_reason` CHECK 에 `STALE_WRITE_SKIPPED` 가 등록돼 있어야 한다(StartHub PR #73, migration `docs/migrations/supabase-news-diag-skip-reason-stale-*.sql`, 운영 적용·postcheck 통과 완료). 이 CHECK 없이 guard 가 이 값을 보내면 RPC INSERT 가 CHECK 위반으로 **진단 적재 전체가 조용히 실패**한다 — 그래서 migration 을 먼저 적용하고 crawler guard(`e7240e3`, PR #14) 를 나중에 merge하는 순서 게이트를 지켰다.
- **한계**: 완전한 원자적 경합 해결이 아니다("실제 경합 축소"가 아니라 "이미 관측된 최신값보다 오래된 실행의 후행 write 차단"). 위 항목 3 참조.

### 크롤러 전용 DB 역할 (2026-12-24 · 기본 꺼짐)
`CRAWLER_DATABASE_URL` 이 있을 때만 서비스 키 대신 `crawler_writer`(표 4개·함수 1개 · 삭제 불가)로 직접 연결한다. 켜는 순서·되돌리기: [docs/crawler-db-role.md](docs/crawler-db-role.md).
DB 호출을 새로 추가할 때는 `db/pg_client.py` 가 지원하는 모양인지, 역할 권한(`docs/sql/crawler-writer-role-apply.sql`)이 있는지 함께 확인한다 — 지원하지 않는 호출은 `NotImplementedError` 다.

## 커뮤니티 공개 결과 캐시(S3 1단계 · 2026-12-23 · 기본 꺼짐)

`publisher/public_cache.py` — 웹·앱이 회원·게스트마다 `community_posts` 를 직접 조회하던 목록을, full 실행마다 한 번 만든 정적 JSON(R2)으로 대신 제공하기 위한 게시기.
**`PUBLIC_CACHE_ENABLED=1` 이 아니면 아무것도 하지 않는다**(DB 읽기도 없음). DB 저장 정책은 그대로다(예전 앱 호환 · 저장 최소화 M 은 아래 별도 절 · 기본 꺼짐).

- 원천(r2 · DB 읽기 최소화): 저장이 성공한 full 실행만. 웹 목록 select 와 같은 11개 열만 읽는다. 평소에는 **변경분만**(`collected_at >= 직전 읽기 - 10분` · 이번 실행이 저장한 행 정도) 읽고, 최근 7일 전체는 하루 1회(또는 상태 없음·깨짐·6시간 공백·차단 규칙 지문 변경)만 읽는다. 둘 다 (collected_at, id) 키셋 1000행 페이지로 끝까지 읽어 PostgREST 최대 행 수에 잘리지 않는다. 이어 가기 상태는 같은 저장소 `<prefix>/state/state.json`(차단 안 된 최근 7일 행의 공개 11개 열만 · `private, no-store`).
- 파일: (창 w3h·w12h·w24h·w7d) × (all + 글이 있는 사이트) → 정렬 score·comments·views 별 상위 200 의 순서(웹 `_sortOrder` 와 같음 · 3시간 창 score 만 null 뒤). 200 을 넘는 스크롤은 지금처럼 DB(노출 범위 변경 없음).
- 공개 필드만: click_count·fav_count·본문·회원·인증·관리자 정보 없음. **차단 글은 게시 파일·상태 파일에 넣지 않고, 차단 키워드·차단 글 id 목록도 공개하지 않는다**(r1 deny_ids 철회). 포인터에는 규칙 지문 `rules_rev`(`processor.filter.rules_rev` · sha256 앞 16자리)만 둔다. 새로 차단된 글은 다음 full 실행에서 빠지고, 차단이 풀린 글도 다음 full 실행에서 돌아온다(상태 파일의 규칙 지문이 다르면 7일 전체를 다시 읽는다).
- **저장 정책 결속**: 변경분 읽기는 지금 저장 정책(공개 필드가 바뀐 글은 다시 쓰여 `collected_at` 갱신 · 그 밖에도 110분마다 갱신)이 전제다. 저장 최소화 M 은 수치만 바뀐 글을 바로 쓰지 않으므로 크롤러 메모리 결과를 겹쳐 쓴다(아래 절). `tests/test_public_cache.py` `SaveContract` 가 저장 비교 필드·갱신 주기와 공개 필드의 결속을 지킨다.
- 게시: `<prefix>/v/<run>/…json`(immutable) 전부 업로드 → 다시 내려받아 sha256 확인 → 직전 latest 를 prev.json 으로 → **latest.json 마지막**(max-age 60). 실패하면 latest 불변(마지막 정상 결과 유지). 실패는 경고 로그(예외 종류만)로 끝나고 실행 결과·종료 코드는 바뀌지 않는다.
- 클라이언트 계약(`tests/test_public_cache.py` `reference_read`): 포인터가 깨졌거나 `max_age_s`(2시간)보다 오래되면 DB 경로(지금 동작) · latest 파일이 깨지면 **rules_rev 가 같고 2시간 안의** prev 만 쓰고 아니면 DB → 차단 직후 이전 결과로 다시 보이지 않는다. 브라우저·CDN 재사용은 포인터 max-age 60초 안. DB 경로는 지금처럼 이미 저장된 글에 새 차단을 소급하지 않는다(기존 동작 · 근본 해결은 DB 숨김 표시 + RLS = 스키마 변경, Owner 결정).
- 저장소 env(켤 때만 · secret/env 변경 = Owner 승인): `PUBLIC_CACHE_STORE=r2` · `R2_ACCOUNT_ID` · `R2_BUCKET` · `R2_ACCESS_KEY_ID` · `R2_SECRET_ACCESS_KEY`(그 버킷 하나로 한정한 객체 읽기·쓰기 토큰 — 게시 뒤 재확인에 읽기 필요) · 선택 `PUBLIC_CACHE_PREFIX`(기본 `community/v1`). 로컬 확인은 `PUBLIC_CACHE_STORE=local:<폴더>`.
- 지난 버전 정리: 코드 없음 → 버킷 수명 규칙 `<prefix>/v/` 7일(결과는 2시간 지나면 쓰지 않으므로 크롤러가 7일 넘게 멈춰 지워져도 클라이언트 동작은 같다 — DB 경로). 서명은 표준 라이브러리 SigV4(AWS 공식 예제 값으로 시험).

### 게시글 저장 최소화 M (2026-12-24 · 기본 꺼짐)

공개 캐시가 최신 수치를 대신 보여 주는 동안, 수치·점수만 바뀐 글의 DB 저장을 다음 갱신 주기까지 미룬다.

- **저장하는 것**: 신규 글(원본 URL 이 바뀐 글 포함) · 제목·이미지·사이트 변경 · 마지막 저장 뒤 110분 지난 글(그때 최신 수치도 함께) · 쓸 행이 없으면 1위 1행(healthcheck 신호).
  110분을 남기는 이유: DB 를 직접 읽는 앱·웹 대체 경로의 3시간 창이 `collected_at` 기준이다. 더 늘리면 계속 인기인 글이 그 창에서 빠진다. 15일 보존 정리와 healthcheck(120분)도 이 값으로 지켜진다.
- **켜기**: `COMMUNITY_SAVE_MINIMAL=1` **그리고** 공개 캐시 게시기가 켜져 있고(`PUBLIC_CACHE_ENABLED=1`) 6시간 안의 게시 상태를 읽을 수 있을 때만 그 실행에 적용된다. 아니면 지금 정책으로 저장하고 경고 1줄을 남긴다(켠 뒤 첫 실행도 상태가 없으면 지금 정책).
  crawl.yml 에는 두 스위치와 R2 값이 아직 연결돼 있지 않다 — 켤 때 `Run crawler` env 에 추가한다.
- **켜는 조건(Owner 별도 승인)**: 공개 캐시를 읽는 웹·앱이 배포되고, DB 를 직접 읽는 구버전 Android 비중이 낮아진 뒤. 켜면 DB 를 직접 읽는 화면(구버전 앱·상위 200 밖 스크롤·관리자 트렌드)의 수치·순위가 최대 약 2시간 늦다.
- **게시 결과는 켜기 전과 같다**: 게시기가 이번에 본 글을 상태 파일 위에 겹쳐 쓸 때 저장 정책과 같은 함수(`db/supabase.py` `needs_rewrite`)로 「지금 정책이었다면 DB 에 있을 행」을 이어 간다.
- **게시가 실패하면**: 새 글 id 는 DB 가 만들어 저장이 게시보다 먼저다. 그래서 최소 저장 → 게시 → **게시나 상태 저장이 온전하지 않으면 미룬 행을 그 실행 안에서 저장**한다. 이 저장이 실패하면 필수 저장 실패(`FAILED`)다.
- **되돌리기**: `COMMUNITY_SAVE_MINIMAL` 을 지운다. 다음 full 실행부터 지금 정책이고, 다시 보이는 글의 DB 수치도 그때 맞춰진다. DB 변경·데이터 복구는 없다.
  **게시기까지 끌 때는 M 을 먼저 끄거나 함께 끈다**(M 만 남아도 자동으로 지금 정책이다).
- **한계**: 상태 파일이 사라지거나 차단이 풀린 직후, 또는 저장과 게시 사이에 프로세스가 강제 종료된 경우, 다시 보이지 않는 글은 최대 110분 이전 수치로 남을 수 있다. 다시 보이는 글은 그 실행에서 맞춰진다.
- 시험: `tests/test_save_minimal.py` — 지금 정책과 M 을 같은 입력으로 나란히 돌려 게시 파일이 바이트까지 같은지 본다.

## 구조

```
community-trend-crawler/
├── main.py              # 진입점, 스크래퍼 + 키워드 크롤러 통합 실행
├── models.py            # Post 데이터 모델
├── config.py            # 공통 설정 (Chrome 12종 헤더, 타임아웃 등)
├── scrapers/            # 커뮤니티 게시글 크롤러
│   ├── base.py          # BaseScraper (fetch, fetch_bytes, fetch_og_image)
│   ├── clien.py · ruliweb.py · ppomppu.py · mlbpark.py
│   ├── bobaedream.py · inven.py · dcinside.py · humoruniv.py
│   ├── theqoo.py · slrclub.py · todayhumor.py · etoland.py
│   ├── cook82.py · instiz.py · ygosu.py · natepann.py
│   └── (fmkorea.py, ddanzi.py — 비활성)
├── keywords/            # 검색엔진 실시간 키워드 크롤러
│   ├── base.py          # BaseKeywordScraper (active 플래그로 optional/degraded 소스 skip)
│   ├── danawa.py        # 비활성(active=False) — 2026-11 Akamai 403 접근 차단
│   ├── daum.py          # 다음 실시간 트렌드 Top 10
│   ├── daangn.py        # (비활성) 당근마켓 인기 검색어 Top 10 (검색 화면 「인기 검색어」 섹션 · SSR 데이터 대체)
│   ├── nate.py          # 네이트 실시간 이슈 키워드 Top 10 (jsonLiveKeywordDataV1.js EUC-KR JSON 파싱)
│   ├── msn.py           # MSN 최신 인기 검색어 Top 10 (api.msn.com trendingsearch 비공식 JSON 파싱)
│   └── namuwiki.py      # 비활성(active=False) — namu.news 종료 · namu.wiki Cloudflare 차단(2026-12-14)
├── processor/
│   ├── dedup.py         # URL 기반 중복 제거
│   ├── filter.py        # 광고/공지/노이즈 필터
│   └── scorer.py        # 점수 계산
└── db/
    └── supabase.py      # upsert_posts, upsert_keywords
```

## 스크래퍼 현황

| 사이트 | ID | 상태 | 비고 |
|---|---|---|---|
| 클리앙 | clien | ✅ | **썸네일 저장 안 함**(2027-01-01 · 목록의 그림은 작성자 닉네임 그림뿐) |
| 루리웹 | ruliweb | ✅ | `/best/humor_only`(유머 베스트 · 상단 순위 `tr.best_top_row` + 목록 `tr.mode_list`, 같은 글 1회 · 주소 쿼리 제거). 2026-12 확인: 예전 `/best/board/300143` 은 일반 「유게 잡담」 목록으로 열려 끼워 넣은 베스트 3건뿐이었다(약 한 달 이상 0~3건) |
| 뽐뿌 | ppomppu | ✅ | hot.php 전체 인기글 · 「이미지 없음」 그림은 저장하지 않는다(`scrapers/base.py` `post_image` — 웃긴대학·네이트판 공통) |
| 엠팍 | mlbpark | ✅ | |
| 보배드림 | bobaedream | ✅ | |
| 인벤 | inven | ✅ | |
| 디씨인사이드 | dcinside | ✅ | |
| 웃긴대학 | humoruniv | ✅ | |
| 더쿠 | theqoo | ✅ | og:image |
| SLR클럽 | slrclub | ✅ | EUC-KR, 자체 이미지 |
| 오늘의유머 | todayhumor | ⏸ | **운영 중단(2026-12-22 Owner)** — GH Actions 해외 IP 403 으로 로그 보관 범위(약 90일) 0건. `main.py` `PAUSED_SCRAPERS` 로 요청 자체를 보내지 않고 skipped 기록. 코드·데이터 보존 · StartHub 메뉴 hidden. 우회 금지 · 공식 허용 경로가 생기면 표에서 지우고 메뉴 복원. (국내 IP 는 정상 · 페이지 charset 은 이제 UTF-8) |
| 이토랜드 | etoland | ✅ | `/hit/list` (UTF-8). **썸네일 저장 안 함**(2026-12-07 · Play 가족 정책: 표본에서 속옷 화보·노출 강조 이미지 · 제목 규칙은 이미지를 못 거름 · og:image 추가 요청도 없음) |
| 82쿡 | 82cook | ✅ | best_article.php |
| 인스티즈 | instiz | ✅ | `/pt` 인기글. 2026-12 개편으로 인기글 행이 `tr#detour` → `tr#greenv`(조회수·추천 칸 없음 → 0, 댓글 수만) — 12-14까지 0건이었다. 두 구조 모두 읽고, 0건이면 「HTML 구조 변경 가능성」 경고. robots.txt 는 특정 AI 봇만 차단(`*` 허용) |
| 와고 | ygosu | ✅ | 베스트 daily. 2026-12 확인: 게시글 링크가 `/board/{게시판}/{번호}/` 로 바뀌어 예전 selector 는 광고 행 1건만 잡았다(12-15 무렵부터) — 번호 칸 공지·AD 제외 + 글 번호 링크만 · 조회·추천·댓글 칸 파싱 · 주소 쿼리 제거 |
| 네이트판 | natepann | ✅ | UTF-8, 대문 '톡커들의 선택' Top 40 (talkerChoiceArea0/1) |
| 에펨코리아 | fmkorea | ❌ | 봇 차단(430) |
| 딴지일보 | ddanzi | ❌ | 제거 |

## 키워드 스크래퍼 (keywords/)

검색엔진 실시간 키워드 수집 → Supabase `keyword_cache`. StartHub 프론트는
이 테이블을 직접 조회해 즉시 표시 (Vercel 함수 미경유).

| 소스 | ID | 대상 URL | 비고 |
|---|---|---|---|
| 다나와 | danawa | (비활성) | `/dsearch.php?query=best` 의 `hot_keyword` 섹션이 2026-10 말 사라졌고(11-01부터 「섹션 없음」), 이후 search.danawa.com·www.danawa.com·robots.txt 모두 Akamai 「Access Denied」 403(GitHub runner·일반 회선 동일 · 2026-12-14 확인). 접근 제한·WAF 우회 금지 → `active=False`. 재활성화는 허용된 공개 경로에서 raw HTML 로 받을 수 있을 때만. **2026-12-15 재조사(Owner 승인 · 경로별 1회)**: 원본 사이트는 검색 결과 화면에 「다나와 인기 키워드·급상승 키워드」를 계속 제공한다(Owner 브라우저 확인) — 서비스 종료가 아니라 **StartHub 수집 경로 차단**이다. search.danawa.com/robots.txt·`/dsearch.php?query=…`·www.danawa.com/robots.txt·m.danawa.com 모두 Akamai 403. 공식 API·공개 데이터 제공 경로·현재 동작하는 오픈소스 수집 사례 없음 → 비활성 유지. StartHub 화면은 「현재 인기검색어를 불러올 수 없어요」 |
| 다음 | daum | `/search?w=tot&q=ㄴㄴ` | `list_trend` 내 `data-keyword` 추출 |
| 네이트 | nate | `/js/data/jsonLiveKeywordDataV1.js` | 네이트 메인 홈 `#olLiveIssueKeyword`는 5개씩 두 페이지로 로테이션 렌더링(정적 HTML엔 5개만 존재)돼 자체 JS(`nate_general_v20260202.js`)가 호출하는 이 비공식 JSON 엔드포인트를 직접 사용 — EUC-KR 인코딩, `[rank, title, flag, delta, 검색어]` 배열 10개. `item[4]`를 keyword로 사용 |
| MSN | msn | `api.msn.com/news/feed/segments/trendingsearch` | msn.com/ko-kr은 완전 SPA(React)라 정적 HTML엔 위젯이 없음 — 실제 브라우저 네트워크 캡처로 찾은 비공식 API. `Referer: https://www.msn.com/` 헤더만 있으면 세션/쿠키 불필요. 응답의 `data` 필드가 JSON 문자열로 이중 인코딩돼 있어 한 번 더 `json.loads` 필요. `IsAds` 광고 항목 제외 후 `Score` 내림차순 Top 10. 키워드 클릭은 Bing 검색(`bing.com/search?mkt=ko-kr&q=`)으로 연결 — MSN 자체 검색창도 Bing으로 위임하는 것 확인 |
| 당근마켓 | daangn | (비활성) `/kr/search/buy-sell/` | **2026-12-31 Owner 결정으로 StartHub 검색엔진에서 제외 → `active=False`**(마지막 정상 저장 12-21 11:47 KST · 그 뒤 제목·인기 검색어가 없는 2KB 응답만 옴 · 접근 제한 우회 금지 · 구현 보존). 이전 기록: 2026-09 무렵 `/kr/buy-sell/` 이 이 주소로 301 이동하며 예전 헤더 앵커(`gnb_popular_keyword`)가 사라져 12-14까지 계속 실패했다. 이제 `<h2>인기 검색어</h2>` 바로 뒤 링크 묶음(`/kr/search/buy-sell/?q=`)을 화면 순서대로 읽고, 없으면 같은 화면 SSR 데이터 `"strategyKeywords":{…,"type":"popular"}` 를 쓴다(둘 다 없으면 실패 — 빈 목록 저장 안 함). 지역 미지정(당근 기본 지역 · 예전과 같다). 저장 URL 은 `/kr/search/buy-sell/?q=` |
| 나무위키 | namuwiki | (비활성) | `namu.news` 2026-06 서비스 종료(복구 시도 금지). 대안으로 `namu.wiki` 본사이트 우측 "실시간 검색어" 위젯을 검토했으나 raw HTML(SSR)에 미포함 — 클라이언트 JS 렌더링 전용이라 브라우저 크롤링 없이는 수집 불가. `keywords/namuwiki.py`의 `active=False`로 표시, `main.py` run()에서 skip 2026-12-14 재확인: namu.wiki 문서·`/sidebar.json` 모두 Cloudflare 「Attention Required」 403 → 우회 없이는 불가, 비활성 유지. **2026-12-15 재조사(Owner 승인 · 경로별 1회)**: 대문 실시간 검색어는 원본에서 제공 중(서비스 종료 아님). robots.txt 는 200(`/sidebar.json`·`/w/` Allow)이지만 대문·`/sidebar.json` 은 Cloudflare 403. 옛 순위 API(search.namu.wiki/api/ranking)는 2026-10 DNS 에서 사라졌고 현재 위젯은 서명 헤더·암호화 응답이라(공개 오픈소스 namu-trending README) 재현 = 접근 제한 우회 → 하지 않음. 헤드리스 브라우저 수집은 Cloudflare 차단 회피에 해당해 쓰지 않는다. 비활성 유지 · StartHub 화면은 「현재 인기검색어를 불러올 수 없어요」 |

## Supabase DB 스키마

### community_posts

| 컬럼 | 타입 | 설명 |
|---|---|---|
| id | uuid | PK |
| title | text | 게시글 제목 |
| content | text | 본문 (일부 사이트만) |
| image_url | text | 썸네일 이미지 URL |
| source_url | text | 원본 게시글 URL (upsert 기준) |
| source_site | text | 커뮤니티 ID (`clien`, `ruliweb`, `theqoo`, `ygosu` 등) |
| upvotes | integer | 추천 수 |
| comments | integer | 댓글 수 |
| views | integer | 조회 수 |
| score | double precision | 계산된 인기 점수 (processor/scorer.py) |
| img_hash | text | 이미지 해시 (중복 판별용) |
| created_at | timestamptz | 스크래퍼의 수집 시각(`datetime.now()`, tz 없음). upsert 마다 덮어써져 최초 insert 시각이 아니다 |
| collected_at | timestamptz | 크롤링 수집 시각 |
| click_count | integer | 프론트 클릭 수 |
| fav_count | integer | 프론트 즐겨찾기 수 |

- **upsert 키**: `source_url`
- **`collected_at` 갱신**: 저장하는 행에는 `datetime.now(UTC)`를 명시 주입.
  과거에 필드 누락으로 상위 고정 인기글(엠팍 등)이 실시간/단기 range에서
  누락되는 버그 있었음 — [db/supabase.py](db/supabase.py) `upsert_posts` 참조
- **변경 없는 글 재기록 생략(2026-12-17, DB Disk I/O)**: 저장 전에 기존 행을 읽어 신규·비교 값(title·source_site·image_url·upvotes·comments·views·score) 변경·`collected_at` 이 `POST_REFRESH_SECONDS`(110분) 넘은 행만 쓴다.
  의미: `collected_at` = 「크롤러가 마지막으로 이 글을 확인·저장한 시각」으로, 매시 실행에서 늦어도 약 2시간마다 갱신 → 실시간·단기(3시간) range·15일 보존 기준 유지.
  수집 신호: 저장할 행이 0 이면 점수 1위 1행은 쓴다(healthcheck 최신 `collected_at` 판정 유지). 기존 행 조회 실패면 전부 저장(기존 동작).
  `created_at`(스크래퍼 now())·`content` 는 비교하지 않는다 — 본문만 바뀐 글은 갱신 주기에 반영된다.
- **저장 사유 그림자 집계(2026-12-22, 관찰 전용)**: 기존 행 조회가 성공한 실행마다 로그 두 줄 — `게시글 저장 사유:`(신규·meta·수치별·score_only·refresh·skip, 행마다 하나의 분류) ·
  `게시글 저장 정책 비교(그림자):`(A 현재 · B/C 조회수·수치 최소 변화 기준 · E 상위 60 차등 · F refresh 제외 참고치). 저장 동작·DB 호출은 바뀌지 않는다. 정책 변경은 이 실측으로 따로 결정한다.
- **원본 게시 시각·시간 감쇠 그림자 비교(2026-12-22, 관찰 전용)**: 스크래퍼가 목록 행의 게시 시각을 `Post.posted_at`(KST)로 읽는다(`scrapers/posted_at.py` · 82cook·instiz·natepann 은 목록에 시각 없음 → None). **DB 로 보내지 않고 점수에도 쓰지 않는다** — 지금 점수는 `created_at=now()` 라 감쇠가 항상 1.0 이다.
  실행마다 로그 `시간 감쇠 비교(그림자):`(posted_at 채움 수 · 감쇠 적용 시 상위 20 겹침 · 다음 1시간 감쇠 구간 전환 수 · 7일 초과 수). 감쇠 정상화(노출 정책 변경)는 Owner 결정 뒤 별도 PR.
- **저장 정책 연속 실행 시뮬레이션 입력(2026-12-22, 관찰 전용)**: full 실행마다 「이번 수집 값 + 그 시점 DB 기존 값 + posted_at」을 `CRAWL_SIM_DUMP_PATH` JSON 으로 쓰고 crawl.yml 이 artifact `post-save-sim-<run_id>`(7일 보관)로 올린다. URL·제목은 sha1 앞 16자리 해시만. 후보 정책별 가상 저장 상태를 24시간 이어 가며 누적 저장량·노출 차이를 오프라인으로 계산하는 입력이다. DB 호출·저장 동작 불변.
- **프론트 조회**: [StartHub/js/community.js](../StartHub/js/community.js)에서 `source_site` 필터 + `score/comments/views` 정렬

### keyword_cache
검색엔진 실시간 키워드. `keywords/` 크롤러가 30분 주기(:17 full · :47 news_top_only 둘 다)로 upsert.
수집 실패·예외·빈 결과는 저장하지 않는다(마지막 정상값 유지 · `updated_at` = 마지막 정상 저장 시각).
**source 별 장애·복구 알림(2026-12-14)**: 수집 직전에 활성 source 의 `updated_at` 을 1회 읽어 결과 파일
`keyword_sources` 에 남기고, `ops/crawl_alert.py` 가 「실패 + 마지막 정상 저장 뒤 90~120분」에 장애 1회,
「저장 성공 + 직전 공백 90분 이상」에 복구 1회를 Telegram 으로 보낸다. 실행이 success 여도 실패 source 는
`::warning` 으로 run 화면에 남는다. 비활성 source 는 대상이 아니다.
`namuwiki`는 2026-07 이후 비활성(source 미실행)이라 신규 upsert가 없음 — 기존 row는
TTL 없이 남아있는 stale 데이터이므로 `updated_at` 기준으로 최신 여부를 판단해야 함
(후속 이슈: TTL 미도입).

| 컬럼 | 타입 | 설명 |
|---|---|---|
| source | text (PK) | `daum` / `nate` / `msn` / (`danawa`·`daangn`·`namuwiki`, 비활성) |
| keywords | jsonb | `[{keyword, url}, ...]` |
| updated_at | timestamptz | 마지막 수집 시각 |

- **upsert 키**: `source`
- **프론트 조회**: [StartHub/js/app.js](../StartHub/js/app.js) `_fetchKeywordCache()`에서 Supabase 직접 조회

## 필터링 정책 (processor/filter.py)

### 관리 방식 (2026-05-05~)
- **DB 우선**: Supabase `trend_block_keywords` 테이블에서 `enabled=true` 항목 로드
- **Fallback**: DB 조회 실패 시 filter.py 하드코딩 목록 사용
- **어드민 관리**: [StartHub/admin/trends.html](../StartHub/admin/trends.html) > `필터 관리` 탭에서 CRUD
- **이력 기록**: 추가/삭제 시 `trend_block_keyword_logs` 테이블에 자동 기록
- DB 스키마: [StartHub/docs/supabase-trend-block-keywords-migration.sql](../StartHub/docs/supabase-trend-block-keywords-migration.sql)

### 제목 길이
- 5자 이하 제목 전부 제거 (코드 고정, DB 비관리)

### 차단 키워드 / 패턴
→ Supabase `trend_block_keywords` 테이블에서 관리 (어드민 UI)
- type `keyword`: 제목에 포함 시 차단
- type `pattern`: 정규식 매칭 차단

### 오탐 위험으로 미포함
- 수익, 재테크, 코인, 이벤트, 판매, 공구, 직구

## 트러블슈팅 이력

- **2026-05-08 etoland 0건 수집 이슈**
  - 증상: DB에 `etoland` 글이 0건 누적 — 단기/일간/주간 모두 비어 있음
  - 원인: etoland 사이트 개편으로 `/bbs/hit.php?wr_id=` URL 패턴이 사라지고 `/hit/list` + `/hit/{board}/view/{slug}-{id}` 구조로 변경
  - 해결: [scrapers/etoland.py](scrapers/etoland.py) 리스트 URL 변경 + 새 DOM 셀렉터(`a[href*="/hit/"][href*="/view/"]`, `span.truncate`, `span.comment-s`, `div.caption-m`)에 맞춰 파싱 재작성. 인코딩도 EUC-KR → UTF-8

## range별 데이터 흐름 (참고)

크롤러는 1시간 주기로 모든 사이트의 인기글 페이지만 수집한다. 사이트의 일/주간 카테고리를 별도로 호출하지 않음. 단기/12h/일간/주간은 프론트가 `collected_at` 기준으로 필터.
- 스크래퍼: 매시 인기글 페이지 1번 수집 → upsert(`source_url` PK, 변경·신규·110분 경과 행만 · `collected_at` 은 저장 행만 갱신)
- 프론트([StartHub/js/community.js](../StartHub/js/community.js)): `collected_at >= now - {3h,12h,24h,7d}` 필터 + `score desc, collected_at desc` 정렬

따라서 일/주간이 비어 보인다면:
1. 스크래퍼 자체가 실패해 0건 누적 (예: etoland 2026-05 이슈) — 로그/DB count 확인
2. 사이트 게시글 수가 적어 단순히 점수 정렬에서 다른 사이트에 밀림 — 정상
