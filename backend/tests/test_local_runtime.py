import asyncio
import os
import unittest
from unittest.mock import MagicMock, patch
from uuid import uuid4

import httpx
from sqlalchemy import text

from echograph import main, local_worker
from echograph.analysis_worker import Outcome


LOCAL_URL = "postgresql+psycopg://local_test:placeholder@127.0.0.1/echograph_test"
ENV = {
    "DATABASE_URL": LOCAL_URL,
    "SUPABASE_URL": "https://auth.invalid",
    "SUPABASE_ANON_KEY": "synthetic-test-placeholder",
    "FRONTEND_ORIGIN": "http://localhost:5173",
    "ECHO_LOCAL_STORAGE_ROOT": "/unused-in-unit-tests",
    "ECHO_ANALYSIS_WORKER_DATABASE_URL": LOCAL_URL,
    "ECHO_LOCAL_ANALYSIS": "1",
}


class LocalRuntimeTests(unittest.TestCase):
    def test_opt_in_is_explicit(self):
        self.assertFalse(main.local_opt_in({}))
        self.assertFalse(main.local_opt_in({"ECHO_LOCAL_ANALYSIS": "0"}))
        self.assertTrue(main.local_opt_in(ENV))
        for value in ("true", "yes", "", " 1"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                main.local_opt_in({"ECHO_LOCAL_ANALYSIS": value})

    def test_local_database_requires_numeric_loopback_no_options(self):
        self.assertEqual(main.database_url(LOCAL_URL, local_analysis=True).host, "127.0.0.1")
        self.assertEqual(main.database_url(LOCAL_URL.replace("127.0.0.1", "[::1]"),
                                           local_analysis=True).host, "::1")
        for value in (
            LOCAL_URL.replace("127.0.0.1", "localhost"),
            LOCAL_URL.replace("127.0.0.1", "192.0.2.1"),
            LOCAL_URL + "?hostaddr=192.0.2.1",
            LOCAL_URL + "?options=-crole=superuser",
            "postgresql+psycopg://127.0.0.1/echograph_test",
            "sqlite:///test.db",
        ):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "loopback PostgreSQL"):
                main.database_url(value, local_analysis=True)

    def test_nonlocal_frontend_denied(self):
        for origin in ("http://localhost:5173", "https://[::1]:5173", None):
            main._check_local_origin(origin)
        for origin in ("https://example.invalid", "http://127.0.0.1/redirect",
                       "http://user@127.0.0.1", "http://localhost:bad"):
            with self.subTest(origin=origin), self.assertRaises(ValueError):
                main._check_local_origin(origin)

    def test_runtime_role_must_be_actual_local_expected_login(self):
        engine = MagicMock()
        connection = engine.connect.return_value.__enter__.return_value
        info = connection.connection.driver_connection.info
        info.hostaddr = "127.0.0.1"
        result = connection.execute.return_value
        result.scalar_one_or_none.return_value = True
        main.verify_local_role(engine, main.API_ROLE)
        self.assertEqual(connection.execute.call_args.args[1], {"required_role": main.API_ROLE})
        for verdict in (False, None):
            result.scalar_one_or_none.return_value = verdict
            with self.assertRaisesRegex(ValueError, "verification failed"):
                main.verify_local_role(engine, main.WORKER_ROLE)
        result.scalar_one_or_none.return_value = True
        info.hostaddr = "192.0.2.1"
        with self.assertRaisesRegex(ValueError, "verification failed"):
            main.verify_local_role(engine, main.API_ROLE)

    def test_default_does_not_wire_analysis(self):
        env = dict(ENV, ECHO_LOCAL_ANALYSIS="0")
        with patch.dict(os.environ, env, clear=True), patch.object(main, "_engine"), \
                patch.object(main, "local_storage"), patch.object(main, "verify_local_role") as verify, \
                patch.object(main, "create_app") as create:
            main.create_app_from_env()
            verify.assert_not_called()
            self.assertNotIn("analysis_job_store", create.call_args.kwargs)
            self.assertNotIn("analysis_result_store", create.call_args.kwargs)
            self.assertNotIn("retrieval_vector_store", create.call_args.kwargs)

    def test_opt_in_api_wiring_and_loopback_boundary(self):
        with patch.dict(os.environ, ENV, clear=True), patch.object(main, "_engine") as engine, \
                patch.object(main, "local_storage"), patch.object(main, "verify_local_role") as verify:
            app = main.create_app_from_env()
        verify.assert_called_once_with(engine.return_value, main.API_ROLE)
        paths = {route.path for route in app.routes}
        self.assertIn("/health", paths)
        self.assertTrue(any("analysis" in path for path in paths))
        self.assertTrue(any(path.endswith("/similar") for path in paths))
        async def request(host):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, client=(host, 50000)),
                                         base_url="http://local-test") as client:
                return await client.get("/health", headers={"X-Forwarded-For": "127.0.0.1"})
        self.assertEqual(asyncio.run(request("127.0.0.1")).status_code, 200)
        denied = asyncio.run(request("192.0.2.1"))
        self.assertEqual(denied.status_code, 403)
        self.assertEqual(denied.headers["Cache-Control"], "no-store")

    def test_api_denial_disposes(self):
        with patch.dict(os.environ, ENV, clear=True), patch.object(main, "_engine") as engine, \
                patch.object(main, "local_storage"), \
                patch.object(main, "verify_local_role", side_effect=ValueError("restricted")):
            with self.assertRaises(ValueError):
                main.create_app_from_env()
            engine.return_value.dispose.assert_called_once()

    def test_worker_one_call_and_no_unchecked_retry(self):
        with patch.object(local_worker, "_engine") as engine, \
                patch.object(local_worker, "local_storage"), \
                patch.object(local_worker, "verify_local_role") as verify, \
                patch.object(local_worker, "process_next", return_value=Outcome.IDLE) as process:
            self.assertEqual(local_worker.run_one({}), Outcome.UNAVAILABLE)
            engine.assert_not_called()
            self.assertEqual(local_worker.run_one(ENV), Outcome.IDLE)
            verify.assert_called_once_with(engine.return_value, main.WORKER_ROLE)
            process.assert_called_once()
            engine.return_value.dispose.assert_called_once()

    def test_worker_wrong_role_and_exception_are_generic(self):
        with patch.object(local_worker, "_engine") as engine, \
                patch.object(local_worker, "local_storage"), \
                patch.object(local_worker, "verify_local_role", side_effect=RuntimeError("sensitive")), \
                patch.object(local_worker, "process_next") as process:
            self.assertEqual(local_worker.run_one(ENV), Outcome.UNAVAILABLE)
            process.assert_not_called()
            engine.return_value.dispose.assert_called_once()

    def test_cli_reports_only_outcome_and_rejects_args(self):
        with patch.object(local_worker, "run_one", return_value=Outcome.IDLE) as run, \
                patch("sys.argv", ["local_worker"]), patch("builtins.print") as output:
            self.assertEqual(local_worker.main(), 0)
            run.assert_called_once()
            output.assert_called_once_with("idle")
        with patch.object(local_worker, "run_one") as run, \
                patch("sys.argv", ["local_worker", "unexpected"]), patch("builtins.print") as output:
            self.assertEqual(local_worker.main(), 1)
            run.assert_not_called()
            output.assert_called_once_with("unavailable")


@unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "requires disposable local test PostgreSQL")
class LocalRoleIntegrationTests(unittest.TestCase):
    def test_real_separate_runtime_logins(self):
        # The existing disposable CI service uses localhost in its test DSN.
        # Pin it to IPv4 loopback before creating a strictly test-only login.
        admin_url = main.database_url(os.environ["TEST_DATABASE_URL"])
        self.assertIn(admin_url.host, {"localhost", "127.0.0.1", "::1"})
        self.assertFalse(admin_url.query)
        self.assertEqual(admin_url.database, "echograph_test")
        if admin_url.host == "localhost":
            admin_url = admin_url.set(host="127.0.0.1")
        admin = main._engine(admin_url, local_analysis=True)
        name = "eg_runtime_test_" + uuid4().hex
        password = uuid4().hex
        runtime = None
        try:
            with admin.begin() as conn:
                conn.execute(text(f"CREATE ROLE {name} LOGIN INHERIT PASSWORD '{password}'"))
                conn.execute(text(f"GRANT {main.API_ROLE} TO {name}"))
            runtime = main._engine(admin_url.set(username=name, password=password), local_analysis=True)
            main.verify_local_role(runtime, main.API_ROLE)
            with self.assertRaisesRegex(ValueError, "verification failed"):
                main.verify_local_role(runtime, main.WORKER_ROLE)
            with admin.begin() as conn:
                conn.execute(text(f"GRANT {main.WORKER_ROLE} TO {name}"))
            with self.assertRaisesRegex(ValueError, "verification failed"):
                main.verify_local_role(runtime, main.API_ROLE)
            with self.assertRaisesRegex(ValueError, "verification failed"):
                main.verify_local_role(runtime, main.WORKER_ROLE)
            with admin.begin() as conn:
                conn.execute(text(f"REVOKE {main.API_ROLE} FROM {name}"))
            main.verify_local_role(runtime, main.WORKER_ROLE)
        finally:
            if runtime is not None:
                runtime.dispose()
            try:
                with admin.begin() as conn:
                    conn.execute(text(f"DROP ROLE IF EXISTS {name}"))
            finally:
                admin.dispose()


if __name__ == "__main__":
    unittest.main()
