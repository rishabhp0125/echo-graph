"""Local HTTP + PostgreSQL passage workflow using abstract contract evidence.

This is an authorization/serialization regression, not a musical accuracy
benchmark. No audio file, external provider, or generated music is involved.
"""
from hashlib import sha256
import os
import unittest
from uuid import uuid4

from fastapi.testclient import TestClient

from echograph.api import create_app
from echograph.audio_features import _extract_pcm
from test_temporal_alignment import VALUES, evidence


@unittest.skipUnless(os.environ.get("TEST_DATABASE_URL"), "Disposable PostgreSQL unavailable")
class PassageWorkflowTests(unittest.TestCase):
    def test_persist_index_search_and_revoke(self):
        from sqlalchemy import create_engine, event, text
        from sqlalchemy.engine import make_url
        from echograph.deletion_store import DeletionStore
        from echograph.job_store import JobStore, WorkerJobStore
        from echograph.media_validation import AudioValidation, UploadMetadata
        from echograph.recording_store import RecordingStore
        from echograph.result_store import ResultStore, WorkerResultStore
        from echograph.retrieval_vector_store import RetrievalVectorStore
        from echograph.workspace_store import WorkspaceStore

        url = make_url(os.environ["TEST_DATABASE_URL"])
        if (url.drivername != "postgresql+psycopg" or url.database != "echograph_test"
                or url.host not in {"localhost", "127.0.0.1", "::1"} or url.query):
            self.fail("Disposable local PostgreSQL echograph_test required")
        admin = create_engine(url, hide_parameters=True)
        self.addCleanup(admin.dispose)

        def role_engine(role):
            engine = create_engine(url, hide_parameters=True)
            self.addCleanup(engine.dispose)
            @event.listens_for(engine, "connect")
            def set_role(connection, _):
                with connection.cursor() as cursor:
                    cursor.execute(f"SET ROLE {role}")
                connection.commit()
            return engine

        api = role_engine("echograph_workspace_runtime")
        worker = role_engine("echograph_analysis_worker_runtime")
        results, vectors = ResultStore(api), RetrievalVectorStore(api)
        jobs, worker_jobs, worker_results = JobStore(api), WorkerJobStore(worker), WorkerResultStore(worker)
        owner, viewer, outsider = uuid4(), uuid4(), uuid4()

        def workspace(principal):
            wid = WorkspaceStore(api).create_workspace(principal, "Passage contract test")["id"]
            def cleanup():
                with admin.begin() as conn:
                    for table in ("pending_recording_deletions", "recordings", "workspaces"):
                        column = "id" if table == "workspaces" else "workspace_id"
                        conn.execute(text(f"DELETE FROM echograph.{table} WHERE {column}=:w"), {"w": wid})
            self.addCleanup(cleanup)
            return wid

        wid, other = workspace(owner), workspace(outsider)
        with admin.begin() as conn:
            conn.execute(text("""
                INSERT INTO echograph.workspace_memberships(workspace_id,user_id,role)
                VALUES (:w,:p,'viewer')
            """), {"w": wid, "p": viewer})

        app = create_app(WorkspaceStore(api), {"owner": owner, "viewer": viewer,
                        "outside": outsider}.get, analysis_result_store=results,
                         retrieval_vector_store=vectors)
        client = TestClient(app)
        self.addCleanup(client.close)

        def auth(who):
            return {"Authorization": "Bearer " + who}

        def path(space, rec):
            return f"/api/workspaces/{space}/recordings/{rec}"

        def completed(principal, space, values, identity):
            pitch = evidence(values)
            # Existing constant nonmusical calibration contract, not a
            # realization of the abstract pitch values.
            acoustic = _extract_pcm((8192).to_bytes(2, "little", signed=True) * pitch.sample_count)
            metadata = UploadMetadata("contract.wav", "audio/wav", "Fixture", True)
            validation = AudioValidation(44, sha256(uuid4().bytes).hexdigest(),
                                         acoustic.duration_seconds, 8000, 1, "pcm_s16le", "wav")
            rec = RecordingStore(api).create_recording(principal, space, metadata, validation, uuid4())["id"]
            job = jobs.enqueue(principal, space, rec)
            lease = worker_jobs.claim_next()
            self.assertEqual(lease.id, job["id"])
            self.assertTrue(worker_results.complete(lease, acoustic, pitch))
            res = client.post(path(space, rec) + "/retrieval-index", headers=auth(identity))
            self.assertEqual(res.status_code, 204, res.text)
            return rec

        source = completed(owner, wid, (450.0, 450.0, *VALUES, 500.0), "owner")
        candidate = completed(owner, wid, (700.0, *VALUES, 600.0, 600.0), "owner")
        unrelated = completed(owner, wid, tuple(x + 400 for x in VALUES), "owner")
        hidden = completed(outsider, other, VALUES, "outside")
        endpoint = path(wid, source) + "/passages"

        response = client.get(endpoint, headers=auth("viewer"))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        data = response.json()
        self.assertEqual(data["status"], "ranked")
        self.assertEqual([m["recording_id"] for m in data["matches"]], [str(candidate)])
        alignment = data["matches"][0]["alignment"]
        self.assertEqual(alignment["matched_observations"], 10)
        self.assertEqual(alignment["source_span"]["start_seconds"], 1.0)
        self.assertEqual(alignment["candidate_span"]["start_seconds"], 0.5)
        for value in (str(hidden), str(unrelated), "job_id", "pitch_hz", "payload", "object_key"):
            self.assertNotIn(value, response.text)
        self.assertEqual(client.get(endpoint, headers=auth("outside")).status_code, 404)
        self.assertEqual(client.get(path(other, hidden) + "/passages",
                                    headers=auth("owner")).status_code, 404)

        with admin.begin() as conn:
            conn.execute(text("""
                UPDATE echograph.workspace_memberships SET active=false
                WHERE workspace_id=:w AND user_id=:p
            """), {"w": wid, "p": viewer})
        self.assertEqual(client.get(endpoint, headers=auth("viewer")).status_code, 404)

        # Simulate the owner-only erasure request against disposable metadata;
        # no actual file exists. Its vector/result must not remain searchable.
        self.assertTrue(DeletionStore(api).request(owner, wid, candidate))
        response = client.get(endpoint, headers=auth("owner"))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["status"], "no_comparable_passages")
        self.assertEqual(response.json()["matches"], [])


if __name__ == "__main__":
    unittest.main()
