# prfix-1201 notes
- #1478: merged. NOT fixed (needs logic): cdn.chain fallback mode puts USGS ahead of bngs2, and imagery.py quick renders fetch only the final source on a cache miss, so cold USGS tiles skip (Codex finding). Also `names[i]` raises IndexError when usgs is the last chain entry (e.g. --imagery usgs) with BNGE_S2_CDN=fallback. Opt-in env only; default unchanged. Hold before pushing.
