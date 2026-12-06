"""`generate`'s side in the core: the GPU it needs, the run in TRELLIS's own Python, and
what that run answered.

The generator is a catalog component (`setup/trellis.py`), installed only on the person's
yes; this module never imports it, so the tool layer stays below `setup/` (CONTRIBUTING.md
section 2). The composition root hands the tool a `Setup` (where the installed files are)
and, in the app, a way to have the Cogito Motoris it started give the card back.

The numbers below are ours, from cogito-lab research/2026-12-01-blender/GENERATOR.md: on an
RTX 5070 (12 GB) a mesh took 11-15 s, plus about 9.4 s to load the models, and the mesh
decoder peaked at 6.3-6.9 GB; an object of 53 thousand voxels did not fit under 8.5 GB.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

#: What the tool asks the catalog for when the generator is missing (setup/trellis.py's
#: `CAPABILITY`; a lab test keeps the two equal).
CAPABILITY = "model3d.generate"
#: The run itself, shipped beside the tool and run by the component's own Python.
RUNNER = Path(__file__).resolve().parent / "ingenerator" / "run.py"
#: Free GPU memory below which nothing is started: the decode's measured peak (6.9 GB)
#: plus the process's own CUDA context.
NEED_MIB = 7_680
#: What the cap leaves free for the rest of the card (the desktop, a game).
HEADROOM_MIB = 512
#: How long a Cogito Motoris is given to finish a running turn before it unloads.
UNLOAD_WAIT = 120.0
#: How long the card is watched for the memory an unload gives back.
FREED_WAIT = 15.0
#: The longest a generation may take by default, and the most the model may ask.
SECONDS = 600.0
#: Images the runner reads (Pillow); more would fail there with less to say.
IMAGES = (".png", ".jpg", ".jpeg", ".webp", ".bmp")


@dataclass(frozen=True, slots=True)
class Setup:
    """Where the installed generator's files are (`setup.trellis.layout`)."""

    python: str
    paths: tuple[str, ...]
    weights: str
    dinov2_repo: str
    dinov2_weights: str
    u2net_home: str

    @classmethod
    def of(cls, layout: dict[str, Any] | None) -> Setup | None:
        if layout is None:
            return None
        return cls(**{**layout, "paths": tuple(layout["paths"])})


@dataclass(frozen=True, slots=True)
class Holder:
    """A process holding GPU memory."""

    pid: int
    name: str
    used_mib: int


@dataclass(frozen=True, slots=True)
class Gpu:
    name: str
    total_mib: int
    free_mib: int
    holders: tuple[Holder, ...] = ()


#: One row of nvidia-smi's process table: GPU, GI, CI, PID, type, name, memory.
_ROW = re.compile(
    r"^\|\s*(?P<gpu>\d+)\s+\S+\s+\S+\s+(?P<pid>\d+)\s+(?P<type>C\+G|C|G)\s+"
    r"(?P<name>.*?)\s+(?P<mib>\d+)MiB\s*\|$"
)


def read_gpu(run: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> Gpu | None:
    """The first NVIDIA GPU as nvidia-smi sees it, or None where there is none (no driver,
    no card, another vendor). The device torch picks is the first one too."""
    try:
        query = run(
            ["nvidia-smi", "--query-gpu=name,memory.total,memory.free",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if query.returncode != 0 or not query.stdout.strip():
        return None
    try:
        name, total, free = (part.strip() for part in query.stdout.splitlines()[0].split(","))
        gpu = Gpu(name, int(float(total)), int(float(free)))
    except ValueError:
        return None
    try:
        table = run(["nvidia-smi"], capture_output=True, text=True, timeout=10,
                    stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return gpu
    holders = []
    for line in (table.stdout or "").splitlines():
        found = _ROW.match(line.strip())
        if found and found["gpu"] == "0":
            holders.append(Holder(int(found["pid"]), found["name"].strip(), int(found["mib"])))
    holders.sort(key=lambda holder: -holder.used_mib)
    return Gpu(gpu.name, gpu.total_mib, gpu.free_mib, tuple(holders))


def holders_line(gpu: Gpu, *, least_mib: int = 50) -> str:
    """Who holds the card, largest first, in a line the model can repeat to the person."""
    shown = [holder for holder in gpu.holders if holder.used_mib >= least_mib][:6]
    if not shown:
        return "nvidia-smi names no process that holds a large part of it."
    return "Holding it: " + ", ".join(
        f"{_short(holder.name)} (pid {holder.pid}, {holder.used_mib / 1024:.1f} GB)"
        for holder in shown
    ) + "."


def _short(name: str) -> str:
    name = name.replace("\\", "/").rstrip("/")
    return name.rsplit("/", 1)[-1] or name


def job(
    folder: Path, setup: Setup, image: Path, *, seed: int, steps: int
) -> tuple[Path, Path, Path]:
    """Write the run's job; returns (job file, the .glb it writes, its result file)."""
    out, result = folder / "mesh.glb", folder / "result.json"
    path = folder / "job.json"
    path.write_text(json.dumps({
        "image": str(image), "out": str(out), "result": str(result),
        "seed": seed, "steps": steps, "weights": setup.weights,
        "dinov2_repo": setup.dinov2_repo, "dinov2_weights": setup.dinov2_weights,
        "u2net_home": setup.u2net_home, "paths": list(setup.paths),
    }), encoding="utf-8")
    return path, out, result


def command(setup: Setup, job_file: Path) -> list[str]:
    """``-I``: nothing from the working folder, the person's site or PYTHON* variables."""
    return [setup.python, "-I", str(RUNNER), str(job_file)]


def environment(free_mib: int, base: dict[str, str] | None = None) -> dict[str, str]:
    """The run's environment, its GPU memory capped below what is free now."""
    cap = max(1.0, (free_mib - HEADROOM_MIB) / 1024)
    env = dict(os.environ if base is None else base)
    env["TRELLIS_GPU_CAP_GB"] = f"{cap:.2f}"
    return env


def answer(result_file: Path) -> dict[str, Any] | None:
    try:
        found = json.loads(result_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return found if isinstance(found, dict) else None


def summary(done: dict[str, Any], image: str, seconds_total: float) -> str:
    """What a run that worked made, in a line."""
    seconds = done.get("seconds") or {}
    return (
        f"Generated from {image} by TRELLIS in {seconds_total:.0f} s "
        f"({float(done.get('generate') or 0):.1f} s generating, "
        f"{float(seconds.get('load') or 0):.1f} s loading; GPU peak "
        f"{float(done.get('peak') or 0):.1f} GB; seed {done.get('seed')}, "
        f"{done.get('steps')} steps): {int(done.get('faces') or 0):,} faces, "
        f"{int(done.get('voxels') or 0):,} voxels."
    )


def failure(done: dict[str, Any], gpu_cap_gb: float, names: Sequence[str] = ()) -> tuple[str, str]:
    """(text, error kind) for a run that answered with a failure."""
    kind = str(done.get("kind") or "failed")
    message = str(done.get("message") or "")
    if kind == "out_of_memory":
        voxels = done.get("voxels")
        size = f" The object came out at {int(voxels):,} voxels." if voxels else ""
        return (
            f"TRELLIS ran out of GPU memory at its {done.get('stage') or 'first'} stage under "
            f"a cap of {gpu_cap_gb:.1f} GB.{size} Nothing was imported. A busy, detailed "
            "image makes a larger object: crop it to the one object, on a plain background, "
            "and call generate again; or ask the person to close what else uses the "
            "graphics card." + (f" {' '.join(names)}" if names else ""),
            "out_of_memory",
        )
    if kind == "bad_image":
        return (
            f"The image could not be used: {message}. Nothing was generated. TRELLIS wants "
            "one object, whole, on a plain or transparent background: ask the person for "
            "such an image, or crop this one.",
            "bad_image",
        )
    if kind == "no_surface":
        return (
            "TRELLIS made no surface from this image. Nothing was imported. Try another "
            "`seed`, or an image where the object is larger and clearer.",
            "no_surface",
        )
    trace = str(done.get("trace") or "").strip()
    return (
        f"TRELLIS failed: {message or 'with no message'}. Nothing was imported."
        + (f"\n{trace[-1200:]}" if trace else ""),
        "generator_failed",
    )
