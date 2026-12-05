"""Route existing broadleaf groups through the native country index, never a bounding box.

This is asset selection, not new species recognition. Unknown borders and all other groups keep
their original IDs. Coordinates, tree counts, ranks, clumps and thinning remain the caller's.
"""
import numpy as np
import os

COUNTRIES = frozenset(('UA', 'PL', 'CZ', 'SK'))
GROUPS = ('east_deciduous', 'east_oak', 'east_beech', 'east_birch')
SOURCE = ('deciduous', 'oak', 'beech', 'birch')
VERSION = 1
ON = os.environ.get('BNE_EASTERN_TREES', '').lower() in ('1', 'on', 'true', 'yes')


def signature():
    import countrybounds
    return ('eastern-trees', VERSION, ON, countrybounds.signature() if ON else 'off')


def route(groups, lat, lon, names, borders=None):
    """Wire group IDs; only eligible points ask the existing native country lookup."""
    if not ON:
        return groups
    targets = {names.index(src): len(names) + i for i, src in enumerate(SOURCE)}
    eligible = np.flatnonzero(np.isin(groups, list(targets)))
    if not len(eligible):
        return groups
    if borders is None:
        import countrybounds
        borders = countrybounds.bundled()
    codes = borders.codes_at(np.column_stack((np.asarray(lat)[eligible], np.asarray(lon)[eligible])))
    selected = eligible[np.isin(codes, list(COUNTRIES))]
    if not len(selected):
        return groups
    out = groups.copy()
    for src, dst in targets.items():
        k = selected[groups[selected] == src]
        out[k] = dst
    return out
