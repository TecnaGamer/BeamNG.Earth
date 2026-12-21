# Linux package runtime review

The AppImage contains two separate startup stages. The outer runtime mounts or extracts the SquashFS filesystem and starts `AppRun`. That path is a symlink to `usr/lib/BeamNG.Earth/BeamNG.Earth`, currently a PyInstaller application. When the launcher moves to Rust, keep the symlink contract for handover from older installations. Remove the inner PyInstaller application and its runtime dependencies. Recheck the outer runtime separately.

## Evidence from 1.11.5-beta

The following observations apply to the [published x86-64 AppImage](https://github.com/TecnaGamer/BeamNG.Earth/releases/tag/1.11.5-beta). Inspect it as data. The filesystem offset and digests are specific to this release.

| Item | Observed value |
| --- | --- |
| SHA-256 of complete AppImage | `f6b56792b3fc174d1983b38c7abb82203bfc35b6175225127d0ff5a03fb2d96a` |
| First SquashFS byte, zero-based | 944632 |
| SHA-256 of bytes before SquashFS, including package metadata | `d729ddbb964ddab50a78ac58b7fd99d85cd92229f9fd45457f57c6cb722361ee` |
| Runtime's embedded revision link | [AppImage/type2-runtime at fedfad5](https://github.com/AppImage/type2-runtime/commit/fedfad5) |
| Git blob ID of [the upstream MIT notice](https://github.com/AppImage/type2-runtime/blob/fedfad5/LICENSE) | `a9fd00b042f392357a84fd81b7789976a53f5b4e` |

The runtime's embedded licence links agree with the upstream list of statically linked libraries (musl libc, libfuse, squashfuse, libzstd and zlib). The upstream text is reproduced in [CREDITS.md](../CREDITS.md). The libzstd inside the AppImage runtime needs its own provenance check independent of the world server's Cargo dependencies.

To reproduce this check, verify the release digest, hash the first 944632 bytes, confirm the next four bytes are `hsqs`, and inspect the revision and licence strings in the prefix. Read the symlink from the SquashFS directory and follow it within the image. Check the inner application archive and the copy of CREDITS.md in its `_internal` directory.

## Remaining release checks

At `a025bbd5`, [the workflow](../.github/workflows/release.yml) downloads a moving appimagetool build. [The builder](../tools/build_app.py) lets that tool choose the runtime. The version string alone cannot verify the runtime build. Before approving a future package, record the tool and runtime inputs by immutable revision and verified digest, reconcile the linked library versions, notices and source or relinking obligations, then verify the actual prefix and extracted files. Test both FUSE startup and extract-and-run, including installation, update, rollback and offline handover.
