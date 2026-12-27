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
| 그 밖의 모든 표, 모든 삭제 | 불가 |

**함수는 기본이 열림이다.** PostgreSQL 은 새 함수의 실행 권한을 누구에게나(PUBLIC) 준다. 소유자 권한으로 도는 `SECURITY DEFINER` 함수가 이렇게 열려 있으면 이 역할도 부를 수 있고, 직접 접속이라 `auth.uid()` 도 꾸밀 수 있다.
- 운영에는 지금 그런 함수가 없다(2026-12-24 카탈로그 조회 0개). apply 파일은 하나라도 있으면 이름을 알리고 전체를 되돌린다.
- 앞으로 `SECURITY DEFINER` 함수를 만들 때는 `REVOKE ALL … FROM PUBLIC` 을 함께 넣는다(apply 뒤에 생긴 함수는 자동으로 검사되지 않는다).

## 동작
- `CRAWLER_DATABASE_URL` 이 비어 있으면 지금과 같다(`SUPABASE_KEY`).
- 값이 있으면 `db/pg_client.py` 가 DB 에 직접 연결한다. 연결이 안 돼도 서비스 키로 되돌아가지 않는다 — 저장 실패로 끝나고 기존 연속 실패 알림을 탄다.
- 원격 연결은 암호화(`sslmode=require` 이상)가 아니면 거부한다. 서버 인증서까지 확인하려면 주소에 `sslmode=verify-full&sslrootcert=<인증서 파일>` 을 쓴다.
- 요청 1건 제한 30초, 응답이 없으면 35초에 연결을 끊는다. 새로 연결할 때는 접속 15초·첫 설정 15초 제한이 따로 있다.
- 쉬는 동안 연결이 끊겼으면 읽기는 새 연결로 1회 다시 보낸다. 쓰기는 기존 `_guarded_write` 의 1회 재시도를 쓰고, 진단 함수는 다시 보내지 않는다.

## 드라이버(psycopg 3.3.10 · 2026-12-24 확인)
- **꺼져 있으면 운영에 설치하지 않고 불러오지도 않는다.** 두 workflow 의 「Install DB role driver」 가 `CRAWLER_DATABASE_URL` 비밀이 있을 때만 `requirements-pg.txt` 를 설치한다. 기본 설치 목록(`requirements.txt`·`constraints.txt`)은 그대로다.
- 켜진 뒤에는 파일 해시가 다르면 설치가 거부된다. 설치가 실패하면 그 실행은 수집 전에 멈춘다.
- 3.3.10 은 2026-12-08 에 나왔다. 3.3.11(12-23)은 나온 지 하루라 쓰지 않았고, 거기서 고친 것 중 이 코드에 필요한 것은 없다(텍스트 형식·단일 스레드·prepared statement 미사용).
- 배포처 PyPI. 내려받은 파일의 SHA-256 이 PyPI 공개값과 같다(값은 `requirements-pg.txt`). 알려진 취약점: PyPI·OSV 모두 0건.
- `psycopg` 의 파이썬 파일 85개는 공식 저장소 태그 `3.3.10` 과 모두 같다. `psycopg-binary` 의 소스 파일 4개는 2개가 같고 2개는 패키지 이름만 다르다. 컴파일된 파일(.so)은 소스와 대조할 수 없다.
- 라이선스 LGPL-3.0(크롤러는 내부 실행용이라 배포하지 않는다). Python 3.10 이상 — 운영 3.11 에서 불러오기·접속 확인.

## 켜기 전에 남은 일
- Supabase Session pooler 로그인 확인. 운영 계정이 있어야 해서 아래 켜는 순서 4번에서 처음 확인한다.

## 켜는 순서(Owner)
1. `docs/sql/crawler-writer-role-apply.sql` 을 운영에서 실행한다. 역할은 로그인할 수 없는 상태로 만들어진다.
2. 비밀번호를 정하고 로그인을 켠다. **비밀번호 원문을 SQL 에 쓰지 않는다** — 운영은 역할 변경문을 DB 로그에 남긴다(`log_statement=ddl`).
   1. 비밀번호 관리자에서 영문·숫자 32자 이상을 만든다.
   2. 이 저장소에서 `python -m ops.scram_password` 를 실행해 비밀번호를 입력한다(화면에 보이지 않고, 외부로 보내지 않는다).
   3. 출력된 `ALTER ROLE crawler_writer LOGIN PASSWORD 'SCRAM-SHA-256$…'` 한 줄을 운영에서 실행한다.
3. GitHub 저장소 비밀 `CRAWLER_DATABASE_URL` 에 연결 주소를 넣는다. Supabase 「Connect」 화면의 **Session pooler** 주소(포트 5432)에서 사용자를 `crawler_writer.<프로젝트 ref>` 로 바꾼 값이다. 비밀번호는 2번에서 만든 **원문**을 넣는다(영문·숫자만이라 따로 변환하지 않는다).
4. crawl.yml 을 `news_top_only` 로 수동 실행 1회, 다음 정기 `full` 실행 1회를 확인한다.
5. healthcheck 와 알림 단계는 웹에 공개된 키(publishable)로 읽는다. `SUPABASE_KEY` 비밀은 수집 단계에만 남아 있고, `CRAWLER_DATABASE_URL` 이 있으면 쓰이지 않는다(되돌리기용).
6. 예전 서버 키를 끄면 아래 「기능 문제」 되돌리기는 쓸 수 없다. 그 뒤에는 `SUPABASE_KEY` 비밀도 지운다.

함께 권장: `main` 보호(PR 필수·강제 push 금지)와 `production` Environment(배포 브랜치 main 만)로 비밀을 옮긴다. 둘 중 하나만 하면 효과가 없다.

## 되돌리기
- **기능 문제**: GitHub 비밀 `CRAWLER_DATABASE_URL` 을 지운다. 다음 실행부터 서비스 키로 저장한다. 데이터 복구는 필요 없다. 예전 서버 키가 켜져 있는 동안만 된다.
- **유출 의심**: `docs/sql/crawler-writer-role-revoke.sql` 을 실행한다. 권한 회수 → 새 로그인 차단 → 열린 연결 끊기 순서다. 다시 켜는 방법은 그 파일 끝에 있다.

## 시험
`tests/test_pg_client.py`
- 가짜 연결 시험.
- 로컬 PostgreSQL 17·PostgREST 가 있을 때 도는 비교 시험: 같은 요청의 응답·저장 결과가 지금 방식과 같은지, 삭제·회원 표 접근이 거부되는지. 실제 `psycopg` 로 접속한다.
- 실제 드라이버 시험: 비밀번호 로그인(SCRAM)·틀린 비밀번호·암호화와 서버 인증서 확인·DB 시간 초과·DB 무응답 끊기·답 없는 포트·끊긴 연결의 재접속·연결 수 초과.
