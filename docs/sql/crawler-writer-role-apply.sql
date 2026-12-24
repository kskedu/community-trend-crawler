-- crawler-writer-role-apply.sql
-- ⚠️ 쓰기(역할·권한·정책) — 실행 대상: StartHub 운영 Supabase. **Owner 승인 뒤에만** 실행한다. 아직 실행하지 않았다(NOT_EXECUTED).
-- 하는 일: 크롤러 전용 로그인 역할 crawler_writer 를 만들고 표 4개·함수 1개만 허용한다. 기존 표·정책·데이터는 바꾸지 않는다.
-- 비밀번호는 이 파일에 적지 않는다. 역할은 로그인할 수 없는 상태로 만들어지고, 아래 「마지막 단계」 를 Owner 가 따로 실행해야 켜진다.
-- 한 트랜잭션이다. 같은 이름의 역할이나 정책이 이미 있으면 아무것도 바꾸지 않고 멈춘다.
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '60s';

DO $guard$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'crawler_writer') THEN
    RAISE EXCEPTION 'STOP: crawler_writer 역할이 이미 있다';
  END IF;
  IF to_regprocedure('public.news_diag_record_run(jsonb,jsonb)') IS NULL THEN
    RAISE EXCEPTION 'STOP: news_diag_record_run(jsonb,jsonb) 가 없다';
  END IF;
  IF (SELECT count(*) FROM pg_catalog.pg_class c
       WHERE c.oid IN (to_regclass('public.community_posts'), to_regclass('public.keyword_cache'),
                       to_regclass('public.news_issue_cache'), to_regclass('public.trend_block_keywords'))
         AND c.relrowsecurity) <> 4 THEN
    RAISE EXCEPTION 'STOP: 표 4개가 없거나 RLS 가 꺼져 있다';
  END IF;
END $guard$;

CREATE ROLE crawler_writer NOLOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS CONNECTION LIMIT 3;
ALTER ROLE crawler_writer SET statement_timeout = '60s';
ALTER ROLE crawler_writer SET idle_in_transaction_session_timeout = '30s';

GRANT USAGE ON SCHEMA public TO crawler_writer;
-- id 는 uuid 기본값이라 시퀀스 권한이 필요 없다(운영 카탈로그 2026-12-24 확인)
GRANT SELECT, INSERT, UPDATE ON public.community_posts, public.keyword_cache, public.news_issue_cache TO crawler_writer;
GRANT SELECT ON public.trend_block_keywords TO crawler_writer;
GRANT EXECUTE ON FUNCTION public.news_diag_record_run(jsonb, jsonb) TO crawler_writer;

-- RLS: 이 역할에만 적용된다. DELETE 정책은 없다.
CREATE POLICY crawler_select ON public.community_posts FOR SELECT TO crawler_writer USING (true);
CREATE POLICY crawler_insert ON public.community_posts FOR INSERT TO crawler_writer WITH CHECK (true);
CREATE POLICY crawler_update ON public.community_posts FOR UPDATE TO crawler_writer USING (true) WITH CHECK (true);
CREATE POLICY crawler_select ON public.keyword_cache FOR SELECT TO crawler_writer USING (true);
CREATE POLICY crawler_insert ON public.keyword_cache FOR INSERT TO crawler_writer WITH CHECK (true);
CREATE POLICY crawler_update ON public.keyword_cache FOR UPDATE TO crawler_writer USING (true) WITH CHECK (true);
CREATE POLICY crawler_select ON public.news_issue_cache FOR SELECT TO crawler_writer USING (true);
CREATE POLICY crawler_insert ON public.news_issue_cache FOR INSERT TO crawler_writer WITH CHECK (true);
CREATE POLICY crawler_update ON public.news_issue_cache FOR UPDATE TO crawler_writer USING (true) WITH CHECK (true);
CREATE POLICY crawler_select ON public.trend_block_keywords FOR SELECT TO crawler_writer USING (true);

DO $post$
BEGIN
  IF has_table_privilege('crawler_writer', 'public.community_posts', 'DELETE,TRUNCATE')
     OR has_table_privilege('crawler_writer', 'public.keyword_cache', 'DELETE,TRUNCATE')
     OR has_table_privilege('crawler_writer', 'public.news_issue_cache', 'DELETE,TRUNCATE')
     OR has_table_privilege('crawler_writer', 'public.trend_block_keywords', 'INSERT,UPDATE,DELETE,TRUNCATE')
     OR (to_regclass('public.user_data') IS NOT NULL
         AND has_table_privilege('crawler_writer', 'public.user_data', 'SELECT,INSERT,UPDATE,DELETE'))
     OR EXISTS (SELECT 1 FROM pg_catalog.pg_auth_members m JOIN pg_catalog.pg_roles r ON r.oid = m.member
                 WHERE r.rolname = 'crawler_writer') THEN
    RAISE EXCEPTION 'STOP: 권한이 예상보다 넓다 — 전체를 되돌린다';
  END IF;
END $post$;
SELECT 'CRAWLER_WRITER_ROLE_CREATED_NOLOGIN' AS result;
COMMIT;

-- 마지막 단계(Owner 가 직접). ⚠️ 비밀번호 원문을 SQL 에 쓰지 않는다 — 운영은 역할 변경문을 DB 로그에 남긴다(log_statement=ddl).
--   ① 비밀번호 관리자에서 영문·숫자 32자 이상을 만든다.
--   ② 이 저장소에서 `python -m ops.scram_password` 를 실행해 비밀번호를 입력하면 SCRAM 값이 든 한 줄이 나온다.
--   ③ 그 줄을 실행한다:  ALTER ROLE crawler_writer LOGIN PASSWORD 'SCRAM-SHA-256$4096:…';
