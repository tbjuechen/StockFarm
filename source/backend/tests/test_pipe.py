import io

import pytest

from stockfarm.workers.pipe import write_all


def test_write_all_retries_short_writes():
    class ShortPipe(io.BytesIO):
        def write(self, data):
            return super().write(data[:3])

    stream = ShortPipe()
    write_all(stream, b"complete binary frame")
    assert stream.getvalue() == b"complete binary frame"


def test_write_all_rejects_closed_pipe():
    class ClosedPipe:
        def write(self, data):
            return 0

    with pytest.raises(BrokenPipeError):
        write_all(ClosedPipe(), b"frame")
