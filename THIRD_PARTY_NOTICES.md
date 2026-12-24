# Third-Party Notices — Chaser Agent

Chaser Agent (MIT, © 2026 ChaseOS Ltd.) uses third-party components, each under its
own licence. The upstream MIT licence of a runtime does not automatically cover
every bundled model, skill, asset, or dependency — these are attributed separately.

## Independent upstream runtimes (out-of-process, not vendored)

| Component | Relationship | Licence |
|---|---|---|
| Hermes Agent | governed adapter / out-of-process runtime | third-party MIT (upstream) |
| OpenClaw | governed adapter / out-of-process runtime | third-party MIT (upstream) |

These are independent upstream projects. Chaser Agent integrates with them via
governed adapter glue (original ChaseOS code); it does not vendor their source.
Confirm the exact upstream repository, version, and SPDX identifier before
redistributing or offering managed hosting of either runtime.

## Python dependencies

Runtime and development dependencies are declared in `pyproject.toml`. Each retains
its own licence. Generate a full SBOM (e.g. `SBOM.spdx.json`) before any public
release; this file is a human-readable summary, not a substitute for the SBOM.

The optional local voice-input extra uses `faster-whisper==1.2.1` and
`sounddevice==0.5.6` in a separate runtime environment. Their transitive
packages are not bundled in the core repository. Check their installed
licences and produce the SBOM before packaging a binary distribution.

## The desktop overlay

This repository holds no third-party program files. When the overlay is built, three
of Microsoft's WebView2 libraries are copied beside it from the computer that builds
it, with Microsoft's licence (`src/chaser_agent/overlay/native/WEBVIEW2-LICENSE.txt`).
A private copy (`chaser overlay package`) also includes the Python it was made with,
under the PSF licence in its `python\LICENSE.txt`, which also covers the libraries
that Python includes. Neither includes the WebView2 Runtime, which is part of Windows.

The Windows download (`chaser overlay release`) is a private copy with an installer.
Its Python is the Python Software Foundation's own signed build. What's inside, with
versions, is listed in its `SBOM.spdx.json`: Python and its OpenSSL, SQLite, zlib and
Expat, Microsoft's WebView2 libraries, and the typefaces below. It has no Python
packages from anyone else.

## Bundled assets

- Typefaces: Geist and Geist Mono (`src/chaser_agent/console/fonts/`), © The Geist Project
  Authors, under the SIL Open Font License 1.1, included beside them as `OFL.txt`. Mona Sans, © GitHub, under the
  same licence, included as `MONA-SANS-OFL.txt`. All three are shipped unmodified.
- Models: see `MODEL_LICENSES.md`.
- Skills: see `SKILL_LICENSES.md`.
