# 크롤러 전용 DB 역할(crawler_writer)

상태: **코드 준비 · 기본 꺼짐.** 운영 SQL·GitHub 비밀·설정은 아직 바꾸지 않았다(Owner 승인 대상).

## 왜
지금 크롤러는 서비스 키로 저장한다. 이 키는 회원 정보를 포함한 모든 표를 읽고 지울 수 있다.
전용 역할은 아래만 할 수 있고, 권한은 DB 가 강제한다.

| 대상 | 허용 |
|---|---|
| `community_posts` · `keyword_cache` · `news_issue_cache` | 읽기 · 추가 · 수정 |
| `trend_block_keywords` | 읽기 |
| `news_diag_record_run(jsonb, jsonb)` | 실행 |
| 그 밖의 모든 표·함수, 모든 삭제 | 불가 |

## 동작
- `CRAWLER_DATABASE_URL` 이 비어 있으면 지금과 같다(`SUPABASE_KEY`).
- 값이 있으면 `db/pg_client.py` 가 DB 에 직접 연결한다. 연결이 안 돼도 서비스 키로 되돌아가지 않는다 — 저장 실패로 끝나고 기존 연속 실패 알림을 탄다.
- 원격 연결은 암호화(`sslmode=require` 이상)가 아니면 거부한다. 서버 인증서까지 확인하려면 주소에 `sslmode=verify-full&sslrootcert=<인증서 파일>` 을 쓴다.
- 요청 1건 제한 30초, 응답이 없으면 35초에 연결을 끊는다.

## merge 전에 남은 일
1. `psycopg[binary]` 를 `requirements.txt`·`constraints.txt` 에 추가(CLAUDE.md 「의존성 고정·갱신」 절차 · 3.11 새 venv).
2. 실제 드라이버로 연결·시간 초과·재연결 시험. 지금 시험은 같은 SQL 을 `psql` 로 실행한 것이라 드라이버 동작은 확인하지 않았다.
3. `python -m ops.preflight --tests`.

## 켜는 순서(Owner)
1. `docs/sql/crawler-writer-role-apply.sql` 을 운영에서 실행한다. 역할은 로그인할 수 없는 상태로 만들어진다.
2. 비밀번호를 정하고 로그인을 켠다. **비밀번호 원문을 SQL 에 쓰지 않는다** — 운영은 역할 변경문을 DB 로그에 남긴다(`log_statement=ddl`).
   1. 비밀번호 관리자에서 영문·숫자 32자 이상을 만든다.
   2. 이 저장소에서 `python -m ops.scram_password` 를 실행해 비밀번호를 입력한다(화면에 보이지 않고, 외부로 보내지 않는다).
   3. 출력된 `ALTER ROLE crawler_writer LOGIN PASSWORD 'SCRAM-SHA-256$…'` 한 줄을 운영에서 실행한다.
3. GitHub 저장소 비밀 `CRAWLER_DATABASE_URL` 에 연결 주소를 넣는다. Supabase 「Connect」 화면의 **Session pooler** 주소(포트 5432)에서 사용자를 `crawler_writer.<프로젝트 ref>` 로 바꾼 값이다. 비밀번호는 2번에서 만든 **원문**을 넣는다(영문·숫자만이라 따로 변환하지 않는다).
4. crawl.yml 을 `news_top_only` 로 수동 실행 1회, 다음 정기 `full` 실행 1회를 확인한다.
5. 1~2주 정상이면 `SUPABASE_KEY` 비밀을 공개 키로 바꾼다. healthcheck 와 알림 단계는 공개 읽기만 하므로 그대로 동작한다. 단, 이때부터 3번 비밀을 지우는 되돌리기는 쓸 수 없다.

함께 권장: `main` 보호(PR 필수·강제 push 금지)와 `production` Environment(배포 브랜치 main 만)로 비밀을 옮긴다. 둘 중 하나만 하면 효과가 없다.

## 되돌리기
- **기능 문제**: GitHub 비밀 `CRAWLER_DATABASE_URL` 을 지운다. 다음 실행부터 서비스 키로 저장한다. 데이터 복구는 필요 없다.
- **유출 의심**: `docs/sql/crawler-writer-role-revoke.sql` 을 실행한다. 권한 회수 → 새 로그인 차단 → 열린 연결 끊기 순서다.

## 시험
`tests/test_pg_client.py` — 가짜 연결 시험과, 로컬 PostgreSQL 17·PostgREST 가 있을 때 도는 비교 시험(같은 요청의 응답·저장 결과가 지금 방식과 같은지, 삭제·회원 표 접근이 거부되는지).
