-- crawler-writer-role-revoke.sql
-- ⚠️ 쓰기 — 실행 대상: StartHub 운영 Supabase. 전용 비밀번호 유출이 의심될 때 Owner 가 실행한다. 아직 실행하지 않았다(NOT_EXECUTED).
-- NOLOGIN 은 새 연결만 막는다. 이미 열린 연결은 권한 회수로 바로 막고 끊는다(로컬 PG17 확인 2026-12-23).
-- 연결 끊기에는 pg_signal_backend 권한이 필요하다(운영 postgres 에 있음 — 2026-12-24 카탈로그 조회).
-- 데이터는 바뀌지 않는다. 크롤러는 GitHub 비밀 CRAWLER_DATABASE_URL 을 지우면 다음 실행부터 예전 키로 저장한다.
BEGIN;
REVOKE ALL ON public.community_posts, public.keyword_cache, public.news_issue_cache, public.trend_block_keywords FROM crawler_writer;
REVOKE ALL ON FUNCTION public.news_diag_record_run(jsonb, jsonb) FROM crawler_writer;
ALTER ROLE crawler_writer NOLOGIN PASSWORD NULL;
COMMIT;
SELECT count(pg_terminate_backend(pid)) AS closed_connections FROM pg_catalog.pg_stat_activity WHERE usename = 'crawler_writer';

-- 다시 켜기(역할과 정책은 남아 있어 apply 파일은 멈춘다): apply 파일의 GRANT 3줄(표 2줄 · 함수 1줄)을 실행한 뒤,
-- 새 비밀번호로 apply 파일 「마지막 단계」 ①~③ 을 하고 GitHub 비밀 CRAWLER_DATABASE_URL 을 새 비밀번호로 바꾼다.
