"""Complete binary writes even when a raw pipe accepts only part of a frame."""


def write_all(stream, data):
    remaining = memoryview(data)
    while remaining:
        written = stream.write(remaining)
        if written is None or written <= 0:
            raise BrokenPipeError("批次管道未接受数据")
        remaining = remaining[written:]
    stream.flush()
