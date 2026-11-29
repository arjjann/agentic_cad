"""Natural-language CAD generation: the one function an application calls.

    from agentic_cad import generate_cad
    result = generate_cad("a 60 x 40 x 10 mm plate with two 6 mm holes", out_root="outputs")
    print(result.summary)            # what happened, in one paragraph
    print(result.files)              # {"plate.step": Path(...), "plate.stl": ..., "summary.md": ...}

Pipeline: accept prompt -> clean and validate it -> run the agent (design_expert, script_writer,
executor, reviewer) -> export a deliverable folder (see exporter.py).
"""
import re
import shutil
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Callable, Optional

from . import common, graph
from .exporter import export_bundle
from .state import ALLOWED_FORMATS, EXPORT_FORMATS, USE_VLM

MAX_PROMPT_CHARS = 2000


class PromptError(ValueError):
    """The request cannot be accepted (empty, too long, wrong type)."""


class FormatError(ValueError):
    """An unsupported export format was requested."""


class GenerationError(RuntimeError):
    """The agent run itself broke (network, model error, ...), as opposed to a failed design."""


# ----------------------------------------------------------------------------- input handling
def normalize_prompt(prompt) -> str:
    """Strip control characters, tidy whitespace, and enforce basic limits."""
    if not isinstance(prompt, str):
        raise PromptError(f"the request must be text, got {type(prompt).__name__}")
    text = "".join(ch for ch in prompt if ch == "\n" or ch == "\t" or ch >= " ")      # drop control chars
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" ?\n ?", "\n", text)                                              # no padding around line breaks
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if not text:
        raise PromptError("the request is empty. Describe the part, e.g. "
                          "'a 60 mm flange, 8 mm thick, with 4 holes of 6.6 mm on a 45 mm bolt circle'")
    if len(text) > MAX_PROMPT_CHARS:
        raise PromptError(f"the request is too long ({len(text)} characters, limit {MAX_PROMPT_CHARS}); "
                          "describe one part at a time")
    return text


def normalize_formats(formats) -> list:
    """Accept 'step,stl' or a list. STEP is always included (the reviewer re-validates it)."""
    items = formats.replace(" ", "").split(",") if isinstance(formats, str) else list(formats)
    items = [f.lower().lstrip(".") for f in items if f]
    unknown = [f for f in items if f not in ALLOWED_FORMATS]
    if unknown:
        raise FormatError(f"unsupported format(s) {unknown}; choose from {list(ALLOWED_FORMATS)}")
    return ["step"] + [f for f in dict.fromkeys(items) if f != "step"]


# ----------------------------------------------------------------------------- result
@dataclass
class GenerationResult:
    success: bool
    status: str                      # "success" | "needs_human_review"
    prompt: str
    out_dir: Path
    files: dict                      # name -> Path (CAD files, script, plan, report, views, summary, manifest)
    summary: str                     # one paragraph, safe to show a user
    metadata: dict = field(default_factory=dict)       # bbox, volume, topology (empty if nothing was built)
    validation: dict = field(default_factory=dict)     # verdict, counts, failed checks
    plan: Optional[dict] = None
    attempts: dict = field(default_factory=dict)
    clarifications: list = field(default_factory=list)
    elapsed_s: float = 0.0

    def to_dict(self) -> dict:
        d = asdict(self)
        d["out_dir"] = str(self.out_dir)
        d["files"] = {k: str(v) for k, v in self.files.items()}
        return d

    def cad_files(self) -> dict:
        """Only the validated CAD files (empty when the run failed)."""
        return {n: p for n, p in self.files.items()
                if self.success and p.suffix.lstrip(".") in ALLOWED_FORMATS}


def _summarize(ok: bool, final: dict, manifest: dict, out_dir: Path) -> str:
    meta, val = manifest["metadata"], manifest["validation"]
    if ok:
        b = meta["bbox_mm"]
        text = (f"Built '{manifest['part_name']}': {b[0]} x {b[1]} x {b[2]} mm, volume {meta['volume_mm3']} mm3. "
                f"{val['passed']} checks passed"
                + (f" ({val['skipped']} skipped)" if val["skipped"] else "")
                + f" in {manifest['attempts']['executor_runs']} run(s).")
        assumed = [p["name"] for p in final["plan"]["parameters"] if p["source"] == "assumed"]
        if assumed:
            text += f" Values I assumed: {', '.join(assumed)}."
        return text + f" Files: {out_dir}"
    why = val["feedback"] or final.get("error") or "the agent hit its retry limit"
    return (f"No validated part after {manifest['attempts']['executor_runs']} run(s). Last problem: {why} "
            f"Diagnostics (plan, last script, report) are in {out_dir}")


# ----------------------------------------------------------------------------- the function
def generate_cad(prompt: str, *, out_root="outputs", formats=EXPORT_FORMATS, use_vlm: bool = USE_VLM,
                 ask: Optional[Callable[[str, str], str]] = None,
                 progress: Optional[Callable[[str], None]] = None,
                 name: Optional[str] = None, keep_run_files: bool = True) -> GenerationResult:
    """Natural-language request in, validated CAD files out.

    ask(question, assumption) -> answer   lets the design expert query the user when a request is
                                          genuinely ambiguous; without it, it states assumptions instead.
    progress(line)                        receives each node's progress line (default: print).
    Raises PromptError / FormatError for bad input, MissingCredentialsError when no API key is set,
    GenerationError if the agent run itself breaks. A failed DESIGN is not an exception: it returns
    success=False with diagnostics.
    """
    started = time.time()
    text = normalize_prompt(prompt)
    fmts = normalize_formats(formats)
    out_root = Path(out_root)
    out_root.mkdir(parents=True, exist_ok=True)

    previous = common.set_progress(progress)
    try:
        final = graph.run(text, out_root=str(out_root / "_runs"), use_vlm=use_vlm, ask=ask, export_formats=fmts)
    except common.MissingCredentialsError:
        raise
    except Exception as exc:                                    # noqa: BLE001
        raise GenerationError(f"the agent run failed: {type(exc).__name__}: {exc}") from exc
    finally:
        common.set_progress(previous)

    bundle = export_bundle(final, out_root, fmts, name=name)
    if not keep_run_files:
        shutil.rmtree(final["run_dir"], ignore_errors=True)

    manifest = bundle["manifest"]
    return GenerationResult(
        success=bundle["ok"], status=manifest["status"], prompt=text, out_dir=bundle["out_dir"],
        files=bundle["files"], summary=_summarize(bundle["ok"], final, manifest, bundle["out_dir"]),
        metadata=manifest["metadata"], validation=manifest["validation"], plan=final.get("plan"),
        attempts=manifest["attempts"], clarifications=final.get("clarifications", []),
        elapsed_s=round(time.time() - started, 2))