"""One image to one vertex-coloured GLB with TRELLIS. Run by `blender`'s `generate`:

    VENV/bin/python -I run.py JOB.json

JOB.json says everything: ``image``, ``out`` (the .glb), ``result`` (where this writes its
one JSON answer), ``seed``, ``steps``, ``weights`` (TRELLIS-image-large's pipeline.json and
checkpoints), ``dinov2_repo`` and ``dinov2_weights`` (DINOv2's code and weights, both local),
``u2net_home`` (rembg's model) and ``paths`` (TRELLIS's source and utils3d, put on
``sys.path``). Nothing is downloaded: DINOv2 is built from its own code with
``pretrained=False`` and given its weights from the file, and rembg finds its model where
``U2NET_HOME`` says and checks it instead of fetching it.

Only the mesh path runs. The shipped mesh decoder predicts a colour per vertex
(``representation_config.use_color``), so no Gaussian is decoded and neither nvdiffrast nor
the Gaussian rasterizer (research-only licences) is imported. Each model is on the GPU only
while its stage runs, gradients are off (the stages called one by one would otherwise keep
them, which ran out of memory at decode), and ``TRELLIS_GPU_CAP_GB`` caps this process, so
running out stops this process and never what else holds the card.

The answer is ``{"ok": true, ...}`` with the seconds and peak memory of each stage, or
``{"ok": false, "kind": ..., "message": ...}`` with ``kind`` one of ``bad_image`` (it cannot
be read, or nothing stands out from its background), ``out_of_memory`` (with ``stage`` and
``voxels``), ``no_surface`` and ``failed``. Measured in cogito-lab
research/2026-12-01-blender/GENERATOR.md, where this file's first form was written.
"""

from __future__ import annotations

import json
import os
import sys
import time
import traceback

os.environ.setdefault("ATTN_BACKEND", "xformers")
os.environ.setdefault("SPARSE_ATTN_BACKEND", "xformers")
os.environ.setdefault("SPARSE_BACKEND", "spconv")
os.environ.setdefault("SPCONV_ALGO", "native")
# DINOv2's code attends through xformers when it can import it, in float32. On an RTX 50
# (compute capability 12.0) xformers 0.0.34 has no float32 kernel (its own refusal,
# 2026-12-03). This is DINOv2's switch for its plain attention; TRELLIS's own fp16 attention
# keeps xformers.
os.environ.setdefault("XFORMERS_DISABLED", "1")
os.environ.setdefault("HF_HUB_OFFLINE", "1")

MODELS = ("sparse_structure_flow_model", "sparse_structure_decoder", "slat_flow_model",
          "slat_decoder_mesh")


class Refused(Exception):
    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind
        self.message = message


def without_text_pipeline() -> None:
    """`trellis/__init__.py` imports the text pipeline, which imports transformers and
    open3d at its top, and FlexiCubes takes one shape check from kaolin, a compiled
    library. The image pipeline calls none of them, so a stand-in takes the place of each
    one that is missing; using one of the first two fails loudly."""
    import importlib.util
    import types

    for name in ("transformers", "open3d"):
        if importlib.util.find_spec(name) is not None:
            continue

        class _Absent(types.ModuleType):
            # Attributes are read at import (type hints such as o3d.geometry.TriangleMesh),
            # so each one is another stand-in; only calling one fails.
            def __getattr__(self, attr):
                if attr.startswith("__"):
                    raise AttributeError(attr)
                return _Absent(f"{self.__name__}.{attr}")

            def __call__(self, *_a, **_k):
                raise RuntimeError(f"{self.__name__} is not installed: text to 3D is off")

        sys.modules[name] = _Absent(name)

    if importlib.util.find_spec("kaolin") is None:
        def check_tensor(tensor, shape=None, dtype=None, device=None, throw=True):
            ok = True
            if shape is not None:
                ok = tensor.dim() == len(shape) and all(
                    want is None or have == want
                    for have, want in zip(tensor.shape, shape, strict=True))
            if ok and dtype is not None:
                ok = tensor.dtype == dtype
            if not ok and throw:
                raise ValueError(f"tensor of shape {tuple(tensor.shape)} is not {shape}")
            return ok

        testing = types.ModuleType("kaolin.utils.testing")
        testing.check_tensor = check_tensor
        utils = types.ModuleType("kaolin.utils")
        utils.testing = testing
        kaolin = types.ModuleType("kaolin")
        kaolin.utils = utils
        sys.modules.update({"kaolin": kaolin, "kaolin.utils": utils,
                            "kaolin.utils.testing": testing})


def cap_gpu() -> float | None:
    """Keep this process under TRELLIS_GPU_CAP_GB of the GPU."""
    cap = os.environ.get("TRELLIS_GPU_CAP_GB")
    if not cap:
        return None
    import torch

    total = torch.cuda.get_device_properties(0).total_memory
    torch.cuda.set_per_process_memory_fraction(min(1.0, float(cap) * 2**30 / total))
    return float(cap)


def local_dinov2(repo: str, weights: str):
    """`_init_image_cond_model` with DINOv2 built from its local code and given its
    weights from the file, in place of `torch.hub.load('facebookresearch/dinov2', ...)`,
    which fetches both."""
    import torch
    from torchvision import transforms

    def init(self, name: str) -> None:
        model = torch.hub.load(repo, name, source="local", pretrained=False)
        state = torch.load(weights, map_location="cpu", weights_only=True)
        model.load_state_dict(state)
        model.eval()
        self.models["image_cond_model"] = model
        self.image_cond_model_transform = transforms.Compose([
            transforms.Normalize(mean=[0.485, 0.456, 0.406], std=[0.229, 0.224, 0.225]),
        ])

    return init


def load(job: dict):
    """The image pipeline with only the mesh path's models, all on the CPU."""
    import torch
    from trellis import models
    from trellis.pipelines import TrellisImageTo3DPipeline, samplers

    TrellisImageTo3DPipeline._init_image_cond_model = local_dinov2(
        job["dinov2_repo"], job["dinov2_weights"])
    weights = job["weights"]
    with open(os.path.join(weights, "pipeline.json")) as handle:
        config = json.load(handle)["args"]
    loaded = {key: models.from_pretrained(os.path.join(weights, config["models"][key]))
              for key in MODELS}
    pipeline = TrellisImageTo3DPipeline(
        loaded,
        getattr(samplers, config["sparse_structure_sampler"]["name"])(
            **config["sparse_structure_sampler"]["args"]),
        getattr(samplers, config["slat_sampler"]["name"])(**config["slat_sampler"]["args"]),
        config["slat_normalization"],
        config["image_cond_model"],
    )
    pipeline.sparse_structure_sampler_params = config["sparse_structure_sampler"]["params"]
    pipeline.slat_sampler_params = config["slat_sampler"]["params"]
    for model in pipeline.models.values():
        model.to("cpu")
    # The pipeline takes its device from whichever model it finds first; every tensor it
    # makes belongs on the GPU.
    type(pipeline).device = property(lambda _self: torch.device("cuda"))
    return pipeline


def read_image(path: str):
    from PIL import Image, UnidentifiedImageError

    try:
        image = Image.open(path)
        image.load()
    except (OSError, UnidentifiedImageError, ValueError) as exc:
        raise Refused("bad_image", f"the image cannot be read: {exc}") from exc
    if image.mode in ("LA", "P", "PA") or (image.mode != "RGBA" and "transparency" in image.info):
        image = image.convert("RGBA")
    elif image.mode not in ("RGB", "RGBA"):
        image = image.convert("RGB")
    return image


def srgb_to_linear(colours):
    """The decoder's colours are what the training renders looked like (sRGB). glTF's
    COLOR_0 is linear (glTF 2.0, 3.7.2.1), so Blender would show sRGB values too dark."""
    import numpy as np

    return np.where(colours <= 0.04045, colours / 12.92, ((colours + 0.055) / 1.055) ** 2.4)


def generate(job: dict, report: dict) -> None:
    import numpy as np
    import torch
    import trimesh

    without_text_pipeline()
    # The pipeline's own run() is under no_grad; its stages called one by one are not.
    torch.set_grad_enabled(False)
    if not torch.cuda.is_available():
        raise Refused("failed", "CUDA is not available to this process")
    report["cap_gb"] = cap_gpu()
    seconds: dict[str, float] = {}
    peaks: dict[str, float] = {}
    report["seconds"], report["peak_gb"] = seconds, peaks
    mark = time.perf_counter()
    report["stage"] = "load"

    def stage(name: str, following: str) -> None:
        nonlocal mark
        torch.cuda.synchronize()
        now = time.perf_counter()
        seconds[name] = round(now - mark, 2)
        peaks[name] = round(torch.cuda.max_memory_allocated() / 2**30, 2)
        torch.cuda.reset_peak_memory_stats()
        mark = now
        report["stage"] = following

    pipeline = load(job)

    def only_on_gpu(*names: str) -> None:
        for key, model in pipeline.models.items():
            model.to("cuda" if key in names else "cpu")
        torch.cuda.empty_cache()

    stage("load", "preprocess")
    image = read_image(job["image"])
    try:
        image = pipeline.preprocess_image(image)
    except ValueError as exc:
        # An empty mask: nothing in the image stands out from its background.
        raise Refused("bad_image", "no object stands out from the image's background") from exc
    stage("preprocess", "condition")
    only_on_gpu("image_cond_model")
    cond = pipeline.get_cond([image])
    stage("condition", "structure")
    params = {"steps": int(job["steps"])}
    torch.manual_seed(int(job["seed"]))
    only_on_gpu("sparse_structure_flow_model", "sparse_structure_decoder")
    coords = pipeline.sample_sparse_structure(cond, 1, params)
    report["voxels"] = int(coords.shape[0])
    stage("structure", "latent")
    only_on_gpu("slat_flow_model")
    slat = pipeline.sample_slat(cond, coords, params)
    stage("latent", "decode")
    only_on_gpu("slat_decoder_mesh")
    mesh = pipeline.decode_slat(slat, ["mesh"])["mesh"][0]
    stage("decode", "export")
    if mesh.faces.shape[0] == 0:
        raise Refused("no_surface", "the decoder made no surface for this image")
    vertices = mesh.vertices.float().cpu().numpy()
    faces = mesh.faces.cpu().numpy()
    colours = srgb_to_linear(mesh.vertex_attrs[:, :3].float().clamp(0, 1).cpu().numpy())
    # TRELLIS is z-up; glTF is y-up, as its own to_glb turns it.
    vertices = vertices @ np.array([[1, 0, 0], [0, 0, -1], [0, 1, 0]], dtype=np.float32)
    rgba = np.concatenate([colours, np.ones_like(colours[:, :1])], axis=1)
    trimesh.Trimesh(vertices, faces, vertex_colors=(rgba * 255).round().astype(np.uint8),
                    process=False).export(job["out"])
    stage("export", "")
    report.update({
        "ok": True,
        "total": round(sum(seconds.values()), 2),
        "generate": round(sum(v for k, v in seconds.items() if k != "load"), 2),
        "peak": max(peaks.values()),
        "vertices": int(len(vertices)),
        "faces": int(len(faces)),
        "glb_bytes": os.path.getsize(job["out"]),
        "torch": torch.__version__,
    })


def write(path: str, report: dict) -> None:
    scratch = f"{path}.part"
    with open(scratch, "w", encoding="utf-8") as handle:
        json.dump(report, handle)
    os.replace(scratch, path)


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("usage: run.py JOB.json", file=sys.stderr)
        return 2
    with open(argv[1], encoding="utf-8") as handle:
        job = json.load(handle)
    for entry in reversed(job.get("paths") or ()):
        sys.path.insert(0, entry)
    os.environ["U2NET_HOME"] = job["u2net_home"]
    report: dict = {"ok": False, "image": os.path.basename(job["image"]),
                    "seed": job["seed"], "steps": job["steps"]}
    status = 0
    try:
        import torch

        try:
            generate(job, report)
        except (torch.OutOfMemoryError, RuntimeError) as exc:
            # spconv and some kernels report it as a RuntimeError of their own.
            if not isinstance(exc, torch.OutOfMemoryError) and "out of memory" not in str(exc):
                raise
            report.update(kind="out_of_memory",
                          message=f"out of GPU memory at {report.get('stage') or 'start'}")
            status = 3
    except Refused as refused:
        report.update(kind=refused.kind, message=refused.message)
        status = 4
    except Exception as exc:  # noqa: BLE001 - every failure is reported, never a bare crash
        report.update(kind="failed", message=f"{type(exc).__name__}: {exc}",
                      trace=traceback.format_exc()[-3000:])
        status = 1
    write(job["result"], report)
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv))
