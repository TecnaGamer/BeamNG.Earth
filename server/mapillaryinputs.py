"""Mapillary observations pinned for one road build, shared by nested content and skin jobs."""
from contextlib import contextmanager
from contextvars import ContextVar


_sources = ContextVar("mapillary_build_sources", default=None)


@contextmanager
def build_inputs():
    if _sources.get() is not None:
        yield
        return
    reset = _sources.set({})
    try:
        yield
    finally:
        _sources.reset(reset)


def state(source, factory):
    """The source's state for this job, or None for a probe outside a build."""
    sources = _sources.get()
    if sources is None:
        return None
    if source not in sources:
        sources[source] = factory()
    return sources[source]
