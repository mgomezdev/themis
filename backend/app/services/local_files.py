"""Deleting the working files a row pointed at. The order matters: commit first, delete after. A file deleted before a commit that
then fails leaves a row naming a file that is gone; a file left behind by a crash after the commit is only wasted space."""
from __future__ import annotations

import asyncio
import contextlib
import os
from typing import Iterable


async def remove_files(paths: Iterable[str | os.PathLike[str]]) -> None:
    """Best-effort unlink, off the event loop. Call it after the transaction that dropped the rows has committed."""
    gone = list(paths)
    if gone:
        await asyncio.to_thread(_remove, gone)


def _remove(paths: list[str | os.PathLike[str]]) -> None:
    for path in paths:
        with contextlib.suppress(OSError):
            os.remove(path)
