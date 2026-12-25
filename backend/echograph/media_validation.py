"""Bounded validation of already-staged, privately authorized upload bytes.

Linux worker boundary only. Never accepts an upload URL or uses the client's
filename as a filesystem path. A caller must first authorize workspace access
and securely stage an immutable file in its own private temporary directory.
This module does not store, publish, play, or verify legal rights to content.
"""
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import selectors
import stat
import subprocess
from time import monotonic
import unicodedata


MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_DURATION_SECONDS = 300
MAX_CHANNELS = 2
MAX_SAMPLE_RATE = 48_000
_PROBE_TIMEOUT = 5
_DECODE_TIMEOUT = 15
_PROBE_OUTPUT_LIMIT = 16_384
_DECODE_RATE = 8_000
_MAX_DECODE_BYTES = MAX_DURATION_SECONDS * _DECODE_RATE * 2

# Initial conservative profile validates PCM WAV only. Other containers
# need their own codec/protocol and malformed-input tests before being enabled.
_FORMATS = {
    ".wav": ("wav", {"audio/wav", "audio/x-wav", "audio/wave"},
             {"pcm_s16le", "pcm_s24le", "pcm_s32le", "pcm_u8", "pcm_f32le"}),
}
_STAGED_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,127}")


class MediaValidationError(ValueError):
    """Generic, non-identifying rejection safe for a public error response."""


@dataclass(frozen=True, repr=False)
class UploadMetadata:
    filename: str
    content_type: str
    title: str
    authorized: bool


@dataclass(frozen=True, repr=False)
class AudioValidation:
    size_bytes: int
    sha256_hex: str
    duration_seconds: float
    sample_rate: int
    channels: int
    codec: str
    format: str


def _display_text(value: object, max_length: int) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= max_length
        and bool(value.strip())
        and all(unicodedata.category(char)[0] != "C" for char in value)
        and not any(char in value for char in ("\u2028", "\u2029"))
    )


def validate_upload_metadata(
    *, filename: object, content_type: object, title: object, authorized: object
) -> UploadMetadata:
    """Validate descriptive metadata and require an explicit rights attestation."""
    if authorized is not True:
        raise MediaValidationError("Recording authorization required")
    if (
        not _display_text(filename, 160)
        or filename != filename.strip()
        or filename.startswith(".")
        or any(char in filename for char in ("/", "\\", ":"))
        or not _display_text(title, 120)
        or len(filename.encode("utf-8")) > 512
        or len(title.encode("utf-8")) > 480
    ):
        raise MediaValidationError("Invalid recording metadata")
    extension = Path(filename).suffix.lower()
    format_info = _FORMATS.get(extension)
    if not isinstance(content_type, str) or len(content_type) > 100 or not format_info:
        raise MediaValidationError("Unsupported audio format")
    if content_type.lower() not in format_info[1]:
        raise MediaValidationError("Unsupported audio format")
    return UploadMetadata(filename, content_type.lower(), title.strip(), True)


def _checked_fstat(fd: int) -> os.stat_result:
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != os.geteuid():
        raise MediaValidationError("Invalid staged recording")
    if not 0 < info.st_size <= MAX_FILE_BYTES:
        raise MediaValidationError("Recording size exceeds allowed bounds")
    return info


def _fingerprint(info: os.stat_result) -> tuple:
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _run_bounded(
    args: list[str], fd: int, *, timeout: float, cap: int, capture: bool
) -> bytes | int:
    """Read stdout in chunks; discard decoded audio instead of storing it.
    
    stderr is never captured/logged (may contain sensitive metadata). Process
    timeout and byte cap both apply independently; kill and reap on failure.
    """
    os.lseek(fd, 0, os.SEEK_SET)
    output = bytearray()
    total = 0
    deadline = monotonic() + timeout
    try:
        with subprocess.Popen(
            args, stdin=fd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            close_fds=True, env={"PATH": os.defpath, "LANG": "C"},
        ) as proc:
            try:
                with selectors.DefaultSelector() as selector:
                    selector.register(proc.stdout, selectors.EVENT_READ)
                    while True:
                        remaining = deadline - monotonic()
                        if remaining <= 0 or not selector.select(remaining):
                            raise MediaValidationError("Recording validation timed out")
                        chunk = os.read(proc.stdout.fileno(), 65_536)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > cap:
                            raise MediaValidationError("Recording exceeds validation bounds")
                        if capture:
                            output.extend(chunk)
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise MediaValidationError("Recording validation timed out")
                if proc.wait(timeout=remaining) != 0:
                    raise MediaValidationError("Invalid audio recording")
            except subprocess.TimeoutExpired:
                raise MediaValidationError("Recording validation timed out") from None
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
    except OSError:
        raise MediaValidationError("Media validation unavailable") from None
    return bytes(output) if capture else total


def validate_audio_file(
    directory: Path, staged_name: str, metadata: UploadMetadata
) -> AudioValidation:
    """Check staged bytes using ffprobe and a bounded complete FFmpeg decode.

    The directory is an absolute, nonsymlink, caller-owned private directory
    (mode 0700), and the name is a single generated component. No user
    filename, URL or filesystem pathname is passed to FFmpeg: input is the
    opened regular-file descriptor via pipe:0 with a pipe-only protocol
    whitelist. The caller owns cleanup and must keep staging immutable.
    """
    if not isinstance(metadata, UploadMetadata):
        raise MediaValidationError("Invalid recording metadata")
    metadata = validate_upload_metadata(
        filename=metadata.filename, content_type=metadata.content_type,
        title=metadata.title, authorized=metadata.authorized,
    )
    if not isinstance(staged_name, str) or not _STAGED_NAME.fullmatch(staged_name):
        raise MediaValidationError("Invalid staged recording")
    demuxer, _, codecs = _FORMATS[Path(metadata.filename).suffix.lower()]
    dir_fd = file_fd = None
    try:
        if not isinstance(directory, Path) or not directory.is_absolute() or directory.resolve(strict=True) != directory:
            raise MediaValidationError("Invalid staged recording")
        dir_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        dir_info = os.fstat(dir_fd)
        if dir_info.st_uid != os.geteuid() or dir_info.st_mode & 0o077:
            raise MediaValidationError("Invalid staged recording")
        file_fd = os.open(
            staged_name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd
        )
        before = _checked_fstat(file_fd)
        common = [
            "-v", "error", "-max_alloc", "33554432",
            "-probesize", "1048576", "-analyzeduration", "5000000",
            "-protocol_whitelist", "pipe", "-f", demuxer,
        ]
        probe = _run_bounded(
            ["ffprobe", *common, "-i", "pipe:0", "-show_entries",
             "stream=codec_type,codec_name,sample_rate,channels", "-of", "json"],
            file_fd, timeout=_PROBE_TIMEOUT, cap=_PROBE_OUTPUT_LIMIT, capture=True,
        )
        try:
            streams = json.loads(probe)["streams"]
            if not isinstance(streams, list) or len(streams) != 1:
                raise ValueError
            stream = streams[0]
            if stream["codec_type"] != "audio" or stream["codec_name"] not in codecs:
                raise ValueError
            sample_rate = int(stream["sample_rate"])
            channels = int(stream["channels"])
            if not 8000 <= sample_rate <= MAX_SAMPLE_RATE or not 1 <= channels <= MAX_CHANNELS:
                raise ValueError
            codec = stream["codec_name"]
        except (ValueError, TypeError, KeyError):
            raise MediaValidationError("Unsupported audio stream") from None

        count = _run_bounded(
            ["ffmpeg", "-nostdin", "-xerror", *common, "-err_detect", "explode",
             "-threads", "1", "-i", "pipe:0", "-map", "0:a:0", "-vn", "-sn", "-dn",
             "-filter_threads", "1", "-threads", "1", "-ac", "1", "-ar", str(_DECODE_RATE),
             "-c:a", "pcm_s16le", "-f", "s16le", "pipe:1"],
            file_fd, timeout=_DECODE_TIMEOUT, cap=_MAX_DECODE_BYTES, capture=False,
        )
        if count <= 0 or count % 2:
            raise MediaValidationError("Invalid audio recording")
        os.lseek(file_fd, 0, os.SEEK_SET)
        hasher = sha256()
        size = 0
        while chunk := os.read(file_fd, 65_536):
            size += len(chunk)
            if size > MAX_FILE_BYTES:
                raise MediaValidationError("Recording size exceeds allowed bounds")
            hasher.update(chunk)
        if size != before.st_size or _fingerprint(before) != _fingerprint(_checked_fstat(file_fd)):
            raise MediaValidationError("Staged recording changed during validation")
        return AudioValidation(
            size, hasher.hexdigest(), count / (2 * _DECODE_RATE),
            sample_rate, channels, codec, Path(metadata.filename).suffix.lower()[1:],
        )
    except (OSError, RuntimeError):
        raise MediaValidationError("Invalid staged recording") from None
    finally:
        if file_fd is not None:
            os.close(file_fd)
        if dir_fd is not None:
            os.close(dir_fd)
