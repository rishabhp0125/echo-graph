import unittest
from unittest.mock import MagicMock, patch
from fastapi.testclient import TestClient
from echograph import hosted_main
from echograph.hosted_config import HostedConfig
from test_hosted_config import DB, REF


def fake_engine(*flags):
    engine = MagicMock()
    conn = engine.connect.return_value.__enter__.return_value
    conn.connection.driver_connection.pgconn.ssl_in_use = True
    conn.execute.return_value.scalar_one_or_none.side_effect = flags
    return engine


class HostedReadinessTests(unittest.TestCase):
    def test_role_schema_and_tls_require_success(self):
        hosted_main.verify_readiness(fake_engine(True, True, True))
        for flags in ((False,), (True, False), (True, True, False), (None,)):
            with self.assertRaisesRegex(ValueError, "^Hosted database readiness unavailable$"):
                hosted_main.verify_readiness(fake_engine(*flags))
        engine = fake_engine(True, True, True)
        engine.connect.return_value.__enter__.return_value.connection.driver_connection.pgconn.ssl_in_use = False
        with self.assertRaisesRegex(ValueError, "^Hosted database readiness unavailable$"):
            hosted_main.verify_readiness(engine)

    def test_connection_failure_is_generic(self):
        engine = MagicMock()
        engine.connect.side_effect = RuntimeError("synthetic secret")
        with self.assertRaisesRegex(ValueError, "^Hosted database readiness unavailable$"):
            hosted_main.verify_readiness(engine)

    @patch.object(hosted_main, "load_hosted_config")
    @patch.object(hosted_main, "_engine")
    @patch.object(hosted_main, "verify_readiness")
    def test_workspace_only_readiness_recovery_and_shutdown(self, verify, engine_factory, config):
        config.return_value = HostedConfig(DB, f"https://{REF}.supabase.co",
                                          "sb_publishable_synthetic", "https://echo-example.onrender.com")
        verify.side_effect = [None, ValueError("unavailable"), None]
        app = hosted_main.create_app_from_env()
        with TestClient(app) as client:
            self.assertEqual(client.get("/health").json(), {"status": "ok"})
            unavailable = client.get("/ready")
            self.assertEqual(unavailable.status_code, 503)
            self.assertEqual(unavailable.json(), {"status": "unavailable"})
            self.assertEqual(client.get("/ready").json(), {"status": "ready", "profile": "workspace-only"})
            self.assertEqual(client.get("/api/workspaces").status_code, 401)
            self.assertEqual(client.get("/api/workspaces/00000000-0000-0000-0000-000000000001/recordings").status_code, 404)
            response = client.options("/api/workspaces", headers={"Origin": "https://echo-example.onrender.com",
                                      "Access-Control-Request-Method": "GET"})
            self.assertEqual(response.headers.get("access-control-allow-origin"), "https://echo-example.onrender.com")
            response = client.options("/api/workspaces", headers={"Origin": "https://evil.example.com",
                                      "Access-Control-Request-Method": "GET"})
            self.assertNotIn("access-control-allow-origin", response.headers)
        engine_factory.return_value.dispose.assert_called_once()

    @patch.object(hosted_main, "load_hosted_config")
    @patch.object(hosted_main, "_engine")
    @patch.object(hosted_main, "verify_readiness", side_effect=ValueError("synthetic secret"))
    def test_startup_fails_closed(self, verify, engine_factory, config):
        config.return_value = HostedConfig(DB, f"https://{REF}.supabase.co",
                                          "sb_publishable_synthetic", "https://echo-example.onrender.com")
        with self.assertRaisesRegex(ValueError, "^Hosted readiness startup unavailable$"):
            hosted_main.create_app_from_env()
        engine_factory.return_value.dispose.assert_called_once()

# Disposable database tests exercise the real schema/ACL SQL. The standard
# CI PostgreSQL service is not a TLS target and must not pass hosted readiness.
import os
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

@unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "Disposable PostgreSQL unavailable")
class HostedReadinessDatabaseTests(unittest.TestCase):
    def test_real_schema_and_insecure_session_denied(self):
        url = make_url(os.environ["TEST_DATABASE_URL"])
        if url.database != "echograph_test" or url.get_backend_name() != "postgresql":
            raise ValueError("Disposable echograph_test database required")
        engine = create_engine(url, hide_parameters=True)
        self.addCleanup(engine.dispose)
        with engine.begin() as conn:
            conn.execute(text("SET LOCAL ROLE echograph_workspace_runtime"))
            self.assertIs(conn.execute(hosted_main._SCHEMA_CHECK).scalar_one_or_none(), True)
            self.assertIs(conn.execute(hosted_main._ROLE_CHECK, {
                "required_role": hosted_main.API_ROLE}).scalar_one_or_none(), False)
        # CI uses the migration owner, never a production restricted login.
        # Regardless of TLS, that owner must not pass the role guard.
        with self.assertRaisesRegex(ValueError, "^Hosted database readiness unavailable$"):
            hosted_main.verify_readiness(engine)
