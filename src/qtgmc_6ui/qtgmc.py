"""QTGMC adapter (WP-B): maps MasterSettings to vsdeinterlace.QTempGaussMC.

Pinned implementation: vsjetpack 3.0.0 ``vsdeinterlace.qtgmc.QTempGaussMC``.  Its keyword
arguments are ``<stage>__<argument>``; the keys used here are those names.
Fidelity mapping (verified by research/qtgmc-impl.md):
  field order   -> tff=True/False passed explicitly to bob()/deinterlace()
  double rate   -> .bob(clip, tff=...)
  single rate   -> .bob(clip, tff=...)[::2]   (NEVER fps_divisor=2 with default shutter angle)
  source match  -> source_match__iterations=3 (twice refined)
  lossless      -> lossless__mode=POSTSMOOTH (PRESHARPEN is NOT lossless)
  denoise off   -> default (full_denoise False, noise_restore 0)
  denoise on    -> denoise__full_denoise=True, denoise__func=DFTTest(sigma), denoise__tr=1
                   (requires dfttest2; lossless then re-weaves DENOISED fields: warn)

Presets: QTempGaussMC has none; PRESET_TABLE holds this project's table, derived from
havsfunc's table (havsfunc/havsfunc.py @ aa79ebc9eb; the preset arrays are at lines
919-942 of that file, not 413-437 as older notes say) with the mapping in
research/qtgmc-impl.md §1:
  TR0 -> prefilter__tr, TR1 -> basic__tr, TR2 -> final__tr,
  Rep0 -> prefilter__mask_shimmer_args.erosion_distance, Rep2 -> final__mask_shimmer_args.erosion_distance,
  NNSize/NNeurons -> NNEDI3(nsize, nns) (basic__bobber), BlockSize/Overlap -> analyze__blksize/analyze__overlap
  (overlap is the blksize divisor), SLRad -> sharpen_limit__radius, Sbb -> back_blend__mode (0 = NONE).
havsfunc columns used: placebo, very slow, slower, slow, medium, fast, faster, draft (draft's
"Bob" interpolator becomes a Catrom bob).  havsfunc rules kept: final_tr is at least 1 with
source match; sharpness limiting is left off with source match (the library default).

``build_kwargs`` returns a JSON-able description (enums by name, the bobber and the denoiser
as small dicts) that is stored in JobResult.qtgmc_kwargs and rendered by graph.script_text;
``materialize_kwargs`` turns it into real QTempGaussMC keyword arguments.
"""

from __future__ import annotations

import importlib.util
from typing import Any

from .errors import ComponentError, ErrorCode, InputError
from .models import ChromaMode, FieldOrder, MasterSettings, Preset, RateMode

SOURCE_MATCH_TWICE_REFINED = 3  # source_match iterations
BACK_BLEND = {0: "NONE", 1: "PRELIMIT", 2: "POSTLIMIT", 3: "BOTH"}  # havsfunc Sbb -> BackBlendMode

HD_BLKSIZE_WIDTH = 1100  # havsfunc: block size 32 above this width


def _entry(tr0: int, tr1: int, tr2: int, rep0: int, rep2: int, bobber: Any, slrad: int, sbb: int,
           blksize: int, overlap: int) -> dict[str, Any]:
    return {
        "prefilter__tr": tr0,
        "basic__tr": tr1,
        "final__tr": tr2,
        "prefilter__mask_shimmer_args": {"erosion_distance": rep0},
        "final__mask_shimmer_args": {"erosion_distance": rep2},
        "basic__bobber": bobber,
        "analyze__blksize": blksize,
        "analyze__overlap": overlap,
        "sharpen_limit__radius": slrad,
        "back_blend__mode": BACK_BLEND[sbb],
    }


def _nnedi3(nsize: int, nns: int) -> dict[str, Any]:
    return {"nnedi3": {"nsize": nsize, "nns": nns}}


#                             TR0 TR1 TR2 Rep0 Rep2  bobber          SLRad Sbb blk ovl
PRESET_TABLE: dict[Preset, dict[str, Any]] = {
    Preset.DRAFT: _entry(0, 1, 0, 0, 0, {"catrom": {}}, 0, 0, 32, 4),
    Preset.FASTER: _entry(1, 1, 0, 0, 4, _nnedi3(4, 0), 1, 0, 32, 2),
    Preset.FAST: _entry(2, 1, 0, 3, 4, _nnedi3(5, 0), 1, 0, 16, 2),
    Preset.MEDIUM: _entry(2, 1, 1, 3, 4, _nnedi3(5, 1), 1, 0, 16, 2),
    Preset.SLOW: _entry(2, 1, 1, 4, 4, _nnedi3(1, 1), 1, 0, 16, 2),
    Preset.SLOWER: _entry(2, 2, 1, 4, 4, _nnedi3(1, 1), 1, 1, 16, 2),
    Preset.VERY_SLOW: _entry(2, 2, 2, 4, 4, _nnedi3(1, 2), 1, 1, 16, 2),
    Preset.PLACEBO: _entry(2, 2, 3, 4, 4, _nnedi3(1, 2), 3, 3, 16, 2),
}
PRESET_TABLE[Preset.DRAFT]["sharpen__strength"] = 0  # havsfunc draft: SMode 0

PRESET_ORDER: tuple[Preset, ...] = tuple(PRESET_TABLE)


def default_preset(width: int, height: int) -> Preset:
    """SD (height <= 576) -> SLOWER, 720p (<= 720) -> MEDIUM, 1080 and above -> FAST."""
    if height <= 576:
        return Preset.SLOWER
    if height <= 720:
        return Preset.MEDIUM
    return Preset.FAST


def build_kwargs(settings: MasterSettings, preset: Preset, width: int, height: int) -> dict[str, Any]:
    """Final QTempGaussMC(**kwargs) as a JSON-able dict; HD uses blksize 32 like havsfunc (width > 1100)."""
    kw: dict[str, Any] = {k: (dict(v) if isinstance(v, dict) else v) for k, v in PRESET_TABLE[preset].items()}
    if width > HD_BLKSIZE_WIDTH:
        kw["analyze__blksize"] = max(int(kw["analyze__blksize"]), 32)
    if settings.source_match:
        kw["source_match__iterations"] = SOURCE_MATCH_TWICE_REFINED
        kw["final__tr"] = max(int(kw["final__tr"]), 1)
        # havsfunc disables sharpness limiting with source match; the library default does too
        kw.pop("sharpen_limit__radius", None)
    else:
        kw["source_match__iterations"] = 0
    kw["lossless__mode"] = "POSTSMOOTH" if settings.lossless else "NONE"
    if settings.denoise_sigma > 0:
        kw["denoise__full_denoise"] = True
        kw["denoise__tr"] = 1
        kw["denoise__func"] = {"dfttest": {"sigma": float(settings.denoise_sigma)}}
    return kw


# kwargs whose value is the name of a member of an enum nested in QTempGaussMC
ENUM_KEYS: dict[str, str] = {"lossless__mode": "LosslessMode", "back_blend__mode": "BackBlendMode"}


def materialize_kwargs(kwargs: dict[str, Any]) -> dict[str, Any]:
    """JSON description -> real QTempGaussMC keyword arguments (imports vsjetpack lazily)."""
    from vsdeinterlace import QTempGaussMC

    out: dict[str, Any] = {}
    for k, v in kwargs.items():
        if k == "basic__bobber":
            out[k] = _make_bobber(v)
        elif k == "denoise__func":
            from vsdenoise import DFTTest

            out[k] = DFTTest(**v["dfttest"])
        elif k in ENUM_KEYS:
            out[k] = getattr(QTempGaussMC, ENUM_KEYS[k])[v]
        else:
            out[k] = dict(v) if isinstance(v, dict) else v
    return out


def construct(kwargs: dict[str, Any]) -> Any:
    """QTempGaussMC from a build_kwargs() description."""
    from vsdeinterlace import QTempGaussMC

    return QTempGaussMC(**materialize_kwargs(kwargs))


def _make_bobber(spec: dict[str, Any]) -> Any:
    if "nnedi3" in spec:
        from vsaa import NNEDI3

        return NNEDI3(**spec["nnedi3"])
    if "catrom" in spec:
        from vskernels import Catrom

        return Catrom(**spec["catrom"])
    raise ValueError(f"unknown bobber spec {spec!r}")


def is_yuv411(fmt: Any) -> bool:
    return fmt.color_family.name == "YUV" and fmt.subsampling_w == 2 and fmt.subsampling_h == 0


def denoise_available() -> bool:
    """dfttest2 python module importable and the dfttest2_cpu plugin loaded in the open core."""
    from . import vsenv

    vc = vsenv.current()
    return bool(importlib.util.find_spec("dfttest2")) and vc is not None and vc.has("dfttest2_cpu")


def deinterlace(clip: Any, settings: MasterSettings, field_order: FieldOrder, preset: Preset) -> Any:
    """Return the deinterlaced VideoNode (double or single rate).  4:1:1 input is converted to
    4:2:2 by point resize before and back after (ChromaMode.KEEP) - bit-exact for the field lines."""
    import vapoursynth as vs

    if settings.denoise_sigma > 0 and not denoise_available():
        raise ComponentError(
            ErrorCode.DENOISE_UNAVAILABLE,
            "denoising needs the optional dfttest2 plugin and python module, which are not available",
            "run without --denoise, or install a qtgmc-6ui build that bundles dfttest2",
        )
    fmt = clip.format
    if fmt is None:
        raise InputError(ErrorCode.INPUT_FORMAT_UNSUPPORTED, "variable-format clips are not supported")
    src_fmt = fmt
    tff = field_order == FieldOrder.TFF
    # the _FieldBased prop and the explicit tff must agree (the lossless re-weave reads both)
    clip = vs.core.std.SetFieldBased(clip, 2 if tff else 1)
    if is_yuv411(fmt):
        # mvu.Super rejects 4:1:1; horizontal chroma duplication is field-safe (verified bit-exact)
        clip = vs.core.resize.Point(clip, format=fmt.replace(subsampling_w=1).id)
    kwargs = build_kwargs(settings, preset, clip.width, clip.height)
    q = construct(kwargs)
    out = q.bob(clip, tff=tff)
    if settings.rate == RateMode.SINGLE:
        out = out[::2]
    if is_yuv411(src_fmt) and settings.chroma == ChromaMode.KEEP:
        out = vs.core.resize.Point(out, format=src_fmt.id)
    return out


def fidelity_warnings(settings: MasterSettings) -> list[str]:
    """User-facing warnings: denoise breaks field preservation; lossless off; source match off."""
    w: list[str] = []
    if settings.denoise_sigma > 0:
        w.append(
            f"denoise (sigma {settings.denoise_sigma:g}) alters the image: lossless re-weaves the DENOISED fields, "
            "original pixels are no longer preserved"
        )
    if not settings.lossless:
        w.append("lossless is off: synthesised lines replace the original field lines in the output")
    if not settings.source_match:
        w.append("source match is off: lossless still preserves the original fields, source match only improves the synthesised lines")
    if settings.chroma == ChromaMode.YUV422:
        w.append("chroma 422: a 4:1:1 source is written as 4:2:2 (chroma duplicated, not resampled)")
    return w
