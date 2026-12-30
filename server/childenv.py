"""One way to write a child process's environment (tq259 round 7, Codex r259f-ecore #1).

Windows environment names are case-insensitive: CPython hands a child one entry per case-folded name and keeps the
LAST-INSERTED of several (Modules/_winapi.c), so a dict holding "BNGEARTH_PARENT" and a later "bngearth_parent" (a
dev's BNGE_SERVER_ENV item, an add-on's extra variable) gives the child the alias. put() therefore removes every case
variant of a name before setting it, upper-cased as Windows' own os.environ keys are; the env stays one key per
case-folded name, and every later read (the cliff preparation's BNE_CLIFFS, the launcher's own writes) sees the value
the child will. On other systems names are case-sensitive and put() is a plain assignment.

The contract (tq259 round 7, design review r259g): a spawn env is canonical() at entry (the launcher, start.py and
the add-on runner copy their base through it), every write of a name that is not a fixed upper-case constant
(overlays, add-on variables, the launcher's own names) goes through put()/overlay(), and the env is canonical() again
at the spawn boundary; a fixed upper-case constant written plainly into a canonical env (the srvrestart, experimental
and cliffsettings helpers) is the same write as put(). Only ASCII letters are folded (a-z to A-Z, every other character
kept as it is): str.upper() mapped non-ASCII names onto owned ones ("BNE_CLI\ufb00S", with the ff ligature, became
BNE_CLIFFS; tq259 round 8, Codex r259j #7). Windows' own folding of non-ASCII letters is not modelled: such a name is
kept apart here, and no launcher-owned name has one."""

import os

import fast

fast.require(726, "child environment")
if getattr(fast._ef, "CHILD_ENV_ABI", None) != 1:
    raise fast.NativeMissing(f"child environment needs CHILD_ENV_ABI 1: {fast.REBUILD}")

WIN = os.name == "nt"
WORKER_ONLY = fast._ef.CHILD_WORKER_ONLY
drop_worker_only = fast._ef.child_drop_worker_only


def put(env, key, value, win=None):
    return fast._ef.child_put(env, key, value, WIN if win is None else win)


def overlay(env, text, win=None):
    return fast._ef.child_overlay(env, text, WIN if win is None else win)


def canonical(mapping, win=None):
    return fast._ef.child_canonical(mapping, WIN if win is None else win)


def external(env, program, frozen=False):
    """A fresh environment for an external program, never a worker."""
    fast.require(734, "external environment")
    if getattr(fast._ef, "EXTERNAL_ENV_ABI", None) != 1:
        raise fast.NativeMissing(f"external environment needs EXTERNAL_ENV_ABI 1: {fast.REBUILD}")
    return fast._ef.child_external(env, program, bool(frozen), os.name == "nt")
