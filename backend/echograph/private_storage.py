"""Private, bounded local upload storage for an authorized server-side caller.

This Linux development adapter is not durable cloud storage. The operator
provides a canonical private directory beneath trusted ancestors, inaccessible
to other users. Staging and persistence never use a client-provided filename;
authorization, upload concurrency, workspace quotas and database transactions
belong to the calling service. A crash may leave unreferenced local files; this
adapter does not implement a reconciliation job.
"""

from contextlib import contextmanager
from hashlib import sha256
import fcntl
import os
from pathlib import Path
import re
import stat
from threading import Lock
from typing import BinaryIO, Iterator
from uuid import UUID, uuid4

from .media_validation import MAX_FILE_BYTES
from .recording_contract import MAX_GLOBAL_RECORDINGS, MAX_GLOBAL_RECORDING_BYTES


_CHUNK_BYTES = 65_536
_MAX_STAGES = 4
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
_READ_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
_CREATE_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
_SHA256 = re.compile(r"[a-f0-9]{64}")


class StorageError(RuntimeError):
    """Generic failure, suitable for returning without private paths."""


class StorageSizeError(StorageError):
    """Staged recording is empty or too large."""


class StorageCollisionError(StorageError):
    """Object already exists; it has not been changed or deleted."""


def _identity(info: os.stat_result) -> tuple[int, int]:
    return info.st_dev, info.st_ino


def _private_directory(info: os.stat_result) -> bool:
    return (
        stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.geteuid()
        and not info.st_mode & 0o077
    )


def _private_file(info: os.stat_result) -> bool:
    return (
        stat.S_ISREG(info.st_mode)
        and info.st_uid == os.geteuid()
        and info.st_nlink == 1
        and not info.st_mode & 0o077
    )


def _fingerprint(info: os.stat_result) -> tuple:
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _key(object_key: UUID) -> str:
    if not isinstance(object_key, UUID):
        raise StorageError("Invalid private object key")
    return object_key.hex


class _VerifiedReader:
    """Bounded copy stream over an already opened immutable object descriptor."""

    def __init__(self, fd: int, size: int):
        self.fd = fd
        self.expected_size = size
        self.size = 0
        self.digest = sha256()

    def read(self, count: int) -> bytes:
        chunk = os.read(self.fd, min(count, self.expected_size - self.size + 1))
        self.size += len(chunk)
        if self.size > self.expected_size:
            raise StorageError("Private object verification failed")
        self.digest.update(chunk)
        return chunk


class PrivateStorage:
    """Store UUID-keyed immutable original bytes; there is no public read API."""

    def __init__(self, root: Path):
        self._root = root
        self._lock = Lock()
        self._active: dict[Path, tuple[str, tuple[int, int]]] = {}
        try:
            if not isinstance(root, Path) or not root.is_absolute() or root.resolve(strict=True) != root:
                raise StorageError("Invalid private storage configuration")
            fd = os.open(root, _DIR_FLAGS)
            try:
                info = os.fstat(fd)
                if not _private_directory(info):
                    raise StorageError("Invalid private storage configuration")
                self._root_identity = _identity(info)
            finally:
                os.close(fd)
        except (OSError, RuntimeError):
            raise StorageError("Invalid private storage configuration") from None

    def _open_root(self) -> int:
        fd = None
        try:
            if self._root.resolve(strict=True) != self._root:
                raise StorageError("Private storage unavailable")
            fd = os.open(self._root, _DIR_FLAGS)
            info = os.fstat(fd)
            if not _private_directory(info) or _identity(info) != self._root_identity:
                raise StorageError("Private storage unavailable")
            return fd
        except (OSError, RuntimeError):
            if fd is not None:
                os.close(fd)
            raise StorageError("Private storage unavailable") from None

    @contextmanager
    def stage(self, stream: BinaryIO) -> Iterator[tuple[Path, str]]:
        """Read bounded chunks into a new private directory; always clean up.

        The stream must be a bounded-time trusted server-side binary stream.
        Caller owns and closes the stream. The returned pair is valid only
        inside the context, and can be passed to validate_audio_file directly.
        """
        root_fd = self._open_root()
        directory_name = "stage-" + uuid4().hex
        name = uuid4().hex
        directory = self._root / directory_name
        directory_fd = None
        made_directory = False
        made_file = False
        registered = False
        try:
            try:
                # Reserve a bounded physical stage slot across cooperating
                # processes, including directories left behind by a crash.
                fcntl.flock(root_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                try:
                    self._check_stage_capacity(root_fd)
                    os.mkdir(directory_name, 0o700, dir_fd=root_fd)
                    made_directory = True
                finally:
                    fcntl.flock(root_fd, fcntl.LOCK_UN)
                directory_fd = os.open(directory_name, _DIR_FLAGS, dir_fd=root_fd)
                dir_info = os.fstat(directory_fd)
                if not _private_directory(dir_info):
                    raise StorageError("Private staging unavailable")
                file_fd = os.open(name, _CREATE_FLAGS, 0o600, dir_fd=directory_fd)
                made_file = True
                try:
                    with os.fdopen(file_fd, "wb", closefd=False) as target:
                        size = 0
                        while True:
                            requested = min(_CHUNK_BYTES, MAX_FILE_BYTES - size + 1)
                            chunk = stream.read(requested)
                            if not isinstance(chunk, bytes) or len(chunk) > requested:
                                raise StorageError("Invalid recording stream")
                            if not chunk:
                                break
                            size += len(chunk)
                            if size > MAX_FILE_BYTES:
                                raise StorageSizeError("Recording size exceeds allowed bounds")
                            target.write(chunk)
                        if not size:
                            raise StorageSizeError("Recording size exceeds allowed bounds")
                    # Staging is private and read-only before validation begins.
                    os.fchmod(file_fd, 0o400)
                finally:
                    os.close(file_fd)
                with self._lock:
                    self._active[directory] = (name, _identity(dir_info))
                    registered = True
            except OSError:
                raise StorageError("Private staging unavailable") from None
            yield directory, name
        finally:
            # Do not follow substituted links, and do not recursively remove
            # arbitrary contents. Only the files created here are removed.
            try:
                if registered:
                    with self._lock:
                        self._active.pop(directory, None)
                if made_file and directory_fd is not None:
                    try:
                        os.unlink(name, dir_fd=directory_fd)
                    except FileNotFoundError:
                        pass
                if made_directory:
                    os.rmdir(directory_name, dir_fd=root_fd)
            except OSError:
                raise StorageError("Private staging cleanup failed") from None
            finally:
                if directory_fd is not None:
                    os.close(directory_fd)
                os.close(root_fd)

    def _check_stage_capacity(self, root_fd: int) -> None:
        count = stages = 0
        with os.scandir(root_fd) as entries:
            for entry in entries:
                count += 1
                if count > MAX_GLOBAL_RECORDINGS + _MAX_STAGES:
                    raise StorageError("Private storage requires cleanup")
                if not re.fullmatch(r"stage-[a-f0-9]{32}", entry.name):
                    continue
                try:
                    info = entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    # A cooperating caller may be removing its own stage.
                    continue
                if not _private_directory(info):
                    raise StorageError("Private storage requires cleanup")
                stages += 1
                if stages >= _MAX_STAGES:
                    raise StorageSizeError("Private staging capacity reached")

    def _check_capacity(self, root_fd: int, incoming: int) -> None:
        # Count committed objects and abandoned pending files alike. All
        # persist calls serialize on the root descriptor; never follow links.
        count = size = stages = 0
        with os.scandir(root_fd) as entries:
            for entry in entries:
                info = entry.stat(follow_symlinks=False)
                name = entry.name
                if re.fullmatch(r"stage-[a-f0-9]{32}", name) and _private_directory(info):
                    stages += 1
                    if stages > _MAX_STAGES:
                        raise StorageError("Private storage requires cleanup")
                    continue
                if not re.fullmatch(r"(?:[a-f0-9]{32}|\.pending-[a-f0-9]{32})", name) or not _private_file(info):
                    raise StorageError("Private storage requires cleanup")
                count += 1
                size += info.st_size
                if count >= MAX_GLOBAL_RECORDINGS or size + incoming > MAX_GLOBAL_RECORDING_BYTES:
                    raise StorageSizeError("Private storage capacity reached")
        if count >= MAX_GLOBAL_RECORDINGS or size + incoming > MAX_GLOBAL_RECORDING_BYTES:
            raise StorageSizeError("Private storage capacity reached")

    def persist(
        self, directory: Path, generated_name: str, object_key: UUID,
        *, expected_size: int, expected_sha256: str,
    ) -> None:
        """Atomically publish the exact validated bytes under a fresh UUID.

        Use only the size and SHA-256 returned by validate_audio_file, ensuring
        staged bytes cannot silently diverge between validation and storage.
        The object key is owned by this call only on successful return.
        """
        destination = _key(object_key)
        if (
            type(expected_size) is not int or not 0 < expected_size <= MAX_FILE_BYTES
            or not isinstance(expected_sha256, str) or not _SHA256.fullmatch(expected_sha256)
            or not isinstance(directory, Path) or not isinstance(generated_name, str)
        ):
            raise StorageError("Invalid validated recording")
        # Holding this lock prevents teardown of the active stage during copy.
        with self._lock:
            active = self._active.get(directory)
            if active is None or active[0] != generated_name:
                raise StorageError("Invalid private staging reference")
            root_fd = self._open_root()
            directory_fd = file_fd = out_fd = None
            temp = ".pending-" + uuid4().hex
            made_temp = published = False
            try:
                directory_fd = os.open(directory.name, _DIR_FLAGS, dir_fd=root_fd)
                directory_info = os.fstat(directory_fd)
                if not _private_directory(directory_info) or _identity(directory_info) != active[1]:
                    raise StorageError("Invalid private staging reference")
                file_fd = os.open(generated_name, _READ_FLAGS, dir_fd=directory_fd)
                before = os.fstat(file_fd)
                if not _private_file(before) or before.st_size != expected_size:
                    raise StorageError("Validated recording changed")
                fcntl.flock(root_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                try:
                    os.stat(destination, dir_fd=root_fd, follow_symlinks=False)
                except FileNotFoundError:
                    pass
                else:
                    raise StorageCollisionError("Private object already exists")
                self._check_capacity(root_fd, expected_size)
                out_fd = os.open(temp, _CREATE_FLAGS, 0o600, dir_fd=root_fd)
                made_temp = True
                hasher = sha256()
                size = 0
                with os.fdopen(out_fd, "wb", closefd=False) as target:
                    while chunk := os.read(file_fd, min(_CHUNK_BYTES, MAX_FILE_BYTES - size + 1)):
                        size += len(chunk)
                        if size > expected_size:
                            raise StorageError("Validated recording changed")
                        hasher.update(chunk)
                        target.write(chunk)
                if (
                    size != expected_size or hasher.hexdigest() != expected_sha256
                    or _fingerprint(os.fstat(file_fd)) != _fingerprint(before)
                ):
                    raise StorageError("Validated recording changed")
                os.fchmod(out_fd, 0o400)
                os.fsync(out_fd)
                # Atomic no-replace publication; no user-controlled object paths.
                try:
                    os.link(temp, destination, src_dir_fd=root_fd, dst_dir_fd=root_fd, follow_symlinks=False)
                except FileExistsError:
                    raise StorageCollisionError("Private object already exists") from None
                published = True
                os.unlink(temp, dir_fd=root_fd)
                made_temp = False
                os.fsync(root_fd)
            except BaseException as error:
                # A failed call must not delete any earlier object's bytes.
                # Clean up only entries known to have been created by this call.
                try:
                    if published:
                        os.unlink(destination, dir_fd=root_fd)
                    if made_temp:
                        os.unlink(temp, dir_fd=root_fd)
                except OSError:
                    raise StorageError("Private storage cleanup failed") from None
                if isinstance(error, OSError):
                    raise StorageError("Private storage unavailable") from None
                raise
            finally:
                for fd in (out_fd, file_fd, directory_fd, root_fd):
                    if fd is not None:
                        os.close(fd)

    @contextmanager
    def stage_object(
        self, object_key: UUID, *, expected_size: int, expected_sha256: str,
    ) -> Iterator[tuple[Path, str]]:
        """Return an ephemeral verified copy for internal authorized analysis.

        The caller must resolve the key and expected metadata from the current
        access-controlled recording row, never from a client-supplied path or
        object key. No bytes are passed to analysis until size, digest and
        opened-object identity are verified. The original is never modified or
        deleted; the generated stage is private and cleaned on context exit.
        This is not a playback, URL or external read endpoint. Authorization
        and any final revocation checks remain the service's responsibility.
        """
        destination = _key(object_key)
        if (
            type(expected_size) is not int or not 0 < expected_size <= MAX_FILE_BYTES
            or not isinstance(expected_sha256, str) or not _SHA256.fullmatch(expected_sha256)
        ):
            raise StorageError("Invalid private object metadata")
        root_fd = self._open_root()
        file_fd = None
        try:
            try:
                file_fd = os.open(destination, _READ_FLAGS, dir_fd=root_fd)
                before = os.fstat(file_fd)
                if not _private_file(before) or before.st_size != expected_size:
                    raise StorageError("Private object verification failed")
            except OSError:
                raise StorageError("Private object unavailable") from None
            reader = _VerifiedReader(file_fd, expected_size)
            # stage() bounds and protects the copy independently. If checks
            # fail this context unwinds before yielding anything downstream.
            with self.stage(reader) as staged:
                try:
                    after = os.fstat(file_fd)
                    if (
                        reader.size != expected_size or reader.digest.hexdigest() != expected_sha256
                        or not _private_file(after)
                        or _fingerprint(after) != _fingerprint(before)
                    ):
                        raise StorageError("Private object verification failed")
                except OSError:
                    raise StorageError("Private object verification failed") from None
                os.close(file_fd)
                file_fd = None
                yield staged
        finally:
            if file_fd is not None:
                os.close(file_fd)
            os.close(root_fd)

    def delete(self, object_key: UUID) -> None:
        """Remove this caller-authorized object, if present, without following links."""
        destination = _key(object_key)
        root_fd = self._open_root()
        try:
            try:
                info = os.stat(destination, dir_fd=root_fd, follow_symlinks=False)
                if not _private_file(info):
                    raise StorageError("Invalid private object")
                os.unlink(destination, dir_fd=root_fd)
                os.fsync(root_fd)
            except FileNotFoundError:
                return
            except OSError:
                raise StorageError("Private storage unavailable") from None
        finally:
            os.close(root_fd)
