# SPDX-License-Identifier: AGPL-3.0-or-later
"""What comes piece by piece as a file to read: an answer of a server, a CSV or a zip as it is made."""
from __future__ import annotations

from collections.abc import Iterator


class Pieces:
    def __init__(self, pieces: Iterator[bytes]) -> None:
        self.pieces, self.left = pieces, bytearray()

    def read(self, size: int = -1) -> bytes:
        while size < 0 or len(self.left) < size:
            piece = next(self.pieces, None)
            if piece is None:
                break
            self.left += piece
        size = len(self.left) if size < 0 else size
        taken = bytes(self.left[:size])
        del self.left[:size]
        return taken
