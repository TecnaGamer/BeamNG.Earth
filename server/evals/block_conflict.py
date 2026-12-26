#!/usr/bin/env python3
"""What contradicts in a 3D block with no answer: the test and eval side's search (grade3d.region.conflict, #210).

The server's NotSolved names only where the block is, "block (bx, by) of region (rx, ry) at lat, lon": the search for an
irreducible set of its laws and clearances solves the block again and again, minutes on a city's block, and no player
waits for it. This tool poses that block as the server does, from Earth's map and elevation cache, and names each law
and clearance of the contradiction by its place and its paths:

    python server/evals/block_conflict.py "<the NotSolved's text, or any text naming the block as it does>" [--cache DIR]
    python server/evals/block_conflict.py --log <a server log or an eval side's view.log> [--out FILE]

Every block the text names is searched, each once. earth_eval runs it on an after side that stopped at a block with no
answer (its conflict.log, which the eval's page shows under the error). Online, as earth_view builds: what the cache
lacks is fetched."""
import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER = os.path.dirname(HERE)


def search(text, cache, out):
    """Write each block text names and what contradicts in it to out; the number of blocks named."""
    # (its own plans and blocks, as earth_eval's builds: nothing read from or written to a run's shared caches)
    os.environ.update(BNGE_PLANCACHE="off", BNGE_BLOCKCACHE="off")
    sys.path.insert(0, SERVER)
    import blockworker
    from grade3d import region
    blocks = region.where_of(text)
    if not blocks:
        return 0
    if getattr(blockworker, "_s", None) is None:
        blockworker._s = blockworker._State(cache, False, True, True, True, False, airports=False)
        blockworker._s.anchor(1, *blocks[0][2])
    for rg, (bx, by), (la, lo) in blocks:
        pl = blockworker._s.plan_store.planner(rg)
        named = region.conflict(pl, bx, by)
        head = region.where(pl, bx, by)
        if named:
            out.write("%s: these cannot hold together with the map's joins:\n  %s\n" % (head, "\n  ".join(named)))
        else:
            out.write("%s: solved here, no contradiction (the map or the elevation read differ from the run's)\n" % head)
        out.flush()
    return len(blocks)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("text", nargs="?", default="", help="text naming the block(s), as a NotSolved does")
    ap.add_argument("--log", help="read the text from this file (a server log, an eval side's view.log)")
    ap.add_argument("--out", help="write here (default: the console)")
    ap.add_argument("--cache", default=os.path.join(os.path.expanduser("~"), ".cache", "beamng-earth"))
    a = ap.parse_args()
    text = a.text
    if a.log:
        with open(a.log, encoding="utf-8", errors="replace") as f:
            text += "\n" + f.read()
    if a.out:
        with open(a.out, "w", encoding="utf-8") as out:
            n = search(text, a.cache, out)
    else:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        n = search(text, a.cache, sys.stdout)
    if not n:
        print("no block named (expected: \"block (bx, by) of region (rx, ry) at lat, lon\")", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
