import unittest
from pathlib import Path
from unittest.mock import patch
from echograph.hosted_config import load_hosted_config

REF = "abcdefghijklmnopqrst"
CA = "/etc/ssl/certs/ca-certificates.crt"
DB = f"postgresql+psycopg://echograph_api:disposable@db.{REF}.supabase.co:5432/postgres?sslmode=verify-full&sslrootcert={CA}"

def env(**changes):
    return {"ECHO_HOSTED_READINESS": "1", "DATABASE_URL": DB,
            "SUPABASE_URL": f"https://{REF}.supabase.co",
            "SUPABASE_ANON_KEY": "sb_publishable_synthetic",
            "FRONTEND_ORIGIN": "https://echo-example.onrender.com", **changes}


class HostedConfigTests(unittest.TestCase):
    @patch.object(Path, "is_file", return_value=True)
    def test_direct_and_session_pooler(self, _):
        direct = load_hosted_config(env())
        self.assertEqual(direct.database_url, DB)
        self.assertNotIn("disposable", repr(direct))
        self.assertNotIn("sb_publishable", repr(direct))
        pool = DB.replace("echograph_api:", f"echograph_api.{REF}:").replace(
            f"db.{REF}.supabase.co", "aws-0-us-east-1.pooler.supabase.com")
        self.assertEqual(load_hosted_config(env(DATABASE_URL=pool)).database_url, pool)

    @patch.object(Path, "is_file", return_value=True)
    def test_refuses_unsafe_database_options(self, _):
        for value in (DB.replace("verify-full", "require"), DB + "&hostaddr=127.0.0.1",
                      DB + "&sslmode=verify-full", DB.replace(":5432", ":6543"),
                      DB.replace("echograph_api:", "postgres:"),
                      DB.replace(REF, "zzzzzzzzzzzzzzzzzzzz"),
                      DB.replace(CA, "/tmp/not-trusted.crt"),
                      DB.replace(CA, "/etc/secrets/../other.crt"),
                      DB.replace(f"db.{REF}.supabase.co", "aws-0-us-east-1.pooler.supabase.com"),
                      DB.replace("disposable@", "@")):
            with self.subTest(value=value != DB):
                with self.assertRaisesRegex(ValueError, "^Invalid hosted readiness configuration$"):
                    load_hosted_config(env(DATABASE_URL=value))

    @patch.object(Path, "is_file", return_value=True)
    def test_refuses_local_or_secret_configuration(self, _):
        for changes in ({"ECHO_LOCAL_ANALYSIS": "1"}, {"ECHO_LOCAL_STORAGE_ROOT": "/tmp/private"},
                        {"PGHOSTADDR": "127.0.0.1"}, {"PGSERVICE": "wrong"},
                        {"SUPABASE_ANON_KEY": "sb_secret_synthetic"},
                        {"SUPABASE_URL": "https://evil.example.com"},
                        {"FRONTEND_ORIGIN": "http://example.com"},
                        {"FRONTEND_ORIGIN": "https://foo.example.com/path"},
                        {"FRONTEND_ORIGIN": "https://127.0.0.1"},
                        {"FRONTEND_ORIGIN": "https://user@foo.example.com"}):
            with self.assertRaisesRegex(ValueError, "^Invalid hosted readiness configuration$"):
                load_hosted_config(env(**changes))

    def test_opt_in_and_ca_required(self):
        with self.assertRaisesRegex(ValueError, "^Hosted readiness opt-in required$"):
            load_hosted_config({})
        with patch.object(Path, "is_file", return_value=False):
            with self.assertRaisesRegex(ValueError, "^Invalid hosted readiness configuration$"):
                load_hosted_config(env())
