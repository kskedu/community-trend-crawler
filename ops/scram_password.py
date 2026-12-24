"""크롤러 전용 역할의 비밀번호를 SCRAM-SHA-256 값으로 바꾼다 — 로컬에서만 실행한다(네트워크·파일 쓰기 없음).

왜: 운영 DB 는 역할 변경문을 로그에 남긴다(log_statement=ddl). `ALTER ROLE … PASSWORD '원문'` 을 실행하면
비밀번호 원문이 DB 로그에 남는다. 이 도구가 만든 값으로 실행하면 로그에는 원문이 남지 않는다.

사용: python -m ops.scram_password   (비밀번호는 화면에 표시되지 않는 입력으로만 받는다 — 명령 인자로 받지 않는다)
"""
import base64
import getpass
import hashlib
import hmac
import os
import re
import sys

ITERATIONS = 4096          # PostgreSQL 기본값(scram_iterations)
MIN_LENGTH = 32            # 로그에 남는 SCRAM 값으로 추측하기 어렵게 길이를 강제한다


def scram_verifier(password: str, salt: bytes | None = None) -> str:
    # 영문·숫자만 — 문자 정규화(SASLprep)와 연결 주소의 URL 인코딩이 필요 없다.
    if not re.fullmatch(r"[A-Za-z0-9]{%d,}" % MIN_LENGTH, password):
        raise ValueError(f"비밀번호는 영문·숫자 {MIN_LENGTH}자 이상이어야 합니다")
    salt = os.urandom(16) if salt is None else salt
    salted = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, ITERATIONS)
    stored = hashlib.sha256(hmac.digest(salted, b"Client Key", "sha256")).digest()
    server = hmac.digest(salted, b"Server Key", "sha256")
    b64 = lambda b: base64.b64encode(b).decode()  # noqa: E731
    return f"SCRAM-SHA-256${ITERATIONS}:{b64(salt)}${b64(stored)}:{b64(server)}"


def main() -> int:
    if not sys.stdin.isatty():
        print("터미널에서 직접 실행하세요(비밀번호를 파이프로 넘기지 않습니다).", file=sys.stderr)
        return 2
    first = getpass.getpass("비밀번호(표시되지 않음): ")
    if first != getpass.getpass("한 번 더: "):
        print("두 값이 다릅니다.", file=sys.stderr)
        return 1
    try:
        verifier = scram_verifier(first)
    except ValueError as e:
        print(e, file=sys.stderr)
        return 1
    print("아래 한 줄을 운영 SQL Editor 에서 실행하세요(비밀번호 원문은 들어 있지 않습니다):\n")
    print(f"ALTER ROLE crawler_writer LOGIN PASSWORD '{verifier}';")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
