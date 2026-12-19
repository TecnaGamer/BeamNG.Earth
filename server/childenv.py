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

WIN = os.name == "nt"


_ASCII_UPPER = str.maketrans("abcdefghijklmnopqrstuvwxyz", "ABCDEFGHIJKLMNOPQRSTUVWXYZ")


def put(env, key, value, win=None):
    """env[key] = value as the child will see it: on Windows (win, default this system) every ASCII case variant of key
    is removed first and the key is stored with its ASCII letters upper-case. Returns env."""
    if WIN if win is None else win:
        up = key.translate(_ASCII_UPPER)
        for k in [k for k in env if k.translate(_ASCII_UPPER) == up]:
            del env[k]
        env[up] = value
    else:
        env[key] = value
    return env


def overlay(env, text, win=None):
    """The 'NAME=value NAME2=value2' items of text (BNGE_SERVER_ENV) into env through put(); an item without '=' or
    with an empty name is skipped. Returns env."""
    for kv in (text or "").split():
        k, sep, v = kv.partition("=")
        if sep and k:
            put(env, k, v, win)
    return env


def canonical(mapping, win=None):
    """A new dict of mapping's items through put(), in order: on Windows one key per case-folded name, the
    last-inserted value of several (what Windows would hand the child anyway), so the env is canonical from its first
    lookup; elsewhere a plain copy. Every spawn env starts from canonical() (the launcher, start.py, the add-on
    runner) and is canonical() again at its spawn boundary."""
    out = {}
    for k, v in mapping.items():
        put(out, k, v, win)
    return out


# Variables for this start's own worker processes only (spawned from os.environ, which keeps them): a child that is
# no worker (a third-party companion add-on, the browser, the radio synth) never gets them. BNGE_DEM_LEDGER_KEY:
# demledger.ENV, the session answer ledger's port and HMAC secret (tq334, Codex r1 P2-3).
WORKER_ONLY = ("BNGE_DEM_LEDGER_KEY",)


def drop_worker_only(env):
    """env without WORKER_ONLY's names, in every ASCII case variant (on any system: an alias is never meant). Returns
    env."""
    names = {n.translate(_ASCII_UPPER) for n in WORKER_ONLY}
    for k in [k for k in env if k.translate(_ASCII_UPPER) in names]:
        del env[k]
    return env
