"""Atomic hosted upload promotion integration on disposable PostgreSQL only.

Synthetic metadata and digests, no actual audio, storage, or provider access.
"""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import os
import json
from threading import Barrier
import unittest
from uuid import uuid4

import httpx
from sqlalchemy import create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError, IntegrityError

from echograph.recording_store import RecordingStore
from echograph.hosted_ingestion import HostedRecordingIngestion
from echograph.hosted_storage import HostedObjectTransport
from echograph.hosted_upload_reservations import HostedUploadReservation, HostedUploadReservations
from echograph.media_validation import AudioValidation, UploadMetadata
from echograph.private_storage import StorageError
from echograph.workspace_store import WorkspaceStore


_TEST_URL = os.environ.get("TEST_DATABASE_URL")
_MIB = 1024 * 1024
_RESERVE = text("""SELECT echograph.reserve_hosted_upload(
    :p,:w,:k,:t,:size,CAST(:digest AS varchar))""")
_BEGIN = text("SELECT echograph.begin_hosted_upload(:p,:w,:k,:t)")
_CANCEL = text("SELECT echograph.cancel_unstarted_hosted_upload(:p,:w,:k,:t)")
_PROMOTE = text("""SELECT echograph.promote_hosted_upload(
    :p,:w,:k,:t,:recording,:size,CAST(:digest AS varchar),
    CAST(:filename AS varchar),CAST(:title AS varchar),CAST(:content_type AS varchar),
    :authorized,CAST(:duration AS double precision),:sample_rate,:channels,
    CAST(:codec AS text),CAST(:format AS text))""")


@unittest.skipUnless(_TEST_URL, "Disposable PostgreSQL unavailable")
class HostedUploadPromotionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        url = make_url(_TEST_URL)
        if url.get_backend_name() != "postgresql" or url.database != "echograph_test":
            raise ValueError("disposable PostgreSQL echograph_test required")
        cls.admin = create_engine(url, hide_parameters=True)
        cls.addClassCleanup(cls.admin.dispose)

        def role_engine(role):
            engine = create_engine(url, hide_parameters=True)

            @event.listens_for(engine, "connect")
            def set_role(connection, _):
                with connection.cursor() as cursor:
                    cursor.execute(f"SET ROLE {role}")
                connection.commit()

            cls.addClassCleanup(engine.dispose)
            return engine

        cls.api = role_engine("echograph_workspace_runtime")
        cls.analysis = role_engine("echograph_analysis_worker_runtime")
        cls.eraser = role_engine("echograph_deletion_worker_runtime")
        cls.recordings = RecordingStore(cls.api)

    def workspace(self):
        owner = uuid4()
        workspace = WorkspaceStore(self.admin).create_workspace(
            owner, "Promotion integration"
        )["id"]

        def cleanup():
            with self.admin.begin() as conn:
                for table in ("hosted_upload_reservations", "pending_recording_deletions",
                              "recordings", "workspaces"):
                    column = "id" if table == "workspaces" else "workspace_id"
                    conn.execute(text(f"DELETE FROM echograph.{table} WHERE {column}=:w"),
                                 {"w": workspace})

        self.addCleanup(cleanup)
        return owner, workspace

    def member(self, workspace, role, active=True):
        principal = uuid4()
        with self.admin.begin() as conn:
            conn.execute(text("""INSERT INTO echograph.workspace_memberships
                (workspace_id,user_id,role,active) VALUES (:w,:p,:role,:active)"""),
                {"w": workspace, "p": principal, "role": role, "active": active})
        return principal

    def args(self, owner, workspace, **overrides):
        return dict(p=owner, w=workspace, k=uuid4(), t=uuid4(), recording=uuid4(),
                    size=44, digest=sha256(uuid4().bytes).hexdigest(),
                    filename="fixture.wav", title="Fixture", content_type="audio/wav",
                    authorized=True, duration=1.0, sample_rate=8000, channels=1,
                    codec="pcm_s16le", format="wav") | overrides

    def call(self, statement, params, engine=None):
        with (engine or self.api).begin() as conn:
            conn.execute(text("SET LOCAL lock_timeout = '5s'"))
            return conn.execute(statement, params).scalar_one()

    def reserve(self, params, started=True):
        self.assertEqual(self.call(_RESERVE, params), "reserved")
        if started:
            self.assertTrue(self.call(_BEGIN, params))

    def counts(self, workspace):
        with self.api.connect() as conn:
            return conn.execute(text("""SELECT count(*), coalesce(sum(size_bytes),0)
                FROM echograph.recording_allocations WHERE workspace_id=:w"""),
                {"w": workspace}).one()

    def reservation(self, params):
        with self.admin.connect() as conn:
            return conn.execute(text("""SELECT started,size_bytes,sha256_hex
                FROM echograph.hosted_upload_reservations WHERE object_key=:k
                AND workspace_id=:w AND principal_id=:p AND attempt_token=:t"""),
                params).one_or_none()

    def assert_retained(self, params, started=True):
        self.assertEqual(self.reservation(params),
                         (started, params["size"], params["digest"]))

    def test_promotes_exact_metadata_and_does_not_replay(self):
        owner, workspace = self.workspace()
        args = self.args(owner, workspace)
        self.reserve(args)
        self.assertTrue(self.call(_PROMOTE, args))
        self.assertIsNone(self.reservation(args))
        self.assertEqual(self.counts(workspace), (1, 44))
        results = self.recordings.list_recordings(owner, workspace)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["id"], args["recording"])
        self.assertEqual(results[0]["filename"], args["filename"])
        self.assertEqual(results[0]["title"], args["title"])
        self.assertEqual(results[0]["content_type"], args["content_type"])
        self.assertEqual(results[0]["sample_rate"], args["sample_rate"])
        self.assertEqual(results[0]["duration_seconds"], args["duration"])
        self.assertNotIn("object_key", results[0])
        with self.admin.connect() as conn:
            internal = conn.execute(text("""SELECT object_key,sha256_hex,uploader_id,rights_attested
                FROM echograph.recordings WHERE id=:recording"""), args).one()
        self.assertEqual(internal, (args["k"], args["digest"], owner, True))
        self.assertFalse(self.call(_PROMOTE, args))
        self.assertFalse(self.call(_PROMOTE, args | {"recording": uuid4()}))
        self.assertFalse(self.call(_BEGIN, args))
        self.assertFalse(self.call(_CANCEL, args))
        self.assertEqual(self.call(_RESERVE, self.args(owner, workspace, k=args["k"])),
                         "conflict")
        self.assertEqual(self.counts(workspace), (1, 44))

    def test_unstarted_and_wrong_ticket_or_metadata_never_consume_reservation(self):
        owner, workspace = self.workspace()
        other, other_workspace = self.workspace()
        editor = self.member(workspace, "editor")
        args = self.args(owner, workspace)
        self.reserve(args, started=False)
        self.assertFalse(self.call(_PROMOTE, args))
        self.assert_retained(args, started=False)
        self.assertTrue(self.call(_BEGIN, args))
        for change in ({"p": editor}, {"p": other}, {"w": other_workspace},
                       {"k": uuid4()}, {"t": uuid4()}, {"size": 45},
                       {"digest": "f" * 64}, {"authorized": False},
                       {"recording": None}):
            with self.subTest(change=tuple(change)):
                self.assertFalse(self.call(_PROMOTE, args | change))
                self.assert_retained(args)
        self.assertEqual(self.recordings.list_recordings(owner, workspace), [])
        self.assertEqual(self.recordings.list_recordings(other, other_workspace), [])
        self.assertEqual(self.counts(workspace), (1, 44))
        self.assertTrue(self.call(_PROMOTE, args))

    def test_revocation_after_begin_preserves_allocation_without_recording(self):
        owner, workspace = self.workspace()
        contributor = self.member(workspace, "contributor")
        args = self.args(contributor, workspace)
        self.reserve(args)
        with self.api.begin() as conn:
            self.assertTrue(conn.execute(text("SELECT echograph.workspace_revoke_member(:o,:w,:p)"),
                                         {"o": owner, "w": workspace,
                                          "p": contributor}).scalar_one())
        self.assertFalse(self.call(_PROMOTE, args))
        self.assertFalse(self.call(_PROMOTE, args | {"p": owner}))
        self.assert_retained(args)
        self.assertEqual(self.counts(workspace), (1, 44))
        self.assertEqual(self.recordings.list_recordings(owner, workspace), [])

    def test_promotion_at_byte_cap_does_not_double_count_or_release_capacity(self):
        owner, workspace = self.workspace()
        tickets = [self.args(owner, workspace, size=20 * _MIB) for _ in range(5)]
        for args in tickets:
            self.reserve(args)
        self.assertEqual(self.counts(workspace), (5, 100 * _MIB))
        self.assertEqual(self.call(_RESERVE, self.args(owner, workspace)), "quota")
        for args in tickets:
            self.assertTrue(self.call(_PROMOTE, args))
            self.assertEqual(self.counts(workspace), (5, 100 * _MIB))
            self.assertIsNone(self.reservation(args))
        self.assertEqual(len(self.recordings.list_recordings(owner, workspace)), 5)
        self.assertEqual(self.call(_RESERVE, self.args(owner, workspace)), "quota")

    def test_transaction_rollback_and_duplicate_recording_id_preserve_ticket(self):
        owner, workspace = self.workspace()
        first = self.args(owner, workspace)
        self.reserve(first)
        with self.api.begin() as conn:
            self.assertTrue(conn.execute(_PROMOTE, first).scalar_one())
            conn.rollback()
        self.assert_retained(first)
        self.assertEqual(self.recordings.list_recordings(owner, workspace), [])
        self.assertTrue(self.call(_PROMOTE, first))
        second = self.args(owner, workspace)
        self.reserve(second)
        for invalid in ({"recording": first["recording"]}, {"channels": 3}):
            with self.subTest(field=tuple(invalid)):
                with self.assertRaises(IntegrityError):
                    self.call(_PROMOTE, second | invalid)
                self.assert_retained(second)
        self.assertEqual(self.counts(workspace), (2, 88))
        self.assertEqual(len(self.recordings.list_recordings(owner, workspace)), 1)
        self.assertTrue(self.call(_PROMOTE, second))
        self.assertEqual(self.counts(workspace), (2, 88))

    def test_concurrent_promotion_of_same_ticket_has_one_winner(self):
        owner, workspace = self.workspace()
        args = self.args(owner, workspace)
        self.reserve(args)
        barrier = Barrier(2, timeout=10)
        record_ids = (args["recording"], uuid4())

        def compete(record_id):
            barrier.wait()
            return self.call(_PROMOTE, args | {"recording": record_id})

        with ThreadPoolExecutor(max_workers=2) as executor:
            outcomes = list(executor.map(compete, record_ids, timeout=20))
        self.assertEqual(sorted(outcomes), [False, True])
        live = self.recordings.list_recordings(owner, workspace)
        self.assertEqual([row["id"] for row in live], [record_ids[outcomes.index(True)]])
        self.assertIsNone(self.reservation(args))
        self.assertEqual(self.counts(workspace), (1, 44))

    def test_integrated_coordinator_with_real_db_and_mock_private_transport(self):
        owner, workspace = self.workspace()
        content = b"synthetic nonaudio orchestration fixture"
        validated = AudioValidation(len(content), sha256(content).hexdigest(),
                                    1.0, 8000, 1, "pcm_s16le", "wav")
        metadata = UploadMetadata("fixture.wav", "audio/wav", "Fixture", True)
        requests = []

        def handler(request):
            requests.append(request)
            key = request.url.path.split("/")[-1]
            if request.method == "POST":
                self.assertEqual(request.content, content)
                body = json.dumps({"Key": "private-recordings/" + key}).encode()
                return httpx.Response(200, stream=httpx.ByteStream(body))
            self.assertEqual(request.method, "GET")
            return httpx.Response(200, stream=httpx.ByteStream(content))

        transport = HostedObjectTransport(
            project_ref="abcdefghijklmnopqrst", bucket="private-recordings",
            api_key="test-key", bearer_token="test-token",
            transport=httpx.MockTransport(handler),
        )
        self.addCleanup(transport.close)
        service = HostedRecordingIngestion(HostedUploadReservations(self.api), transport)
        recording = service.ingest(owner, workspace, metadata, validated, content)
        self.assertEqual([r.method for r in requests], ["POST", "GET"])
        self.assertEqual(requests[1].url.path, requests[0].url.path.replace(
            "/object/", "/object/authenticated/", 1))
        self.assertEqual(self.counts(workspace), (1, len(content)))
        self.assertEqual(self.recordings.list_recordings(owner, workspace)[0]["id"], recording)

    def test_integrated_revocation_during_transfer_preserves_reservation(self):
        owner, workspace = self.workspace()
        contributor = self.member(workspace, "contributor")
        content = b"synthetic nonaudio verification fixture"
        validated = AudioValidation(len(content), sha256(content).hexdigest(),
                                    1.0, 8000, 1, "pcm_s16le", "wav")
        metadata = UploadMetadata("fixture.wav", "audio/wav", "Fixture", True)
        requests = []

        def handler(request):
            requests.append(request)
            key = request.url.path.split("/")[-1]
            if request.method == "POST":
                with self.api.begin() as conn:
                    self.assertTrue(conn.execute(text(
                        "SELECT echograph.workspace_revoke_member(:o,:w,:p)"),
                        {"o": owner, "w": workspace, "p": contributor}).scalar_one())
                body = json.dumps({"Key": "private-recordings/" + key}).encode()
                return httpx.Response(200, stream=httpx.ByteStream(body))
            self.assertEqual(request.method, "GET")
            return httpx.Response(200, stream=httpx.ByteStream(content))

        transport = HostedObjectTransport(
            project_ref="abcdefghijklmnopqrst", bucket="private-recordings",
            api_key="test-key", bearer_token="test-token",
            transport=httpx.MockTransport(handler),
        )
        self.addCleanup(transport.close)
        service = HostedRecordingIngestion(HostedUploadReservations(self.api), transport)
        with self.assertRaises(StorageError):
            service.ingest(contributor, workspace, metadata, validated, content)
        self.assertEqual([r.method for r in requests], ["POST", "GET"])
        self.assertEqual(self.recordings.list_recordings(owner, workspace), [])
        self.assertEqual(self.counts(workspace), (1, len(content)))
        with self.admin.connect() as conn:
            row = conn.execute(text("""
                SELECT started,quiescent_verified,object_key,attempt_token,
                       size_bytes,sha256_hex
                FROM echograph.hosted_upload_reservations WHERE workspace_id=:w
            """), {"w": workspace}).one()
            self.assertEqual((row.started, row.quiescent_verified), (True, True))
            ticket = HostedUploadReservation(contributor, workspace, row.object_key,
                                             row.attempt_token, row.size_bytes, row.sha256_hex)
        reservations = HostedUploadReservations(self.api)
        self.assertEqual(reservations.recover(contributor, ticket), "unavailable")
        self.assertEqual(reservations.recover(owner, ticket), "queued")
        self.assertEqual(reservations.recover(owner, ticket), "unavailable")
        self.assertEqual(self.counts(workspace), (1, len(content)))
        with self.admin.connect() as conn:
            self.assertEqual(conn.execute(text("""
                SELECT object_key,size_bytes FROM echograph.pending_recording_deletions
                WHERE workspace_id=:w
            """), {"w": workspace}).one(), (ticket.object_key, len(content)))
        self.assertEqual([r.method for r in requests], ["POST", "GET"])

    def test_worker_privilege_denied_and_stale_snapshot_fails_closed(self):
        owner, workspace = self.workspace()
        args = self.args(owner, workspace)
        self.reserve(args)
        for engine in (self.analysis, self.eraser):
            with self.assertRaises(DBAPIError) as error:
                self.call(_PROMOTE, args, engine)
            self.assertEqual(error.exception.orig.sqlstate, "42501")
        with self.api.connect() as conn:
            conn = conn.execution_options(isolation_level="REPEATABLE READ")
            with conn.begin():
                self.assertFalse(conn.execute(_PROMOTE, args).scalar_one())
        self.assert_retained(args)
        self.assertEqual(self.recordings.list_recordings(owner, workspace), [])
        self.assertTrue(self.call(_PROMOTE, args))


if __name__ == "__main__":
    unittest.main()
