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

## Evidence from 1.11.6-beta

Both [published products](https://github.com/TecnaGamer/BeamNG.Earth/releases/tag/v1.11.6-beta) match the release asset digests. This is a static check of the files before installation. Both products still contain a Python runtime and the earthfast extension.

| File or region | Bytes | SHA-256 |
| --- | ---: | --- |
| Linux x86-64 AppImage | 267,667,960 | `bd9866114e0345e8f2eda49a1dd4e9d95f0c3a704154208d44d81b5a655313b5` |
| AppImage prefix including package metadata | 944,632 | `19cc3f7fccb60fada4d0c4c284e8a9c5cc40b2dee897bbdf2651bf2e3f8d5aba` |
| Inner Linux launcher | 15,075,840 | `39e2df9e4300f39ef5e6d86438761b20ab767c7e2db98da985613a28d08bdf46` |
| Windows EXE | 253,678,032 | `9e310e71c9fe8ecdc7e819006d244c8e9ae6c36c2ae9bcab78e0124952655f3e` |

The prefix still identifies `fedfad5` and links to the same five library notices. Its digest differs from 1.11.5-beta. Hash the actual prefix for each package, even when the revision string and SquashFS offset match. A prefix digest covers package metadata too. It cannot establish which library versions were compiled in.

The AppImage has the type 2 marker at byte 8 and `hsqs` at byte 944632. In the extracted filesystem, `AppRun` points to `usr/lib/BeamNG.Earth/BeamNG.Earth`. The inner executable is a PyInstaller launcher. Its adjacent `_internal` directory includes libpython3.12 and `earthfast.abi3.so`. The Windows executable contains `python312.dll` and `earthfast.pyd`.

### Check the packaged notice

The Linux `_internal/CREDITS.md` and the Windows `CREDITS.md` in the executable archive agree after converting 487 CRLF pairs to LF in the Windows copy. The LF copy is 113,545 bytes with SHA-256 `88caa18d56aa39d122b146ed74c3d0d0fbafe8a1f8d53fcfdc8d697b36d014cf`. Neither copy includes the complete AppImage runtime notice now in the source [credits](../CREDITS.md).

For this release, read the filesystem with PySquashfsImage 0.9.0 at the verified offset and the EXE with PyInstaller 6.22.3's CArchiveReader. These are inspection tools. Do not launch the downloaded programs to extract the credits. Compare the archived bytes before any line-ending conversion. Check the extracted Linux text against the [runtime licence](https://github.com/AppImage/type2-runtime/blob/fedfad5/LICENSE), including the copyright line, permission and warranty paragraphs, and all five library references. Repeat on the next actual Linux release to verify the corrected source notice reaches users. Use the applicable archive reader if the launcher format changes.

## Remaining release checks

At `a025bbd5`, [the workflow](../.github/workflows/release.yml) downloads a moving appimagetool build. [The builder](../tools/build_app.py) lets that tool choose the runtime. The version string alone cannot verify the runtime build. Before approving a future package, record the tool and runtime inputs by immutable revision and verified digest, reconcile the linked library versions, notices and source or relinking obligations, then verify the actual prefix and extracted files. Test both FUSE startup and extract-and-run, including installation, update, rollback and offline handover.
