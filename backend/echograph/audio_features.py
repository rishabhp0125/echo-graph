"""Versioned acoustic baseline for previously validated, authorized staged WAV.

Internal Linux worker only: the caller authorizes current workspace access and
stages immutable bytes in its own private directory. The validated hash must
match those bytes before any analysis decode. No playback, composition,
reconstruction, publication, or persistent feature writes occur here.
"""
from array import array
from dataclasses import dataclass
from hashlib import sha256
from math import isfinite, sqrt
import os
from pathlib import Path
import sys

from .pitch_analysis import PitchAnalysis, analyze_pitch_pcm

from .media_validation import (
    AudioValidation, MediaValidationError, MAX_FILE_BYTES, MAX_DURATION_SECONDS,
    MAX_CHANNELS, MAX_SAMPLE_RATE, _DECODE_RATE, _DECODE_TIMEOUT,
    _MAX_DECODE_BYTES, _STAGED_NAME, _checked_fstat, _fingerprint, _run_bounded,
)


# Fixed configuration is part of this baseline's version. Values are measured
# on the decoder's mono mix, not original multichannel loudness or perceived
# silence; no calibrated musical confidence/tempo/pitch claim is made.
FEATURE_VERSION = "acoustic-mono-v1"
WINDOW_SECONDS = 2
HOP_SECONDS = 1
SILENCE_ABS_THRESHOLD = 327  # <= approximately 1% of signed PCM16 full scale
_FULL_SCALE = 32768
_SUPPORTED_CODECS = {"pcm_s16le", "pcm_s24le", "pcm_s32le", "pcm_u8", "pcm_f32le"}


class AudioFeatureError(ValueError):
    """Generic non-identifying failure; no file path or audio in the message."""


@dataclass(frozen=True, repr=False)
class AcousticStats:
    rms: float
    peak: float
    silence_fraction: float


@dataclass(frozen=True, repr=False)
class AcousticWindow:
    start_sample: int
    end_sample: int  # exclusive, in decoder sample coordinates
    start_seconds: float
    end_seconds: float
    stats: AcousticStats


@dataclass(frozen=True, repr=False)
class AudioFeatures:
    version: str
    sample_rate: int
    sample_count: int
    duration_seconds: float
    overall: AcousticStats
    windows: tuple[AcousticWindow, ...]


def _stats(samples: array, start: int, end: int) -> AcousticStats:
    square_sum = silent = peak = 0
    for i in range(start, end):
        sample = samples[i]
        amplitude = abs(sample)
        square_sum += sample * sample
        silent += amplitude <= SILENCE_ABS_THRESHOLD
        peak = max(peak, amplitude)
    n = end - start
    return AcousticStats(
        rms=sqrt(square_sum / n) / _FULL_SCALE,
        peak=peak / _FULL_SCALE,
        silence_fraction=silent / n,
    )


def _extract_pcm(decoded: bytes) -> AudioFeatures:
    """Reduce decoded PCM to bounded aggregates; retain no individual samples."""
    if not decoded or len(decoded) % 2 or len(decoded) > _MAX_DECODE_BYTES:
        raise AudioFeatureError("Invalid decoded recording")
    samples = array("h")
    samples.frombytes(decoded)
    if sys.byteorder != "little":
        samples.byteswap()
    n = len(samples)
    windows = []
    start = 0
    while start < n:
        end = min(start + WINDOW_SECONDS * _DECODE_RATE, n)
        windows.append(AcousticWindow(
            start, end, start / _DECODE_RATE, end / _DECODE_RATE,
            _stats(samples, start, end),
        ))
        if end == n:
            break
        start += HOP_SECONDS * _DECODE_RATE
    return AudioFeatures(
        FEATURE_VERSION, _DECODE_RATE, n, n / _DECODE_RATE,
        _stats(samples, 0, n), tuple(windows),
    )


def _decode_validated_pcm(
    directory: Path, staged_name: str, validated: AudioValidation,
) -> bytes:
    """Decode the exact validated bytes using a bounded real FFmpeg decode.

    This intentionally shares media_validation's open/stat and bounded process
    primitives and the same mono PCM16 decode profile. A future worker must
    maintain the caller-controlled private immutable staging contract and pass
    a trusted server-side AudioValidation, never an external client claim.
    """
    if (
        not isinstance(validated, AudioValidation)
        or validated.format != "wav"
        or not isinstance(validated.codec, str) or validated.codec not in _SUPPORTED_CODECS
        or type(validated.size_bytes) is not int
        or not 0 < validated.size_bytes <= MAX_FILE_BYTES
        or not isinstance(validated.sha256_hex, str)
        or len(validated.sha256_hex) != 64
        or any(c not in "0123456789abcdef" for c in validated.sha256_hex)
        or type(validated.duration_seconds) not in (int, float)
        or not isfinite(validated.duration_seconds)
        or not 0 < validated.duration_seconds <= MAX_DURATION_SECONDS
        or type(validated.sample_rate) is not int
        or not 8000 <= validated.sample_rate <= MAX_SAMPLE_RATE
        or type(validated.channels) is not int or not 1 <= validated.channels <= MAX_CHANNELS
        or not isinstance(staged_name, str) or not _STAGED_NAME.fullmatch(staged_name)
    ):
        raise AudioFeatureError("Validated recording required")

    dir_fd = file_fd = None
    try:
        if not isinstance(directory, Path) or not directory.is_absolute() or directory.resolve(strict=True) != directory:
            raise AudioFeatureError("Invalid staged recording")
        dir_fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        dir_info = os.fstat(dir_fd)
        if dir_info.st_uid != os.geteuid() or dir_info.st_mode & 0o077:
            raise AudioFeatureError("Invalid staged recording")
        file_fd = os.open(
            staged_name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd
        )
        before = _checked_fstat(file_fd)
        if before.st_size != validated.size_bytes:
            raise AudioFeatureError("Recording no longer matches validation")
        hasher = sha256()
        total = 0
        while chunk := os.read(file_fd, 65_536):
            total += len(chunk)
            if total > MAX_FILE_BYTES:
                raise AudioFeatureError("Recording exceeds analysis bounds")
            hasher.update(chunk)
        if (
            total != before.st_size
            or hasher.hexdigest() != validated.sha256_hex
            or _fingerprint(before) != _fingerprint(_checked_fstat(file_fd))
        ):
            raise AudioFeatureError("Recording no longer matches validation")

        # Do not pass a pathname or URL to FFmpeg. The process can read only
        # the already-open descriptor via pipe; outputs are bounded memory.
        decoded = _run_bounded(
            ["ffmpeg", "-nostdin", "-xerror", "-v", "error", "-max_alloc", "33554432",
             "-probesize", "1048576", "-analyzeduration", "5000000",
             "-protocol_whitelist", "pipe", "-f", "wav", "-err_detect", "explode",
             "-threads", "1", "-i", "pipe:0", "-map", "0:a:0", "-vn", "-sn", "-dn",
             "-filter_threads", "1", "-threads", "1", "-ac", "1", "-ar", str(_DECODE_RATE),
             "-c:a", "pcm_s16le", "-f", "s16le", "pipe:1"],
            file_fd, timeout=_DECODE_TIMEOUT, cap=_MAX_DECODE_BYTES, capture=True,
        )
        if (
            _fingerprint(before) != _fingerprint(_checked_fstat(file_fd))
            or len(decoded) != round(validated.duration_seconds * _DECODE_RATE) * 2
        ):
            raise AudioFeatureError("Recording no longer matches validation")
        return decoded
    except (MediaValidationError, OSError, RuntimeError):
        raise AudioFeatureError("Recording analysis unavailable") from None
    finally:
        if file_fd is not None:
            os.close(file_fd)
        if dir_fd is not None:
            os.close(dir_fd)

def extract_audio_features(
    directory: Path, staged_name: str, validated: AudioValidation,
) -> AudioFeatures:
    """Preserve the existing acoustic-only analysis interface."""
    return _extract_pcm(_decode_validated_pcm(directory, staged_name, validated))


def extract_audio_and_pitch(
    directory: Path, staged_name: str, validated: AudioValidation,
) -> tuple[AudioFeatures, PitchAnalysis]:
    """Internal bounded analysis; decode once, return aggregates and evidence only.

    Authorize the recording and verify the staged file before invoking this
    function. Neither the decoded PCM nor an asserted musical tonic is returned.
    """
    decoded = _decode_validated_pcm(directory, staged_name, validated)
    return _extract_pcm(decoded), analyze_pitch_pcm(decoded)
