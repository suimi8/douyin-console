# Third-Party Open-Source Notices (Douyin Console)

This document discloses notable third-party open-source components referenced,
bundled, or invoked by Douyin Console and its container images.

## 1. FFmpeg (`GPL-3.0-or-later` / `LGPL-2.1-or-later`)

- **Component**: FFmpeg (`ffmpeg` / `ffprobe`, e.g. Debian package or host `9.0.2` recorded in `dist/sbom-0.2.0.json`)
- **License**: GNU General Public License v3.0 or later (`GPL-3.0-or-later`) for builds compiled with `--enable-gpl` / `--enable-version3`
- **Integration Boundary**:
  - Douyin Console does **not** statically or dynamically link `libav*` C libraries into its Python/TypeScript source code.
  - All media transcoding, thumbnail extraction, recording remux, and auto-edit rendering invoke `ffmpeg` / `ffprobe` strictly as **external OS subprocesses** (`subprocess` / `asyncio.create_subprocess_exec`).
- **Distribution Compliance**:
  - For internal or SaaS server deployments, invoking `ffmpeg` as a separate binary does not impose GPL obligations on Douyin Console source code.
  - If you redistribute a container image or appliance bundle that includes the `ffmpeg` binary (such as images built from `Dockerfile`), you **must retain this notice**, preserve the Debian/FFmpeg copyright files under `/usr/share/doc/ffmpeg/copyright`, and provide corresponding FFmpeg source availability per GPL-3.0:
    - Upstream FFmpeg Source: <https://ffmpeg.org/download.html>
    - Debian Source Packages: <https://packages.debian.org/source/stable/ffmpeg>

## 2. Other Runtime Components in Container Images

- **Python 3.13** (`python:3.13-slim`): PSF License 2.0 (<https://docs.python.org/3/license.html>)
- **Node.js 22**: MIT License (<https://github.com/nodejs/node/blob/main/LICENSE>)
- **Playwright & Chromium** (optional, installed only when `--build-arg INSTALL_CHROMIUM=1`): Apache-2.0 / BSD-3-Clause
- **Python & npm Dependencies**: Full CycloneDX 1.5 component inventory is archived in `dist/sbom-0.2.0.json` (210 components).
