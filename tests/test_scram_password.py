"""ops/scram_password.py — 만든 값으로 실제 PostgreSQL 에 로그인되는지, DB 로그에 원문이 남지 않는지."""
import os
import shutil
import socket
import subprocess
import tempfile
import unittest

from ops.scram_password import scram_verifier

PW = "Synthetic0Password1For2Local3Test4Only"


def _tool(name):
    p = os.path.join("/opt/homebrew/opt/postgresql@17/bin", name)
    return p if os.path.exists(p) else shutil.which(name)


class TestInput(unittest.TestCase):
    def test_short_or_special_is_rejected_without_echo(self):
        for bad in ("short", "a" * 31, "a" * 31 + "'", "가" * 40, PW + "\n"):
            with self.assertRaises(ValueError) as e:
                scram_verifier(bad)
            self.assertNotIn(bad, str(e.exception))

    def test_salt_is_random(self):
        self.assertNotEqual(scram_verifier(PW), scram_verifier(PW))


@unittest.skipUnless(all(_tool(t) for t in ("initdb", "pg_ctl", "psql")), "로컬 PostgreSQL 없음")
class TestLogin(unittest.TestCase):
    def test_login_works_and_log_has_no_plaintext(self):
        tmp = tempfile.mkdtemp(prefix="scram-")
        self.addCleanup(shutil.rmtree, tmp, True)
        data, log = os.path.join(tmp, "d"), os.path.join(tmp, "log")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        subprocess.run([_tool("initdb"), "-D", data, "-U", "postgres", "--auth-local=trust", "--auth-host=scram-sha-256",
                        "-E", "UTF8", "--no-locale"], check=True, capture_output=True)
        subprocess.run([_tool("pg_ctl"), "-D", data, "-w", "-l", log, "-o",
                        f"-p {port} -c listen_addresses=127.0.0.1 -c unix_socket_directories={tmp} -c log_statement=ddl", "start"],
                       check=True, capture_output=True)
        self.addCleanup(subprocess.run, [_tool("pg_ctl"), "-D", data, "-m", "immediate", "stop"], capture_output=True)
        verifier = scram_verifier(PW)
        subprocess.run([_tool("psql"), "-X", "-h", tmp, "-p", str(port), "-U", "postgres", "-d", "postgres", "-v", "ON_ERROR_STOP=1",
                        "-c", "CREATE ROLE crawler_writer NOLOGIN", "-c", f"ALTER ROLE crawler_writer LOGIN PASSWORD '{verifier}'"],
                       check=True, capture_output=True)

        def login(pw):
            return subprocess.run([_tool("psql"), "-X", "-w", "-h", "127.0.0.1", "-p", str(port), "-U", "crawler_writer",
                                   "-d", "postgres", "-Atc", "select current_user"], capture_output=True, text=True,
                                  env={**os.environ, "PGPASSWORD": pw})

        self.assertEqual(login(PW).stdout.strip(), "crawler_writer")
        self.assertNotEqual(login(PW + "x").returncode, 0)
        with open(log, encoding="utf-8") as f:
            text = f.read()
        self.assertIn("ALTER ROLE crawler_writer LOGIN", text)      # 로그 설정이 실제로 켜져 있었다
        self.assertNotIn(PW, text)


if __name__ == "__main__":
    unittest.main()
