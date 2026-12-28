"""Cross-component local acceptance smoke with real disposable PostgreSQL.

Use only in-memory nonmusical all-zero WAV calibration fixtures. The app is
constructed with its real persistence/storage adapters, restricted test DB
roles and test-only identities; neither a live provider nor browser is used.
"""
from io import BytesIO
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from uuid import UUID, uuid4
import wave

from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import make_url

from echograph.analysis_worker import Outcome, process_next
from echograph.api import create_app
from echograph.graph_store import GraphStore
from echograph.job_store import JobStore, WorkerJobStore
from echograph.private_storage import PrivateStorage
from echograph.recording_store import RecordingStore
from echograph.result_store import ResultStore, WorkerResultStore
from echograph.retrieval_vector_store import RetrievalVectorStore
from echograph.workspace_store import WorkspaceStore


_TEST_URL = os.environ.get("TEST_DATABASE_URL")


def silence(seconds):
    output = BytesIO()
    with wave.open(output, "wb") as sink:
        sink.setnchannels(1)
        sink.setsampwidth(2)
        sink.setframerate(16000)
        sink.writeframes(bytes(32000 * seconds))
    return output.getvalue()


@unittest.skipUnless(_TEST_URL, "Disposable PostgreSQL unavailable")
class LocalFlowTests(unittest.TestCase):
    def setUp(self):
        url = make_url(_TEST_URL)
        if (url.drivername != "postgresql+psycopg" or
                url.database != "echograph_test" or
                url.host not in {"localhost", "127.0.0.1", "::1"} or url.query):
            self.fail("Integration requires disposable local PostgreSQL echograph_test")
        self.admin = create_engine(url, hide_parameters=True)
        self.addCleanup(self.admin.dispose)

        def role_engine(role):
            engine = create_engine(url, hide_parameters=True)
            self.addCleanup(engine.dispose)

            @event.listens_for(engine, "connect")
            def set_role(connection, _):
                # The only callers pass fixed test role names below.
                with connection.cursor() as cursor:
                    cursor.execute(f"SET ROLE {role}")
                connection.commit()
            return engine

        api = role_engine("echograph_workspace_runtime")
        worker = role_engine("echograph_analysis_worker_runtime")
        self.jobs = JobStore(api)
        self.results = ResultStore(api)
        self.worker_jobs = WorkerJobStore(worker)
        self.worker_results = WorkerResultStore(worker)
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.storage = PrivateStorage(self.root)
        self.identities = {role: uuid4() for role in ("owner", "viewer", "outsider")}
        self.client = TestClient(create_app(
            WorkspaceStore(api), self.identities.get,
            recording_store=RecordingStore(api),
            recording_storage=self.storage,
            analysis_job_store=self.jobs,
            analysis_result_store=self.results,
            retrieval_vector_store=RetrievalVectorStore(api),
            graph_store=GraphStore(api),
        ))
        self.addCleanup(self.client.close)

    @staticmethod
    def auth(who):
        return {"Authorization": "Bearer " + who}

    def expect(self, method, path, status, who="owner", **kwargs):
        headers = {**self.auth(who), **kwargs.pop("headers", {})}
        response = self.client.request(method, path, headers=headers, **kwargs)
        self.assertEqual(response.status_code, status, response.text)
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        return response

    def workspace(self, who):
        workspace = self.expect("POST", "/api/workspaces", 201, who,
                                json={"name": "Calibration workspace"}).json()["id"]

        def cleanup():
            with self.admin.begin() as conn:
                conn.execute(text("DELETE FROM echograph.recordings WHERE workspace_id=:w"),
                             {"w": UUID(workspace)})
                conn.execute(text("DELETE FROM echograph.workspaces WHERE id=:w"),
                             {"w": UUID(workspace)})
        self.addCleanup(cleanup)
        return workspace

    def upload(self, space, seconds, who="owner"):
        return self.expect("POST", f"/api/workspaces/{space}/recordings", 201, who,
                           headers={"Content-Type": "audio/wav",
                                    "X-Recording-Filename": "calibration.wav",
                                    "X-Recording-Title": "Nonmusical silence",
                                    "X-Recording-Authorized": "true"},
                           content=silence(seconds)).json()

    def test_private_upload_worker_graph_and_abstention(self):
        wid = self.workspace("owner")
        other = self.workspace("outsider")
        with self.admin.begin() as conn:
            conn.execute(text("""
                INSERT INTO echograph.workspace_memberships(workspace_id,user_id,role)
                VALUES (:w,:p,'viewer')
            """), {"w": UUID(wid), "p": self.identities["viewer"]})

        # Different durations yield different digests even though both are silent.
        first, second = [self.upload(wid, duration) for duration in (1, 2)]
        foreign = self.upload(other, 3, "outsider")
        recordings = f"/api/workspaces/{wid}/recordings"
        row = self.expect("GET", recordings, 200, "viewer")
        self.assertEqual({x["id"] for x in row.json()}, {first["id"], second["id"]})
        self.expect("GET", recordings, 404, "outsider")
        for obj in (first, second, foreign):
            self.assertNotIn("object_key", obj)
            self.assertNotIn("sha256_hex", obj)
        # Persistent originals only (no staged copies or derived audio files).
        self.assertCountEqual([p.read_bytes() for p in self.root.rglob("*") if p.is_file()],
                              [silence(1), silence(2), silence(3)])

        for space, rec, who in ((wid, first, "owner"), (wid, second, "owner"),
                                (other, foreign, "outsider")):
            path = f"/api/workspaces/{space}/recordings/{rec['id']}/analysis"
            queued = self.expect("POST", path, 202, who).json()
            self.assertEqual((queued["status"], queued["attempts"]), ("queued", 0))
            self.assertEqual(self.expect("POST", path, 202, who).json()["id"], queued["id"])
            self.assertEqual(process_next(self.worker_jobs, self.worker_results, self.storage),
                             Outcome.SUCCEEDED)
            finished = self.expect("GET", path, 200, who).json()
            self.assertEqual((finished["id"], finished["status"], finished["attempts"],
                              finished["failure_code"]), (queued["id"], "succeeded", 1, None))
            self.assertNotIn("lease_token", finished)
            actual = self.results.get_result(self.identities[who], UUID(space), UUID(rec["id"]))
            self.assertEqual(actual["payload"]["acoustic"]["overall"]["silence_fraction"], 1)
            self.assertEqual(actual["payload"]["acoustic"]["overall"]["rms"], 0)
        self.assertEqual(process_next(self.worker_jobs, self.worker_results, self.storage),
                         Outcome.IDLE)

        source = recordings + "/" + first["id"]
        self.expect("GET", source + "/analysis", 200, "viewer")
        self.expect("GET", source + "/analysis", 404, "outsider")
        self.expect("POST", source + "/analysis", 404, "viewer")
        self.expect("POST", source + "/retrieval-index", 404)
        for component in ("acoustic", "pitch_class"):
            data = self.expect("GET", source + "/similar", 200, "viewer",
                               params={"component": component}).json()
            self.assertEqual(data["status"], "insufficient_query_evidence")
            self.assertEqual(data["matches"], [])
        with self.admin.connect() as conn:
            self.assertEqual(conn.execute(text("""
                SELECT count(*) FROM echograph.retrieval_vectors v
                JOIN echograph.analysis_jobs j ON j.id=v.job_id WHERE j.workspace_id=:w
            """), {"w": UUID(wid)}).scalar_one(), 0)

        compare = source + "/compare/" + second["id"]
        answer = self.expect("GET", compare, 200, "viewer").json()
        self.assertEqual((answer["status"], answer["reason"], answer["matched_observations"]),
                         ("abstained", "insufficient_acoustic_evidence", 0))
        for field in ("source_span", "candidate_span", "source_coverage",
                      "candidate_coverage", "pitch_error_cents"):
            self.assertIsNone(answer[field])
        denied = self.expect("GET", compare, 404, "outsider")
        self.assertEqual(denied.json(), self.expect(
            "GET", source + "/compare/" + foreign["id"], 404).json())

        projects = f"/api/workspaces/{wid}/projects"
        project = self.expect("POST", projects, 201, json={"name": "Calibration project"}).json()["id"]
        ideas = projects + "/" + project + "/ideas"
        idea = self.expect("POST", ideas, 201, json={"name": "Calibration idea"}).json()["id"]
        graph = ideas + "/" + idea
        versions = graph + "/versions"
        a, b = [self.expect("POST", versions, 201, json={"recording_id": rec["id"]}).json()
                for rec in (first, second)]
        self.expect("POST", versions, 404, json={"recording_id": foreign["id"]})
        self.expect("POST", graph + "/links", 204, json={
            "parent_id": a["version_id"], "child_id": b["version_id"],
        })
        self.expect("POST", graph + "/links", 404, json={
            "parent_id": b["version_id"], "child_id": a["version_id"],
        })
        snapshot = self.expect("GET", versions, 200, "viewer").json()
        self.assertCountEqual(snapshot["versions"], [a, b])
        self.assertEqual(snapshot["links"], [{"parent_id": a["version_id"],
                                             "child_id": b["version_id"], "state": "manual"}])
        self.expect("GET", versions, 404, "outsider")

        # The same previously authorized identity loses access across every
        # composed route after a real membership revocation in the test DB.
        with self.admin.begin() as conn:
            conn.execute(text("""
                UPDATE echograph.workspace_memberships SET active=false
                WHERE workspace_id=:w AND user_id=:p
            """), {"w": UUID(wid), "p": self.identities["viewer"]})
        for path in (recordings, source + "/analysis", source + "/similar", compare, versions):
            self.expect("GET", path, 404, "viewer")
        self.expect("GET", compare, 200)
        self.expect("GET", versions, 200)
        self.assertCountEqual([p.read_bytes() for p in self.root.rglob("*") if p.is_file()],
                              [silence(1), silence(2), silence(3)])


if __name__ == "__main__":
    unittest.main()
