"""TRELLIS, the local generator behind `blender`'s `generate`: one image in, one mesh out.

TRELLIS (Microsoft, MIT; arXiv 2412.01506) with its `TRELLIS-image-large` weights, run on
the person's NVIDIA GPU. Only the mesh path is installed: the shipped mesh decoder predicts a
colour per vertex, so neither nvdiffrast nor the Gaussian rasterizer (both research-only
licences) is needed. What the run itself does is `tools/blender/ingenerator/run.py`.

Everything is pinned by SHA-256 and nothing is fetched at run time:

- the component's download is TRELLIS's source at its commit (GitHub's archive); the
  ``finish`` step adds FlexiCubes (Apache-2.0, TRELLIS's submodule) inside it, DINOv2's
  code (Apache-2.0) and utils3d (MIT) at their commits, the four checkpoints a mesh needs
  and their configs from the Hugging Face revision, DINOv2 ViT-L/14 with registers,
  rembg's u2net, and a Python 3.11 from python-build-standalone;
- then a venv from that Python and the hashed lock (`trellis_lock.py`): with uv when the
  machine has it (its default cache hard-links what it already holds), else with pip.

Linux x64 only, and only for an NVIDIA GPU: spconv's and xformers' wheels are CUDA builds,
and the tool checks the card before it offers the install. Python 3.11 because spconv-cu120
2.3.6 needs cumm-cu120 0.4.11, which has no wheel past cp311.

Measured on 2026-12-05 (ours): the downloads are 8.93 GB (4.80 GB of wheels, 2.66 GB of
checkpoints, 1.22 GB of DINOv2, 0.18 GB of u2net, the sources and Python); installed it
takes about 13.2 GB by size, of which the venv is 9.0 GB. A real install took 95 s with
every wheel already in uv's cache: on btrfs uv's copies are reflinks, so the venv took
almost no data but much file-system metadata. A failed step leaves nothing installed:
the service removes the component's folder, and so does this module when called alone.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tarfile
import urllib.request
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from cogito.config import paths
from cogito.setup.components import Artifact
from cogito.setup.install import InstallFailed, fetch
from cogito.setup.trellis_lock import LOCK

COMPONENT_ID = "trellis"
#: What the app asks the catalog for (`ToolContext.capabilities.need`).
CAPABILITY = "model3d.generate"

#: TRELLIS's commit; the version of the component. A new lock or new weights change it too,
#: so the marker named by it makes an older install read as not installed.
COMMIT = "193e0502b5cb3eb5997ec457d5340e95d09b158e"
VERSION = COMMIT[:7]
SOURCE_ROOT = f"TRELLIS-{COMMIT}"
SOURCE_URL = f"https://github.com/microsoft/TRELLIS/archive/{COMMIT}.tar.gz"
SOURCE_SHA256 = "d1b2883287085757c1d40fc886e7c10d4c3b4218b851aafd277dd48bf079f52e"
SOURCE_BYTES = 36_266_611
#: Unpacked by the installer; made executable there, which a Python file does not mind.
SOURCE_ENTRY = f"{SOURCE_ROOT}/trellis/__init__.py"

#: The Hugging Face revision of microsoft/TRELLIS-image-large the lab measured.
WEIGHTS_REVISION = "25e0d31ffbebe4b5a97464dd851910efc3002d96"
_HF = f"https://huggingface.co/microsoft/TRELLIS-image-large/resolve/{WEIGHTS_REVISION}/"
#: The four models a mesh needs; the pipeline.json may name more, which are never loaded.
CHECKPOINTS = (
    "ss_flow_img_dit_L_16l8_fp16",
    "ss_dec_conv3d_16l8_fp16",
    "slat_flow_img_dit_L_64l8p2_fp16",
    "slat_dec_mesh_swin8_B_64l8m256c_fp16",
)


@dataclass(frozen=True, slots=True)
class Pinned:
    """One more file the ``finish`` step downloads and checks."""

    url: str
    sha256: str
    size_bytes: int
    #: Where it goes, relative to the version's folder.
    target: str
    #: ``file`` is kept as downloaded; ``tgz`` is unpacked into ``target`` without its top
    #: folder.
    kind: str = "file"

    def artifact(self) -> Artifact:
        return Artifact(url=self.url, size_bytes=self.size_bytes, sha256=self.sha256,
                        entry=self.target, archive=self.kind)


_FLEXICUBES = "815e075a2a400d06c48d94c347674344ed6ae5c5"
_DINOV2 = "7764ea0f912e53c92e82eb78a2a1631e92725fc8"
_UTILS3D = "9a4eb15e4021b67b12c460c7057d642626897ec8"
_PYTHON = (
    "https://github.com/astral-sh/python-build-standalone/releases/download/20261009/"
    "cpython-3.11.17%2B20261009-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz"
)

#: Digests: GitHub's archives and the Hugging Face files downloaded and hashed on
#: 2026-12-05; each Hugging Face checkpoint's equals the LFS sha256 the hub lists for that
#: revision, and the release asset's equals GitHub's own digest.
FILES: tuple[Pinned, ...] = (
    Pinned(f"https://github.com/MaxtirError/FlexiCubes/archive/{_FLEXICUBES}.tar.gz",
           "a42d0f391e5df12062686b8807b3f315d39ee6c087f90f382236657a664e1dbd", 5_194_962,
           f"{SOURCE_ROOT}/trellis/representations/mesh/flexicubes", "tgz"),
    Pinned(f"https://github.com/facebookresearch/dinov2/archive/{_DINOV2}.tar.gz",
           "c27dcdaf50e9fb5bbdf2bb529da357716372e19c6afab17d5350f3f0094aed4b", 2_869_642,
           "dinov2", "tgz"),
    Pinned(f"https://github.com/EasternJournalist/utils3d/archive/{_UTILS3D}.tar.gz",
           "15a6f943e5b8b5e29988f91db028f3ee0dc7f0b3ae7817f9ce39f73cd7149cc7", 93_151,
           "utils3d", "tgz"),
    Pinned(_PYTHON, "89db7607ebadb77a64709d159b86555d995368ec385a2ab33b00477790c543b0",
           30_808_475, "python", "tgz"),
    Pinned(_HF + "pipeline.json",
           "2686b6c9b3b0a100b544d5f9dc7b3ecb15c9d98be9852d68e8731bd8dbe52a42", 1_987,
           "weights/pipeline.json"),
    Pinned(_HF + "ckpts/ss_flow_img_dit_L_16l8_fp16.json",
           "bf69161da7ece9a87394dd4441f0cfa6d4261696a214a8f68388c81fa9a6b5b7", 385,
           "weights/ckpts/ss_flow_img_dit_L_16l8_fp16.json"),
    Pinned(_HF + "ckpts/ss_flow_img_dit_L_16l8_fp16.safetensors",
           "96dc6bfd4136fd950af564dd16b4ae533c9ba6af8f26c670646b2a9f2789b1db", 1_130_770_840,
           "weights/ckpts/ss_flow_img_dit_L_16l8_fp16.safetensors"),
    Pinned(_HF + "ckpts/ss_dec_conv3d_16l8_fp16.json",
           "646781293f1cda74720de85d1cef50a957fb4aebd9a4bd014e454e32f2330ac5", 245,
           "weights/ckpts/ss_dec_conv3d_16l8_fp16.json"),
    Pinned(_HF + "ckpts/ss_dec_conv3d_16l8_fp16.safetensors",
           "1c76d4a40519aa2d711cc263a8404105231ac26db31d946bed48b84fee79009a", 147_591_972,
           "weights/ckpts/ss_dec_conv3d_16l8_fp16.safetensors"),
    Pinned(_HF + "ckpts/slat_flow_img_dit_L_64l8p2_fp16.json",
           "c0a9bd57227f55cf75ff02562c27bb05c50174f06955f56a79dea2982fd7a8f9", 442,
           "weights/ckpts/slat_flow_img_dit_L_64l8p2_fp16.json"),
    Pinned(_HF + "ckpts/slat_flow_img_dit_L_64l8p2_fp16.safetensors",
           "693fb2a58ad497bd222007301eeec49d14d60f8c12d2f2f00c221fa747b4c66c", 1_203_755_136,
           "weights/ckpts/slat_flow_img_dit_L_64l8p2_fp16.safetensors"),
    Pinned(_HF + "ckpts/slat_dec_mesh_swin8_B_64l8m256c_fp16.json",
           "293900795cb69cc972d1a20a4940ee12f7e007952c2ae92d128dda91b96ac317", 372,
           "weights/ckpts/slat_dec_mesh_swin8_B_64l8m256c_fp16.json"),
    Pinned(_HF + "ckpts/slat_dec_mesh_swin8_B_64l8m256c_fp16.safetensors",
           "3e87aba94b5786407eb06d0502c1ed0885a0027a3f2b8537bfe15b0a92c01859", 181_903_412,
           "weights/ckpts/slat_dec_mesh_swin8_B_64l8m256c_fp16.safetensors"),
    # DINOv2's own URL for these weights (its hubconf, `_DINOV2_BASE_URL`).
    Pinned("https://dl.fbaipublicfiles.com/dinov2/dinov2_vitl14/dinov2_vitl14_reg4_pretrain.pth",
           "36e4deffbaef061a2576705b0c36f93621e2ae20bf6274694821b0b492551b51", 1_217_607_321,
           "weights/dinov2_vitl14_reg4_pretrain.pth"),
    # rembg 2.0.67's own URL for it; its md5 there is 60024c5c889badc19c04ad937298a77b,
    # which rembg checks again and then does not download.
    Pinned("https://github.com/danielgatis/rembg/releases/download/v0.0.0/u2net.onnx",
           "8d10d2f3bb75ae3b6d527c77944fc5e7dcd94b29809d47a739a7a728a912b491", 175_997_641,
           "u2net/u2net.onnx"),
)

#: The wheels the lock installs for cp311 on manylinux x86_64, summed from PyPI's sizes
#: (2026-12-05): torch 916 MB, the NVIDIA libraries 2.9 GB, the rest 1.0 GB.
WHEELS_BYTES = 4_800_122_573
#: What the ``finish`` step downloads on top of the source.
EXTRA_BYTES = sum(item.size_bytes for item in FILES) + WHEELS_BYTES
#: Where the wheels come from; the lock is checked against it.
INDEX = "https://pypi.org/simple"
#: The imports that tell the venv works, without touching the GPU.
_CHECK = "import torch, torchvision, xformers, spconv.pytorch, trimesh, rembg, safetensors"


def home(components_dir: Path | None = None) -> Path:
    return (components_dir or paths.components_dir()) / COMPONENT_ID


def version_dir(components_dir: Path | None = None) -> Path:
    return home(components_dir) / VERSION


def venv_dir(components_dir: Path | None = None) -> Path:
    return home(components_dir) / "venv"


def ready_marker(components_dir: Path | None = None) -> Path:
    """Named by version, so an install of another version is not ready."""
    return home(components_dir) / f"ready-{VERSION}.json"


def layout(components_dir: Path | None = None) -> dict[str, Any] | None:
    """Where everything a run needs is, or None when the component is not installed."""
    if not ready_marker(components_dir).is_file():
        return None
    base = version_dir(components_dir)
    python = venv_dir(components_dir) / "bin" / "python"
    if not python.is_file():
        return None
    return {
        "python": str(python),
        "paths": [str(base / SOURCE_ROOT), str(base / "utils3d")],
        "weights": str(base / "weights"),
        "dinov2_repo": str(base / "dinov2"),
        "dinov2_weights": str(base / "weights" / "dinov2_vitl14_reg4_pretrain.pth"),
        "u2net_home": str(base / "u2net"),
    }


def finish_install(
    components_dir: Path | None = None,
    *,
    opener: Callable[..., Any] = urllib.request.urlopen,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    which: Callable[[str], str | None] = shutil.which,
    today: Callable[[], date] = date.today,
    on_progress: Callable[[int, int], None] | None = None,
    timeout: float = 3600.0,
) -> None:
    """After the source is unpacked: the other files, then the venv. Raises
    `InstallFailed`, and then nothing of the component is left."""
    try:
        _finish(components_dir, opener=opener, run=run, which=which, today=today,
                on_progress=on_progress, timeout=timeout)
    except BaseException:
        shutil.rmtree(home(components_dir), ignore_errors=True)
        raise


def _finish(components_dir, *, opener, run, which, today, on_progress, timeout) -> None:
    base = version_dir(components_dir)
    if not (base / SOURCE_ENTRY).is_file():
        raise InstallFailed("other", "TRELLIS's source is not unpacked")
    ready_marker(components_dir).unlink(missing_ok=True)
    # The bar counts the packages too, as the card does; the service fills it once they are in.
    total = SOURCE_BYTES + EXTRA_BYTES
    done = SOURCE_BYTES
    staging = home(components_dir) / f".download-{uuid.uuid4().hex}"
    staging.mkdir(parents=True)
    try:
        for item in FILES:
            downloaded = staging / "download"

            def progress(got: int, _size: int, before: int = done) -> None:
                if on_progress is not None:
                    on_progress(before + got, total)

            fetch(item.artifact(), downloaded, opener=opener, on_progress=progress)
            target = base / item.target
            if item.kind == "tgz":
                _unpack(downloaded, target, staging)
                downloaded.unlink()
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(downloaded, target)
                target.chmod(0o644)
            done += item.size_bytes
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    _venv(components_dir, run=run, which=which, timeout=timeout)
    ready_marker(components_dir).write_text(
        json.dumps({"version": VERSION, "commit": COMMIT, "weights": WEIGHTS_REVISION,
                    "installed_at": today().isoformat()}),
        encoding="utf-8",
    )


def _unpack(archive: Path, target: Path, staging: Path) -> None:
    """A gzipped tarball's one top folder becomes ``target``. Members are files, folders
    and links that stay inside (tarfile's ``data`` filter refuses the rest)."""
    scratch = staging / "tree"
    shutil.rmtree(scratch, ignore_errors=True)
    scratch.mkdir()
    try:
        with tarfile.open(archive, mode="r:gz") as tar:
            tar.extractall(scratch, filter="data")
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise InstallFailed("other", f"{archive.name} cannot be unpacked: {exc}") from exc
    tops = list(scratch.iterdir())
    if len(tops) != 1 or not tops[0].is_dir():
        raise InstallFailed("other", f"the archive for {target.name} is not one folder")
    if target.is_dir() and not any(target.iterdir()):
        # TRELLIS's archive holds its submodule's folder, empty.
        target.rmdir()
    if target.exists():
        raise InstallFailed("other", f"{target} is already there")
    target.parent.mkdir(parents=True, exist_ok=True)
    os.replace(tops[0], target)
    shutil.rmtree(scratch, ignore_errors=True)


def _venv(components_dir, *, run, which, timeout) -> None:
    python = version_dir(components_dir) / "python" / "bin" / "python3.11"
    venv = venv_dir(components_dir)
    shutil.rmtree(venv, ignore_errors=True)
    lock = home(components_dir) / "requirements.lock"
    lock.write_text(LOCK, encoding="utf-8")
    py = venv / "bin" / "python"
    uv = which("uv")
    if uv:
        # uv's own cache, so wheels the machine already holds are not stored twice. Hard
        # links, not uv's default reflinks: on btrfs a reflinked 9 GB environment took about
        # 0.5 GB of metadata, which filled the person's disk on 2026-12-05.
        steps = [
            ("creating the virtual environment",
             [uv, "venv", "--no-config", "--python", str(python), str(venv)]),
            ("installing TRELLIS's packages",
             [uv, "pip", "install", "--no-config", "--python", str(py), "--require-hashes",
              "--no-deps", "--only-binary", ":all:", "--link-mode", "hardlink",
              "--index-url", INDEX, "-r", str(lock)]),
        ]
    else:
        steps = [
            ("creating the virtual environment", [str(python), "-m", "venv", str(venv)]),
            ("installing TRELLIS's packages",
             [str(py), "-m", "pip", "install", "--disable-pip-version-check", "--no-input",
              "--only-binary=:all:", "--require-hashes", "--no-deps", "--index-url", INDEX,
              "-r", str(lock)]),
        ]
    steps.append(("checking TRELLIS's packages import", [str(py), "-I", "-c", _CHECK]))
    environment = {key: value for key, value in os.environ.items()
                   if not key.startswith(("PYTHON", "VIRTUAL_ENV", "UV_PYTHON", "PIP_"))}
    for name, argv in steps:
        try:
            result = run(argv, capture_output=True, text=True, timeout=timeout,
                         stdin=subprocess.DEVNULL, env={**environment, "PIP_NO_INPUT": "1"})
        except subprocess.TimeoutExpired as exc:
            raise InstallFailed("offline", f"{name} timed out after {int(timeout)} s") from exc
        except OSError as exc:
            raise InstallFailed("other", f"{name} could not run: {exc}") from exc
        if result.returncode != 0:
            text = (result.stderr or result.stdout or "").strip()[-1500:]
            kind = "disk" if "No space left" in text else "other"
            raise InstallFailed(kind, f"{name} failed: {text}")
