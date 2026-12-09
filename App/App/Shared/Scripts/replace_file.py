"""Replacing or renaming a clip that something may still have open.

On Windows a file that's open can't be replaced or renamed - not even when
whatever has it open only reads it: os.replace() and os.rename() fail with
"Access is denied" (PermissionError). Right after a clip is saved, the clip
editor may be reading it (its thumbnail, waveforms, length: a few seconds of
ffmpeg each), and the clip is finished then - cut, stripped to its mix track,
renamed. So these wait for the file to be let go, up to WAIT_SECONDS, before
giving up with the error. Elsewhere they're os.replace() and os.rename().
rename_new() never replaces a file already there."""

import errno
import os
import sys
import time

WAIT_SECONDS = 15.0
POLL_SECONDS = 0.25


def _when_free(move, src, dst, wait_seconds, sleep):
    deadline = time.monotonic() + (WAIT_SECONDS if wait_seconds is None else wait_seconds)
    while True:
        try:
            return move(src, dst)
        except PermissionError:
            if sys.platform != "win32" or time.monotonic() >= deadline:
                raise
            sleep(POLL_SECONDS)


def replace(src, dst, wait_seconds=None, sleep=time.sleep):
    """os.replace(src, dst), once nothing has dst (or src) open."""
    return _when_free(os.replace, src, dst, wait_seconds, sleep)


def rename(src, dst, wait_seconds=None, sleep=time.sleep):
    """os.rename(src, dst), once nothing has src open."""
    return _when_free(os.rename, src, dst, wait_seconds, sleep)


def _rename_new(src, dst):
    if sys.platform == "win32":
        return os.rename(src, dst)  # never replaces there: FileExistsError
    # os.rename would replace dst. A hard link can't: made, then src dropped.
    try:
        os.link(src, dst)
    except FileExistsError:
        raise
    except OSError as exc:
        if exc.errno == errno.EXDEV or not os.path.exists(src):
            raise  # another drive (a copy's needed), or nothing to move
        # A drive without hard links (FAT, exFAT, some network shares): as close as it gets.
        if os.path.lexists(dst):
            raise FileExistsError(errno.EEXIST, "File exists", dst) from exc
        return os.rename(src, dst)
    try:
        os.remove(src)
    except OSError:
        os.remove(dst)  # not in both places
        raise
    return None


def rename_new(src, dst, wait_seconds=None, sleep=time.sleep):
    """rename(), but never over a file already at dst: FileExistsError
    instead - two clips finishing at once can't take each other's name."""
    return _when_free(_rename_new, src, dst, wait_seconds, sleep)
