"""A stand-in native module for the tests of .agents/skills/port-module/SKILL.md, step 4: nothing that can wait (a
download, a process, a lock, a long Python callback) runs under a native call."""
import numpy as np

PLAIN = (type(None), bool, int, float, str, bytes, np.ndarray, np.generic)


def refuse_callbacks(value):
    """Plain values and containers of them only: no function, iterator or object that native code could call back."""
    if isinstance(value, dict):
        value = [*value, *value.values()]
    if isinstance(value, (list, tuple, set, frozenset)):
        for v in value:
            refuse_callbacks(v)
    elif not isinstance(value, PLAIN):
        raise AssertionError(f"a native call got a {type(value).__name__}")


class PlainKernel:
    """Exactly the functions `calls` (name=function). log: the names called, in order; idle(name) adds a Python step to
    it and fails under a native call."""

    def __init__(self, **calls):
        self.calls, self.log, self.inside = calls, [], None

    def __getattr__(self, name):
        if name.startswith("__") or name not in self.calls:
            raise AttributeError(f"no native call {name}")

        def call(*args):
            refuse_callbacks(args)
            self.log.append(name)
            self.inside = name
            try:
                return self.calls[name](*args)
            finally:
                self.inside = None
        return call

    def idle(self, name):
        if self.inside is not None:
            raise AssertionError(f"{name} ran under {self.inside}")
        self.log.append(name)
