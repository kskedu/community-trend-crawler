"""크롤러 DB 저장 실패 연속 알림 (crawl.yml 마지막 단계, 2026-11-04 장애 후속).

새 Cron 없이 crawl.yml 의 정기 실행(30분 주기) 끝에서 한 번 돈다. 판단 근거는 이번 실행의
결과 파일(main.py 가 CRAWL_OUTCOME_PATH 에 쓴 요약)과 같은 workflow 의 직전 실행 결론이다.
Supabase Dashboard 의 Healthy 표시는 쓰지 않는다 — 실제 저장 성공만이 복구 근거다.

- 장애 알림(DOWN): 이번 실행 실패 + 직전 실행 실패 + 그 이전이 성공(또는 기록 없음)
  → 연속 2회째에 한 번만. 3회째부터는 보내지 않는다.
- 복구 알림(RECOVERED): 이번 실행 정상 + 직전 2회 연속 실패(= 장애 알림을 보낸 상태)
  → 한 번만. 실패 1회 뒤 정상은 알리지 않는다.
- 문구(2026-12-23): 장애 알림 제목에 분류를 붙인다 — 코드 오류(모듈 불러오기 실패) · DB 저장 장애(DB 응답 없음) ·
  DB 저장 실패 · 크롤러 실행 오류(결과 파일 없음 — stderr 사본 끝의 예외 **타입 이름**만 표시, DB 장애로 확인된 것 아님).
  복구 알림은 「크롤러 정상 실행 복구」 — 직전 실패가 DB 장애였다고 말하지 않는다(12-22 Python 문법 오류 뒤 「DB 저장 복구」 오해).
  사이트 알림은 원인(접속 거부·연결 시간 초과 등 · 결과 파일 site_error)과 이번 실행 DB 저장 정상 여부를 함께 보인다.
- 직전 실행은 '완료 순서'로 본다. 겹친 실행(큐 지연·healthcheck dispatch)에서 늦게 끝난 쪽이
  먼저 끝난 실패를 보고 판정하므로 장애 알림이 빠지지 않는다. 한계: 실행은 알림 단계가 끝난
  뒤에야 completed 가 되므로, 알림 단계가 같은 수십 초 안에 겹친 실행들은 서로를 진행 중으로
  보고 같은 이력으로 판정한다. 그래서 장애·복구 알림이 빠지거나(둘 다 첫 실패로 판정) 2번 갈 수
  있다(둘 다 2회째로 판정). 재실행(re-run) 중인 실행도 진행 중이라 그동안 이력에서 빠진다.
- 복구는 이번 실행의 실제 필수 저장 성공(required_saves_ok > 0, 필수 저장 실패 0)이 있을 때만
  인정한다. google_trends 같은 선택 저장만 성공한 실행은 복구 근거가 아니다.
- 판단 불가(결과 파일 누락·손상, 저장 근거 없음, 직전 기록 조회 실패, 실행 취소)는 알리지
  않는다 — 특히 복구는 근거 없이 선언하지 않는다(fail-closed).
- main 브랜치 실행만 알린다(기능 브랜치 수동 실행이 운영 알림을 보내지 않게).
- 감지 한계: 크롤러 step 이 timeout(20분)으로 끝나면 결과 파일이 없어 '원인 미상 실패'로 센다.
  실행이 취소되면(cancelled) 판정하지 않고, 이력에서도 빠진다. job 자체가 시작되지 않는 경우
  (cron-job.org 정지·Actions 장애)는 이 단계가 돌지 않으므로 healthcheck.yml(데이터 경과 시간)
  이 담당한다. 알림 실패·판정 불가는 Actions 주석(::warning)으로 run 화면에 남긴다.
  checkout 이 실패하면 이 모듈이 없어 단계가 실패하고 continue-on-error 로 가려진다(그 실행은
  이력에 failure 로 남는다). step timeout 때 steps.<id>.outcome 이 failure 인지는 실측하지 않았다
  — cancelled 로 보고되면 판정하지 않는다.
- Telegram 전송은 실패하면 5초 뒤 1회만 다시 시도한다(유일한 장애 알림이 일시 오류로 사라지지
  않게). 그래도 실패하면 이후 실행은 '이미 알림'으로 보므로 run 주석만 남는다.
- 자동 재실행·DB 재시작은 하지 않는다. 이 스크립트는 항상 종료 코드 0 이다(실행 결론을
  바꾸면 다음 실행의 이력 판단이 틀어진다).
- 토큰·키는 출력하지 않는다. 예외는 타입명만 남긴다.

키워드 source 별 알림(2026-12-14 · 실행 SUCCESS 와 source 성공을 구분한다):
- 실행 결론과 별개로, 결과 파일의 keyword_sources(main.py 가 수집 직전에 읽은 keyword_cache
  마지막 저장 시각 + 이번 수집 결과)로 source 마다 판정한다. 새 Cron·상태 저장소·추가 DB 조회 없음.
- 장애: 이번 수집 실패(failed·save_failed) + 마지막 정상 저장 뒤 90분 이상 150분 미만
  → 이 구간에 드는 실행마다(보통 1~2회 · 연속 3회 실패 무렵). 구간을 실행 간격(30분)보다 넓혀
  호출이 몇 분 밀려도 놓치지 않게 했다(누락보다 1회 중복이 낫다). 150분 이상 이어지는 동안은 다시
  보내지 않는다(복구 때 1회). 크롤러 자체가 멈춘 경우는 healthcheck.yml 이 따로 잡는다.
- 복구: 이번 수집·저장 성공 + 수집 전 마지막 저장이 90분 이상 지난 상태였다 → 1회.
  단 같은 실행이 실행 단위 RECOVERED(DB 저장 복구)를 보내면 생략한다 — DB 장애 뒤에는 모든
  source 가 90분 이상 공백으로 보이고, 그 원인은 이미 DB 복구 알림으로 전해진다.
- 비활성 source(active=False · 다나와·나무위키·당근 등 의도된 중단)는 keyword_sources 에 없어 대상이 아니다.
- 마지막 저장 시각을 읽지 못했거나(prev_known=false) 행이 없으면(첫 수집) 판정하지 않는다.

커뮤니티 사이트별 장시간 장애 알림(2026-12-22 · PARTIAL 이 오래 방치되지 않게):
- 사이트별 「연속 실패 횟수」를 실행마다 이어 간다. 알림 단계가 직전 full 실행이 남긴 artifact `crawl-site-streak`
  (main 브랜치 최신 1개 · 2일 보관)를 읽어 이번 site_status 로 갱신하고, 새 횟수를 CRAWL_SITE_STREAK_PATH 에 써서
  crawl.yml 이 같은 이름으로 다시 올린다. 추가 DB 조회·상시 프로세스·상태 저장소 없음(GitHub API 목록 1회 + 작은 zip 1개).
- 횟수: failed → +1 · ok → 0 · skipped(의도된 운영 중단)·그 밖 → 그대로(실패도 성공도 아니다).
  사이트 수집은 full 실행에서만 하므로 news_top_only 실행은 횟수를 바꾸지 않는다(site_status 가 비어 있다).
- 장애: 횟수가 SITE_STREAK(3)에 처음 닿은 실행에서 1회(1시간 주기라 약 3시간). 복구: 횟수 3 이상이던 사이트가 ok → 1회.
- 직전 기록을 읽지 못하면(조회 실패·만료·없음) 이번 실행부터 다시 센다(failed=1) — 알림이 영구히 빠지지 않고
  늦거나(최대 3회 뒤) 한 번 더 갈 뿐이다(누락보다 중복). 이 경우 복구 알림은 근거가 없어 보내지 않는다.
- 모듈 불러오기 실패(load_failed)는 실행 전체 FAILED 알림이 맡는다(그 사이트는 failed 로 같이 센다).
- 실패 사이트는 실행마다 `::warning title=community sites failed` 로 run 화면에 남는다(알림과 별개).
- 사용자 메뉴는 이 판정으로 자동 숨기지 않는다(수집 건수 감소만으로 숨김 금지 · Owner 12-22).

표준 라이브러리만 쓴다.
"""
import http.client
import json
import logging
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import io
import zipfile
from datetime import datetime, timedelta, timezone

logger = logging.getLogger("crawl_alert")

HTTP_TIMEOUT_SECONDS = 10
HISTORY_PAGE = 30
KST = timezone(timedelta(hours=9))
_VALID_STATUS = {"OK", "PARTIAL", "FAILED"}


class HistoryError(Exception):
    """직전 실행 기록을 믿을 수 없다(조회 실패·형식 이상·현재 실행 미발견)."""


# ── 순수 판정 ────────────────────────────────────────────────────────────


def read_outcome(path):
    """결과 파일을 읽는다. 없거나 손상·형식 이상이면 None."""
    if not path:
        return None
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("status") not in _VALID_STATUS:
        return None
    return data


def current_state(outcome, step_outcome):
    """이번 실행 상태: FAILED · FAILED_UNKNOWN · OK · UNKNOWN · CANCELLED.

    step_outcome 은 크롤러 step 의 steps.<id>.outcome(success·failure·cancelled·skipped).
    skipped 는 앞 단계(설치 등) 실패로 크롤러가 돌지 못한 경우라 원인 미상 실패로 본다.
    """
    if step_outcome == "cancelled":
        return "CANCELLED"
    if outcome is not None and outcome.get("status") == "FAILED":
        return "FAILED"
    if step_outcome in ("failure", "skipped"):
        return "FAILED_UNKNOWN"
    if (outcome is not None and step_outcome == "success"
            and (outcome.get("required_saves_ok") or 0) > 0 and not outcome.get("required_save_failed")):
        return "OK"
    return "UNKNOWN"


def decide(state, history, earlier_active):
    """(decision, reason). decision: DOWN · RECOVERED · NONE.

    history: 이번 실행 전에 완료된 같은 workflow·같은 브랜치 실행의 [(conclusion, created_at)]
    완료 순 최신순, conclusion 은 success·failure 만(취소 등 제외).
    earlier_active 는 기록용이다(판정에 쓰지 않는다 — 쓰면 겹친 실행에서 알림이 빠진다).
    """
    concl = [c for c, _ in history]
    if state in ("FAILED", "FAILED_UNKNOWN"):
        if concl[:1] == ["failure"] and (len(concl) < 2 or concl[1] == "success"):
            return "DOWN", "second_consecutive_failure"
        if concl[:1] == ["failure"]:
            return "NONE", "already_alerted"
        return "NONE", "first_failure"
    if state == "OK":
        if concl[:2] == ["failure", "failure"]:
            return "RECOVERED", "save_succeeded_after_alert"
        return "NONE", "normal"
    return "NONE", f"state_{state.lower()}"


def split_history(runs, current_run_id):
    """GitHub runs 목록에서 현재 실행을 뺀 같은 브랜치 완료 실행을 완료 순 최신순으로.

    반환 (history, earlier_active). 현재 실행은 지금 완료되는 중이므로, 이미 완료된 다른 실행은
    생성 시각과 무관하게 모두 '이전'이다. 완료 시각은 updated_at 으로 본다.
    """
    by_id = {r.get("id"): r for r in runs}
    if current_run_id not in by_id:
        raise HistoryError("current_run_not_found")
    current = by_id[current_run_id]
    branch = current.get("head_branch")
    started = current.get("created_at") or ""
    done, earlier_active = [], False
    for r in runs:
        if r.get("id") == current_run_id or r.get("head_branch") != branch:
            continue
        if r.get("status") != "completed":
            if (r.get("created_at") or "") <= started:
                earlier_active = True
            continue
        if r.get("conclusion") in ("success", "failure"):
            done.append(r)
    done.sort(key=lambda r: r.get("updated_at") or r.get("created_at") or "", reverse=True)
    return [(r["conclusion"], r.get("created_at")) for r in done], earlier_active


def _kst(iso):
    try:
        return datetime.fromisoformat(str(iso).replace("Z", "+00:00")).astimezone(KST).strftime(
            "%Y-%m-%d %H:%M KST")
    except (TypeError, ValueError):
        return "확인 불가"


def failure_class(state, outcome, crash_type=None):
    """장애 알림 제목의 분류(한글) — 결과 파일·step 결과만 쓴다(추가 DB 조회 없음)."""
    o = outcome or {}
    if o.get("load_failed"):
        return "코드 오류(모듈 불러오기 실패 · DB 장애 아님)"
    if state == "FAILED":
        return "DB 저장 장애(DB 응답 없음)" if o.get("db_unavailable") else "DB 저장 실패"
    if crash_type:
        return f"크롤러 실행 오류({crash_type} · 코드 오류 가능 · DB 장애로 확인된 것 아님)"
    return "크롤러 실행 오류(원인 미상 · 시간 초과·코드 오류 가능 · DB 장애로 확인된 것 아님)"


def crash_type_from(path):
    """크롤러 step 의 stderr 사본 끝에서 마지막 예외 **타입 이름**만 읽는다(메시지·경로·값은 읽지 않는다). 없으면 None."""
    if not path:
        return None
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 16384))
            tail = f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return None
    for line in reversed(tail):
        m = _CRASH_RE.match(line.strip())
        if m:
            return m.group(1).rsplit(".", 1)[-1][:60]
    return None


_CRASH_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception|Interrupt|Exit))(?::|$)")


def build_message(decision, state, outcome, history, auth, run_url, crash_type=None):
    last_ok = next((t for c, t in history if c == "success"), None)
    if decision == "DOWN":
        kinds = "-"
        failed = "?"
        db_down = "확인 불가"
        if outcome:
            kinds = ", ".join(f"{k} {v}건" for k, v in sorted((outcome.get("failure_kinds") or {}).items())) or "-"
            failed = str(len(outcome.get("required_save_failed") or []))
            db_down = "예" if outcome.get("db_unavailable") else "아니오"
        load_failed = (outcome or {}).get("load_failed") or {}
        if load_failed:  # 사이트 모듈 불러오기 실패(코드 결함) — 다른 사이트는 수집·저장됐다
            this_run = ("사이트 모듈 불러오기 실패(코드 결함 · 다른 사이트는 수집·저장됨): "
                        + ", ".join(f"{k} {v}" for k, v in sorted(load_failed.items())))
        else:
            this_run = "필수 DB 저장 실패" if state == "FAILED" else "실패(원인 미상·결과 파일 없음)"
        lines = [
            f"🚨 [StartHub] 크롤러 2회 연속 실패 — {failure_class(state, outcome, crash_type)}",
            "",
            f"이번 실행: {this_run}",
            "직전 실행: 실패(원인은 해당 실행 로그에서 확인 — DB 외 실패일 수 있음)",
            f"실패 저장: {failed}건 · 분류: {kinds}",
            f"DB 응답 없음 판정: {db_down}",
            f"Auth health: {auth}",
            f"마지막 성공 실행: {_kst(last_ok) if last_ok else '기록 없음'}",
            "자동 재실행·DB 재시작은 하지 않습니다. 장애 중 추가 알림 없음, 복구 시 1회 알림.",
        ]
    else:
        first_fail = None
        for c, t in history:
            if c != "failure":
                break
            first_fail = t
        lines = [
            "✅ [StartHub] 크롤러 정상 실행 복구",
            "",
            "근거: 이번 실행의 필수 DB 저장 성공(Dashboard 표시가 아니라 실제 저장)",
            "직전 실패 원인은 장애 알림의 분류 참고 — DB 장애가 아니었을 수 있음",
            f"연속 실패 시작: {_kst(first_fail) if first_fail else '확인 불가'}",
            f"Auth health: {auth}",
        ]
    if run_url:
        lines += ["", run_url]
    return "\n".join(lines)


KEYWORD_DOWN_MIN = 90
KEYWORD_DOWN_WINDOW_MIN = 150
KEYWORD_LABELS = {"danawa": "다나와", "daangn": "당근", "daum": "다음", "nate": "네이트",
                  "msn": "MSN", "namuwiki": "나무위키"}


def _parse_ts(iso):
    try:
        t = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    return t if t.tzinfo else None


def keyword_alerts(keyword_sources, now):
    """[(source, 'DOWN'|'RECOVERED', 경과 분, prev_updated_at)] — 순수 판정."""
    out = []
    if not isinstance(keyword_sources, dict):
        return out
    for src in sorted(keyword_sources):
        info = keyword_sources[src]
        if not isinstance(info, dict) or not info.get("prev_known"):
            continue
        prev = _parse_ts(info.get("prev_updated_at"))
        if prev is None:
            continue
        age = (now - prev).total_seconds() / 60
        status = info.get("status")
        if status in ("failed", "save_failed") and KEYWORD_DOWN_MIN <= age < KEYWORD_DOWN_WINDOW_MIN:
            out.append((src, "DOWN", int(age), info.get("prev_updated_at")))
        elif status == "ok" and age >= KEYWORD_DOWN_MIN:
            out.append((src, "RECOVERED", int(age), info.get("prev_updated_at")))
    return out


def build_keyword_message(alerts, run_url):
    down = [a for a in alerts if a[1] == "DOWN"]
    rec = [a for a in alerts if a[1] == "RECOVERED"]
    lines = []
    if down:
        lines += ["⚠️ [StartHub] 실시간 키워드 수집 중단(90분 이상 갱신 없음)", ""]
        lines += [f"- {KEYWORD_LABELS.get(s, s)}: 마지막 정상 {_kst(p)} ({m}분 경과)" for s, _, m, p in down]
        lines += ["", "화면은 24시간까지 기준 시각과 함께 마지막 정상값, 그 뒤엔 미표시. 복구 시 1회 알림."]
    if rec:
        if lines:
            lines.append("")
        lines += ["✅ [StartHub] 실시간 키워드 수집 복구", ""]
        lines += [f"- {KEYWORD_LABELS.get(s, s)}: 이번 실행 저장 성공(직전 정상 {_kst(p)})" for s, _, m, p in rec]
    if run_url:
        lines += ["", run_url]
    return "\n".join(lines)


SITE_STREAK = 3
SITE_ARTIFACT = "crawl-site-streak"
SITE_LABELS = {"clien": "클리앙", "ruliweb": "루리웹", "ppomppu": "뽐뿌", "mlbpark": "엠팍", "bobaedream": "보배드림",
               "inven": "인벤", "dcinside": "디시인사이드", "humoruniv": "웃긴대학", "82cook": "82쿡", "theqoo": "더쿠",
               "slrclub": "SLR클럽", "todayhumor": "오늘의유머", "etoland": "이토랜드", "instiz": "인스티즈",
               "ygosu": "와고", "natepann": "네이트판"}
# 수집 실패 원인(결과 파일 site_error · main.py) → 한글. 외부 접근 제한·연결 문제와 코드 결함을 구분해 보인다.
SITE_ERROR_LABELS = {"http_403": "접속 거부(403)", "http_429": "요청 제한(429)", "http_4xx": "요청 오류(4xx)",
                     "http_5xx": "사이트 서버 오류(5xx)", "connect_timeout": "연결 시간 초과",
                     "read_timeout": "응답 시간 초과", "connection_error": "연결 실패",
                     "empty": "빈 결과(구조 변경·파싱 실패 가능)", "load_failed": "코드 오류(모듈 불러오기 실패)",
                     "other": "기타 오류"}


def _site_cause(site_error, site):
    kind = (site_error or {}).get(site) if isinstance(site_error, dict) else None
    return SITE_ERROR_LABELS.get(kind, "원인 기록 없음") if kind else "원인 기록 없음"


def site_alerts(site_status, prev_streak):
    """(alerts, new_streak) — 순수 판정. prev_streak: 직전 연속 실패 횟수 {site: n} · 읽지 못했으면 None."""
    known = isinstance(prev_streak, dict)
    prev = prev_streak if known else {}
    new, out = {}, []
    if not isinstance(site_status, dict):
        return out, dict(prev)
    for site in sorted(set(prev) | set(site_status)):
        before = prev.get(site, 0)
        before = before if isinstance(before, int) and before >= 0 else 0
        st = site_status.get(site)
        if st == "failed":
            new[site] = before + 1
            if new[site] == SITE_STREAK:
                out.append((site, "DOWN"))
        elif st == "ok":
            new[site] = 0
            if known and before >= SITE_STREAK:
                out.append((site, "RECOVERED"))
        else:
            new[site] = before
    return out, new


def build_site_message(alerts, run_url, site_error=None, db_ok=None):
    """site_error: 이번 실행의 실패 원인 {site: kind} · db_ok: 이번 실행 필수 DB 저장 정상 여부(None = 모름)."""
    down = [s for s, d in alerts if d == "DOWN"]
    rec = [s for s, d in alerts if d == "RECOVERED"]
    lines = []
    if down:
        lines += [f"⚠️ [StartHub] 커뮤니티 사이트 수집 {SITE_STREAK}회 연속 실패(약 {SITE_STREAK}시간) — 외부 사이트 문제", ""]
        lines += [f"- {SITE_LABELS.get(s, s)}: {_site_cause(site_error, s)}" for s in down]
        lines += [""]
        if db_ok is True:
            lines += ["DB 저장: 정상(이번 실행 필수 저장 성공) — DB 장애 아님"]
        elif db_ok is False:
            lines += ["DB 저장: 이번 실행에 문제 있음 — 별도 크롤러 장애 알림 참고"]
        lines += ["다른 사이트는 수집·저장됨. 화면은 마지막 수집 글을 그대로 보여 준다(메뉴 자동 숨김 없음). 복구 시 1회 알림."]
    if rec:
        if lines:
            lines.append("")
        lines += ["✅ [StartHub] 커뮤니티 사이트 수집 복구", ""]
        lines += [f"- {SITE_LABELS.get(s, s)}: 이번 실행 수집 성공" for s in rec]
    if run_url:
        lines += ["", run_url]
    return "\n".join(lines)


# ── 외부 호출(테스트에서 urlopen 을 대체한다) ──────────────────────────────


def fetch_runs(api_url, repo, workflow, token, branch=""):
    url = (f"{api_url}/repos/{repo}/actions/workflows/{urllib.parse.quote(workflow)}/runs"
           f"?per_page={HISTORY_PAGE}")
    if branch:
        url += f"&branch={urllib.parse.quote(branch)}"
    req = urllib.request.Request(url, headers={
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_SECONDS) as r:
            data = json.loads(r.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as e:
        raise HistoryError(type(e).__name__) from None
    runs = data.get("workflow_runs") if isinstance(data, dict) else None
    if not isinstance(runs, list):
        raise HistoryError("bad_shape")
    return runs


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """artifact zip 은 저장소 주소로 302 한다 — 인증 헤더를 그 주소로 보내지 않도록 따라가지 않는다."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _gh_get(url, token, follow=True):
    req = urllib.request.Request(url, headers={
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    opener = urllib.request.build_opener() if follow else urllib.request.build_opener(_NoRedirect)
    return opener.open(req, timeout=HTTP_TIMEOUT_SECONDS)


def fetch_prev_streak(api_url, repo, token, current_run_id, branch):
    """직전 full 실행이 남긴 연속 실패 횟수 {site: n}. 없거나 믿을 수 없으면 HistoryError."""
    url = f"{api_url}/repos/{repo}/actions/artifacts?name={urllib.parse.quote(SITE_ARTIFACT)}&per_page=10"
    try:
        with _gh_get(url, token) as r:
            data = json.loads(r.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as e:
        raise HistoryError(type(e).__name__) from None
    arts = data.get("artifacts") if isinstance(data, dict) else None
    if not isinstance(arts, list):
        raise HistoryError("bad_shape")
    cand = [a for a in arts if isinstance(a, dict) and not a.get("expired")
            and (a.get("workflow_run") or {}).get("id") != current_run_id
            and (a.get("workflow_run") or {}).get("head_branch") == branch]
    if not cand:
        raise HistoryError("no_previous")
    a = max(cand, key=lambda a: a.get("created_at") or "")
    try:
        with _gh_get(a["archive_download_url"], token, follow=False) as r:
            body = r.read()
    except urllib.error.HTTPError as e:
        loc = e.headers.get("Location") if e.code in (301, 302, 303, 307, 308) else None
        if not loc:
            raise HistoryError(f"artifact_http_{e.code}") from None
        try:   # 302 저장소 주소는 인증 헤더 없이 받는다
            with urllib.request.urlopen(loc, timeout=HTTP_TIMEOUT_SECONDS) as r:
                body = r.read()
        except (urllib.error.URLError, OSError, http.client.HTTPException) as e2:
            raise HistoryError(type(e2).__name__) from None
    except (KeyError, urllib.error.URLError, OSError, http.client.HTTPException) as e:
        raise HistoryError(type(e).__name__) from None
    try:
        with zipfile.ZipFile(io.BytesIO(body)) as z:
            names = [n for n in z.namelist() if n.endswith(".json")]
            doc = json.loads(z.read(names[0]).decode("utf-8"))
    except (zipfile.BadZipFile, ValueError, KeyError, IndexError):
        raise HistoryError("bad_artifact") from None
    streak = doc.get("streak") if isinstance(doc, dict) else None
    if not isinstance(streak, dict):
        raise HistoryError("bad_artifact")
    return streak


def auth_health(supabase_url, key):
    """Auth /health 1회(10초). 결과 문자열만 반환한다."""
    if not supabase_url or not key:
        return "확인 안 함(설정 없음)"
    req = urllib.request.Request(f"{supabase_url.rstrip('/')}/auth/v1/health",
                                 headers={"apikey": key})
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_SECONDS) as r:
            return f"HTTP {r.status} ({time.monotonic() - t0:.1f}s)"
    except urllib.error.HTTPError as e:
        return f"HTTP {e.code}"
    except http.client.HTTPException:
        return "응답 이상"
    except (urllib.error.URLError, OSError) as e:
        reason = getattr(e, "reason", e)
        if isinstance(reason, TimeoutError) or isinstance(e, TimeoutError):
            return f"응답 없음({HTTP_TIMEOUT_SECONDS}초 초과)"
        return "연결 실패"


TELEGRAM_RETRY_DELAY_SECONDS = 5


def send_telegram(token, chat_id, text):
    """전송 1회 + 실패 시 1회 재시도. 성공 여부를 반환한다."""
    if not token or not chat_id:
        logger.warning("[crawl-alert] Telegram 설정 없음 → 전송 생략")
        return False
    if _send_telegram_once(token, chat_id, text):
        return True
    time.sleep(TELEGRAM_RETRY_DELAY_SECONDS)
    logger.info("[crawl-alert] Telegram 1회 재시도")
    return _send_telegram_once(token, chat_id, text)


def _send_telegram_once(token, chat_id, text):
    if not token or not chat_id:
        logger.warning("[crawl-alert] Telegram 설정 없음 → 전송 생략")
        return False
    body = urllib.parse.urlencode({"chat_id": chat_id, "text": text,
                                   "disable_web_page_preview": "true"}).encode()
    req = urllib.request.Request(f"https://api.telegram.org/bot{token}/sendMessage", data=body)
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_SECONDS) as r:
            ok = 200 <= r.status < 300
    except urllib.error.HTTPError as e:
        logger.warning("[crawl-alert] Telegram 전송 실패 HTTP %s", e.code)
        return False
    except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
        logger.warning("[crawl-alert] Telegram 전송 실패 %s", type(e).__name__)
        return False
    if not ok:
        logger.warning("[crawl-alert] Telegram 전송 실패")
    return ok


# ── 진입점 ────────────────────────────────────────────────────────────────


def run(env, now=None):
    outcome = read_outcome(env.get("CRAWL_OUTCOME_PATH"))
    state = current_state(outcome, env.get("CRAWL_STEP_OUTCOME", ""))
    history, decision, reason = [], "NONE", ""
    branch = env.get("GITHUB_REF_NAME", "")
    alert_branch = env.get("CRAWL_ALERT_BRANCH", "main")
    try:
        if branch != alert_branch:
            raise HistoryError(f"branch_not_alerted:{branch or '-'}")
        run_id = int(env.get("GITHUB_RUN_ID", ""))
        runs = fetch_runs(env.get("GITHUB_API_URL", "https://api.github.com"),
                          env.get("GITHUB_REPOSITORY", ""), env.get("CRAWL_WORKFLOW_FILE", "crawl.yml"),
                          env.get("GITHUB_TOKEN", ""), branch)
        history, earlier_active = split_history(runs, run_id)
        decision, reason = decide(state, history, earlier_active)
        if earlier_active:
            reason += ",earlier_run_active"
    except (HistoryError, ValueError) as e:
        if isinstance(e, HistoryError) and str(e).startswith("branch_not_alerted"):
            reason = str(e)
        else:
            reason = f"history_unavailable:{e}" if isinstance(e, HistoryError) else "history_unavailable:run_id"
    sent = None
    run_url = ""
    if env.get("GITHUB_SERVER_URL") and env.get("GITHUB_REPOSITORY") and env.get("GITHUB_RUN_ID"):
        run_url = f"{env['GITHUB_SERVER_URL']}/{env['GITHUB_REPOSITORY']}/actions/runs/{env['GITHUB_RUN_ID']}"
    if decision != "NONE":
        auth = auth_health(env.get("SUPABASE_URL", ""), env.get("SUPABASE_KEY", ""))
        crash = crash_type_from(env.get("CRAWL_STDERR_PATH")) if state == "FAILED_UNKNOWN" else None
        msg = build_message(decision, state, outcome, history, auth, run_url, crash_type=crash)
        sent = send_telegram(env.get("TELEGRAM_BOT_TOKEN", ""), env.get("TELEGRAM_CHAT_ID", ""), msg)
        logger.info("[crawl-alert] auth_health=%s", auth)
    # continue-on-error 로 step 이 실패 표시되지 않으므로, 알림을 못 보낸 경우는 Actions 주석으로
    # run 화면에 드러낸다(알림 실패를 조용히 숨기지 않는다).
    if sent is False:
        print(f"::warning title=crawl alert not delivered::{decision} 알림 전송 실패 — Telegram 미전달")
    elif state in ("FAILED", "FAILED_UNKNOWN") and reason.startswith("history_unavailable"):
        print("::warning title=crawl alert undecided::직전 실행 기록 조회 실패로 연속 실패 판정 불가")
    # 키워드 source 별 장애·복구(실행 결론·이력과 무관 — 결과 파일만 본다). main 브랜치만.
    kw_alerts, kw_sent = [], None
    if outcome is not None and branch == alert_branch:
        kw_alerts = keyword_alerts(outcome.get("keyword_sources"), now or datetime.now(timezone.utc))
        if decision == "RECOVERED":
            kw_alerts = [a for a in kw_alerts if a[1] != "RECOVERED"]
    if kw_alerts:
        kw_sent = send_telegram(env.get("TELEGRAM_BOT_TOKEN", ""), env.get("TELEGRAM_CHAT_ID", ""),
                                build_keyword_message(kw_alerts, run_url))
        if kw_sent is False:
            print("::warning title=keyword alert not delivered::키워드 source 알림 전송 실패 — Telegram 미전달")
    # 커뮤니티 사이트별 장시간 장애(연속 실패 횟수 · 사이트를 수집한 실행만 · main 브랜치만).
    site_list, site_sent, site_reason = [], None, "-"
    site_status = outcome.get("site_status") if outcome is not None else None
    if isinstance(site_status, dict) and site_status and branch == alert_branch:
        try:
            prev_streak = fetch_prev_streak(env.get("GITHUB_API_URL", "https://api.github.com"),
                                            env.get("GITHUB_REPOSITORY", ""), env.get("GITHUB_TOKEN", ""),
                                            int(env.get("GITHUB_RUN_ID", "")), branch)
            site_reason = "streak_loaded"
        except (HistoryError, ValueError) as e:
            prev_streak = None   # 다시 센다 — 영구 누락 방지(늦거나 한 번 더 갈 뿐)
            site_reason = f"streak_restart:{e}" if isinstance(e, HistoryError) else "streak_restart:run_id"
        site_list, new_streak = site_alerts(site_status, prev_streak)
        path = env.get("CRAWL_SITE_STREAK_PATH")
        if path:
            try:
                with open(path, "w", encoding="utf-8") as f:
                    json.dump({"streak": new_streak, "run_id": env.get("GITHUB_RUN_ID", "")}, f)
            except OSError:
                print("::warning title=site streak not saved::연속 실패 횟수 저장 실패 — 다음 실행은 다시 센다")
        if site_reason.startswith("streak_restart") and any(v == "failed" for v in site_status.values()):
            print(f"::warning title=site streak restarted::직전 연속 실패 기록을 읽지 못해 다시 센다({site_reason})")
    if site_list:
        db_ok = True if state == "OK" else (False if state in ("FAILED", "FAILED_UNKNOWN") else None)
        site_sent = send_telegram(env.get("TELEGRAM_BOT_TOKEN", ""), env.get("TELEGRAM_CHAT_ID", ""),
                                  build_site_message(site_list, run_url, (outcome or {}).get("site_error"), db_ok))
        if site_sent is False:
            print("::warning title=site alert not delivered::커뮤니티 사이트 알림 전송 실패 — Telegram 미전달")
    if isinstance(site_status, dict):
        site_failed = sorted(s for s, v in site_status.items() if v == "failed")
        if site_failed:
            # 실행이 success(PARTIAL)여도 실패 사이트가 run 화면에 보이게 한다.
            print(f"::warning title=community sites failed::{','.join(site_failed)}")
    if outcome is not None:
        kw_failed = sorted(s for s, v in (outcome.get("keyword_sources") or {}).items()
                           if isinstance(v, dict) and v.get("status") in ("failed", "save_failed"))
        if kw_failed:
            # 실행이 success 여도 source 실패가 run 화면에 보이게 한다.
            print(f"::warning title=keyword sources failed::{','.join(kw_failed)}")
    line = (f"[crawl-alert] state={state} decision={decision} reason={reason} "
            f"history={','.join(c for c, _ in history[:3]) or '-'} "
            f"sent={'-' if sent is None else str(sent).lower()} "
            f"keyword={','.join(f'{s}:{d}' for s, d, _, _ in kw_alerts) or '-'} "
            f"keyword_sent={'-' if kw_sent is None else str(kw_sent).lower()} "
            f"site={','.join(f'{s}:{d}' for s, d in site_list) or '-'} site_reason={site_reason} "
            f"site_sent={'-' if site_sent is None else str(site_sent).lower()}")
    logger.info(line)
    path = env.get("GITHUB_STEP_SUMMARY")
    if path:
        try:
            with open(path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass
    return {"state": state, "decision": decision, "reason": reason, "sent": sent,
            "keyword_alerts": [(s, d) for s, d, _, _ in kw_alerts], "keyword_sent": kw_sent,
            "site_alerts": site_list, "site_sent": site_sent, "site_reason": site_reason}


def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stdout)
    try:
        run(dict(os.environ))
    except Exception as e:  # noqa: BLE001 — 알림 단계가 실행 결론을 바꾸면 안 된다
        logger.warning("[crawl-alert] 예기치 않은 오류 %s → 알림 생략", type(e).__name__)
    return 0


if __name__ == "__main__":
    sys.exit(main())
