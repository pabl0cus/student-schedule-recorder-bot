"""Admission and capture disk guards; existing failed originals are retained."""

import math
import os
import shutil
from pathlib import Path

from ..media import recording_rates
from ..parsing import UserError

LOW_DISK_BYTES = 256 * 1024**2


def validate_environment():
    recording_rates(int(os.getenv("RECORDING_TARGET_BYTES_PER_HOUR", "100000000")))
    grace = float(os.getenv("MEET_ALONE_GRACE_SECONDS", "120"))
    if not math.isfinite(grace) or grace <= 0:
        raise ValueError("MEET_ALONE_GRACE_SECONDS must be positive and finite")


def ensure_space(folder: Path, max_seconds: int):
    target = int(os.getenv("RECORDING_TARGET_BYTES_PER_HOUR", "100000000"))
    required = max(1024**3, int(target * max_seconds / 3600 * 1.3) + LOW_DISK_BYTES)
    if shutil.disk_usage(folder).free < required:
        raise UserError("На сервері недостатньо місця для нового запису. Оригінали збережено.")


def disk_exhausted(folder: Path) -> bool:
    return shutil.disk_usage(folder).free < LOW_DISK_BYTES
