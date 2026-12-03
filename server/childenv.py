"""One way to write a child process's environment (tq259 round 7, Codex r259f-ecore #1).

Windows environment names are case-insensitive: CPython hands a child one entry per case-folded name and keeps the
LAST-INSERTED of several (Modules/_winapi.c), so a dict holding "BNGEARTH_PARENT" and a later "bngearth_parent" (a
dev's BNGE_SERVER_ENV item, an add-on's extra variable) gives the child the alias. put() therefore removes every case
variant of a name before setting it, upper-cased as Windows' own os.environ keys are; the env stays one key per
case-folded name, and every later read (the cliff preparation's BNE_CLIFFS, the launcher's own writes) sees the value
the child will. On other systems names are case-sensitive and put() is a plain assignment.

Every write the launcher, start.py and the add-on runner make into a spawn environment goes through put() (overlays
through overlay()); the srvrestart/cliffsettings helpers write their upper-case names into an env that is already
canonical, which is the same thing."""

import os

WIN = os.name == "nt"


def put(env, key, value, win=None):
    """env[key] = value as the child will see it: on Windows (win, default this system) every case variant of key is
    removed first and the key is stored upper-case. Returns env."""
    if WIN if win is None else win:
        up = key.upper()
        for k in [k for k in env if k.upper() == up]:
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
