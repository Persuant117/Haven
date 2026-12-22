"""
title: Haven - H3 Reference Video Generation
author: Haven
description: Generate audio-video with MiniMax H3 Ref2VA and optional image, video and audio references.
version: 0.2.2
required_open_webui_version: 0.13.5
"""

import asyncio
import json
import math
import mimetypes
import secrets
import subprocess
from pathlib import Path
from runpy import run_path
from typing import Literal, Optional
from urllib.parse import urlparse, parse_qs

from pydantic import BaseModel, Field

import aiohttp
from PIL import Image
from open_webui.models.chats import Chats
from open_webui.models.chat_messages import ChatMessages
from open_webui.models.files import Files
from open_webui.models.users import UserModel
from open_webui.routers.images import upload_image

LORA_HELPER = r"C:\HavenExample\Haven-v2\build\helpers\haven_lora.py"
LORA_WORKFLOW = "h3_ref2va"


WORKFLOW_CHECKPOINT = "__workflow__"


def _model_inventory(search="", categories=("diffusion_models", "loras")):
    roots = [
        Path(r"C:\HavenExample\FastModels"),
        Path(r"C:\HavenExample\FastModels\testing"),
        Path(r"C:\HavenExample\FastModels\FLUX3"),
        Path(r"C:\HavenExample\Storage\Models\ComfyUI"),
        Path(r"C:\HavenExample\ComfyUI_windows_portable\ComfyUI\models"),
    ]
    result = {"diffusion_models": [], "loras": []}
    for root in roots:
        for folder, category in [
            ("diffusion_models", "diffusion_models"),
            ("unet", "diffusion_models"),
            ("loras", "loras"),
        ]:
            base = root / folder
            if category not in categories or not base.is_dir():
                continue
            for path in base.rglob("*"):
                if (
                    path.is_file()
                    and path.suffix.lower()
                    in {
                        ".safetensors",
                        ".ckpt",
                        ".pt",
                        ".pth",
                        ".bin",
                        ".gguf",
                        ".sft",
                    }
                    and search.lower() in path.name.lower()
                ):
                    result[category].append(path.relative_to(base).as_posix())
    return {k: sorted(set(v)) for k, v in result.items()}


class Tools:
    class Valves(BaseModel):
        default_checkpoint: str = Field(
            default=WORKFLOW_CHECKPOINT,
            title="Default Checkpoint",
            description="Choose a candidate from local diffusion model folders. Inventory does not establish Ref2VA compatibility or ComfyUI registration.",
            json_schema_extra={
                "input": {"type": "select", "options": "get_checkpoint_options"}
            },
        )
        default_steps: int = Field(
            default=0,
            title="Default Sampling Steps",
            description="0 = automatic workflow steps (20 standard / 4 Turbo). Other values are explicit step overrides.",
        )
        default_sampler: str = Field(
            default="res_multistep",
            title="Default Sampler",
            description="Native ComfyUI sampler name. Change to match your chosen checkpoint.",
        )
        default_scheduler: str = Field(
            default="simple",
            title="Default Scheduler",
            description="Native ComfyUI scheduler name. Change to match your chosen checkpoint.",
        )
        default_turbo: bool = Field(
            default=False,
            title="Enable External Turbo by Default",
            description="Apply the workflow's external Turbo LoRA; independent of creative LoRAs. Normally leave off for baked-in Turbo checkpoints.",
        )

        enable_default_loras: bool = Field(
            default=True,
            title="Enable Default LoRAs",
            description="Automatically apply selected creative LoRAs in default mode.",
        )
        selected_default_loras: list[str] = Field(
            default_factory=list,
            title="Default LoRAs",
            description="Select registered Ref2VA creative LoRAs to apply automatically.",
            json_schema_extra={
                "input": {"type": "multiselect", "options": "get_lora_options"}
            },
        )
        default_loras: str = Field(
            default="",
            title="Default LoRA Strength Overrides",
            description="Optional name=strength overrides for selected defaults; separate with newlines or semicolons.",
        )
        apply_defaults_to_alternate_checkpoints: bool = Field(
            default=False,
            title="Apply Defaults to Alternate Checkpoints",
            description="Off preserves the previous behavior: alternate checkpoints receive no automatic creative LoRAs. Explicit selections still work.",
        )

        enable_h3_memory_optimization: bool = Field(
            default=True,
            title="Enable H3 Memory Optimization",
            description="Apply H3 memory optimization after all LoRAs. Disable to restore the original memory path.",
        )
        h3_mlp_memory: Literal["auto", "off", "convrot_2slice_experimental"] = Field(
            default="auto",
            title="H3 MLP Memory Optimization",
            description="Auto is the standard path. The two-slice mode is experimental.",
        )
        h3_chunk_rows: int = Field(
            default=4096,
            gt=0,
            title="H3 Activation Chunk Rows",
            description="Smaller chunks reduce activation memory; larger chunks may be faster.",
        )
        h3_precision_mode: Literal["Auto", "BF16", "Preserve native", "Force quant"] = (
            Field(
                default="Auto",
                title="H3 Precision Mode",
                description="Auto preserves floating checkpoints and supported native quantized execution. Force quant can change floating weights to INT8.",
            )
        )
        h3_qkv_streaming_mode: Literal["Off", "Auto", "Forced"] = Field(
            default="Auto",
            title="H3 QKV Streaming",
            description="Auto preserves compatible attention selection. Forced permits replacing dense attention with Kitchen.",
        )
        h3_attention_memory_mode: Literal["Standard", "Lower VRAM (slower)"] = Field(
            default="Standard",
            title="H3 Attention Memory Mode",
            description="Lower VRAM trades speed for memory and may slightly change INT8 attention output.",
        )
        enable_h3_sparse_attention: bool = Field(
            default=False,
            title="Enable H3 Sparse Attention",
            description="Optional target-video attention acceleration. Can change motion, consistency and prompt adherence.",
        )
        h3_video_attention_budget: float = Field(
            default=0.50,
            allow_inf_nan=False,
            title="H3 Video Attention Budget",
            description="Recommended 0.01 to 1.0. Lower is faster but may reduce quality. The node saturates outside its recommended range.",
        )
        h3_denser_early_ramp: bool = Field(
            default=True,
            title="H3 Denser Early Ramp",
            description="Starts at no less than 50% attention, then ramps toward the selected budget. No effect at budgets of 0.50 or higher.",
        )

        @classmethod
        def get_checkpoint_options(cls) -> list[dict]:
            names = _model_inventory(categories=("diffusion_models",))[
                "diffusion_models"
            ]
            return [
                {"value": WORKFLOW_CHECKPOINT, "label": "Use workflow checkpoint"},
                *[
                    {"value": name, "label": name}
                    for name in names
                    if not name.lower().endswith(".gguf")
                ],
            ]

        @classmethod
        def get_lora_options(cls) -> list[dict]:
            return run_path(LORA_HELPER)["valve_options"](LORA_WORKFLOW)

    def __init__(self):
        self.valves = self.Valves()
        self._input = Path(r"C:\HavenExample\Haven-v2-Private\Input").resolve()
        self._output = Path(r"C:\HavenExample\Haven-v2-Private\Output").resolve()
        self._workflow = Path(
            r"C:\HavenExample\Haven-v2\build\comfy\api_workflows\haven-h3-ref2va.json"
        )
        self._endpoint = "http://127.0.0.1:8090/upstream/comfyui_auto/rest/v1"
        self._execution_timeout = 3600
        self._http_timeout = 3960
        self._images = {".png", ".jpg", ".jpeg", ".webp"}
        self._videos = {
            ".mp4",
            ".mov",
            ".mkv",
            ".webm",
            ".avi",
            ".m4v",
            ".mpeg",
            ".mpg",
            ".wmv",
            ".ogv",
            ".ts",
            ".m2ts",
            ".3gp",
            ".flv",
        }

    async def list_ref2va_model_files(self, search: str = "") -> dict:
        """List local diffusion checkpoints and LoRA filenames in Haven's known model directories. These are candidates, not a compatibility test.

        :param search: Optional case-insensitive filename search; empty lists all.
        """
        result = _model_inventory(search)
        return {
            **{k: sorted(set(v)) for k, v in result.items()},
            "message": "Disk inventory only. UNETLoader compatibility and actual ComfyUI registration are not guaranteed. Use Ref2VA-compatible checkpoints; FL2VA and GGUF may need a different graph/loader.",
        }

    async def _resolve(self, reference, metadata, user):
        source, sep, name = reference.partition(":")
        source = source.lower()
        if not sep or not name:
            raise ValueError(
                "Use conversation:<file_id>, input:<filename>, or output:<filename>."
            )
        if source in ("input", "output"):
            root = self._input if source == "input" else self._output
            path = (root / name).resolve()
            if not path.is_relative_to(root) or not path.is_file():
                raise ValueError("Reference not found in the selected folder.")
            return (
                source,
                path,
                path.name,
                mimetypes.guess_type(path.name)[0] or "application/octet-stream",
            )
        if source != "conversation":
            raise ValueError("Unknown reference source.")
        chat_id = metadata.get("chat_id")
        user_id = (user or {}).get("id")
        if not chat_id or not user_id:
            raise ValueError("No authenticated saved chat.")
        chat = await Chats.get_chat_by_id_and_user_id(chat_id, user_id)
        if not chat:
            raise ValueError("Conversation not available.")
        messages = (await ChatMessages.get_messages_map_by_chat_id(chat_id)) or {}
        if not messages:
            messages = (chat.chat or {}).get("history", {}).get("messages", {})
        for mid, message in messages.items():
            links = await Chats.get_chat_files_by_chat_id_and_message_id(chat_id, mid)
            ids = [link.file_id for link in links]
            ids.extend(
                a.get("id") for a in message.get("files") or [] if isinstance(a, dict)
            )
            if name not in ids:
                continue
            file = await Files.get_file_by_id_and_user_id(name, user_id)
            if file and file.path and Path(file.path).is_file():
                mime = (
                    (file.meta or {}).get("content_type")
                    or mimetypes.guess_type(file.filename)[0]
                    or "application/octet-stream"
                )
                return source, Path(file.path), file.filename, mime
        raise ValueError("Reference is not an available owned attachment in this chat.")

    @staticmethod
    def _probe(path):
        result = subprocess.run(
            ["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(path)],
            capture_output=True,
            text=True,
            check=True,
        )
        return json.loads(result.stdout).get("streams", [])

    @staticmethod
    def _dimensions(ratio, mp):
        if not math.isfinite(ratio) or not math.isfinite(mp) or ratio <= 0 or mp <= 0:
            raise ValueError(
                "Aspect ratio and megapixels must be positive finite values."
            )
        area = mp * 1024 * 1024
        return tuple(
            max(32, round(v / 32) * 32)
            for v in (math.sqrt(area * ratio), math.sqrt(area / ratio))
        )

    @staticmethod
    def _video_ratio(streams):
        stream = next(
            s
            for s in streams
            if s.get("codec_type") == "video"
            and not s.get("disposition", {}).get("attached_pic")
        )
        w, h = stream["width"], stream["height"]
        sar = stream.get("sample_aspect_ratio", "1:1")
        try:
            a, b = map(float, sar.split(":"))
            if a > 0 and b > 0:
                w *= a / b
        except (ValueError, ZeroDivisionError):
            pass
        rotation = float((stream.get("tags") or {}).get("rotate", 0))
        for side in stream.get("side_data_list", []):
            if "rotation" in side:
                rotation = float(side["rotation"])
        return h / w if round(rotation) % 180 == 90 else w / h

    @staticmethod
    def _add(wf, class_type, inputs, title):
        node = str(max(map(int, wf)) + 1)
        wf[node] = {
            "class_type": class_type,
            "inputs": inputs,
            "_meta": {"title": title},
        }
        return node

    async def _stage(self, session, resolved):
        source, path, name, mime = resolved
        if source == "input":
            return path.relative_to(self._input).as_posix()
        with path.open("rb") as handle:
            form = aiohttp.FormData()
            form.add_field("file", handle, filename=name, content_type=mime)
            async with session.post(self._endpoint + "/upload", data=form) as response:
                if response.status >= 400:
                    raise RuntimeError(
                        f"Upload HTTP {response.status}: {await response.text()}"
                    )
                return (await response.json())["files"][0]["name"]

    async def generate_h3_ref2va(
        self,
        prompt: str,
        references: Optional[list[str]] = None,
        audio_references: Optional[list[str]] = None,
        video_audio_indices: Optional[list[int]] = None,
        aspect_ratio: str = "auto",
        megapixels: float = 0.6,
        duration: float = 10.0,
        checkpoint: Optional[str] = None,
        turbo: Optional[bool] = None,
        steps: Optional[int] = None,
        loras: Optional[list[str]] = None,
        lora_strengths: Optional[list[float]] = None,
        lora_mode: str = "default",
        ref_image_size: str = "match",
        seed: int = -1,
        sampler: Optional[str] = None,
        scheduler: Optional[str] = None,
        generated_audio: bool = True,
        __request__=None,
        __user__: dict = None,
        __metadata__: dict = None,
        __event_emitter__=None,
    ) -> dict:
        """Generate new video with H3 Ref2VA. References are optional and guide appearance, scene, motion and sound; they are not exact first-frame anchors.

        :param prompt: Natural-language scene, movement, camera, sound and dialogue. Use <Picture 1>, <Video 1>, <Audio 1> etc. Images/videos numbered independently in supplied order. Audio tags count selected video soundtracks in video order first, then standalone audio.
        :param references: Ordered mixed visual references, conversation:<file_id>, input:<filename>, output:<filename>. First visual determines automatic aspect ratio. Images PNG/JPEG/WebP; video containers subject to FFmpeg support.
        :param audio_references: Optional ordered standalone audio references, same source syntax. Audio files or audio-bearing videos, subject to native decoder support.
        :param video_audio_indices: Optional 1-based video numbers whose soundtracks to condition on; omitted means no video soundtrack conditioning.
        :param aspect_ratio: auto matches first visual, otherwise 16:9; or explicit W:H such as 9:16 or 3:2.
        :param megapixels: Target area in units of 1024*1024 pixels; default 0.4. Dimensions aligned to 32.
        :param duration: Requested seconds; frame count rounded up to native 17n+5 at 24 FPS.
        :param checkpoint: Compatible Ref2VA UNETLoader filename. Omit to use the configured Valve; __workflow__ selects the native workflow checkpoint. Other checkpoints may need different sampling settings. Disk inventory is not proof of compatibility.
        :param turbo: Apply external 4-step Turbo LoRA; omit to use Valve. Explicit false disables it. Do not stack on baked Turbo unless intentionally requested.
        :param steps: Explicit sampling steps; omit to use Valve (0 in Valve = automatic workflow steps, 20 standard / 4 Turbo).
        :param loras: Ordered registered creative LoRA names or filenames, optionally name=strength. Omitted or empty uses the selected defaults in default mode. Explicit selections override matching defaults without removing others. Use only registered compatible LoRAs.
        :param lora_strengths: Optional legacy parallel strengths for explicit loras; omit when using inline name=strength. Uses registry strengths when neither is specified.
        :param lora_mode: default merges enabled Valve defaults with explicit selections; none bypasses all creative LoRAs; only uses explicit selections alone. Turbo is independent. Alternate checkpoint defaults are off unless enabled in Valves.
        :param ref_image_size: match (default) or max (costlier, higher identity detail).
        :param seed: -1 random, otherwise explicit native seed.
        :param sampler: Native sampler name; omit to use the configured Valve.
        :param scheduler: Native scheduler name; omit to use the configured Valve.
        :param generated_audio: Include generated audio track, true by default. False omits it from output.
        :return: Actual generation settings and persistent playable video attachments.
        """
        metadata = {
            key: (__metadata__ or {}).get(key)
            for key in ("chat_id", "message_id", "session_id")
        }
        if not metadata["chat_id"] or not __event_emitter__:
            return {"error": "Use this tool in a saved chat."}
        result, settings, saved_files = {}, {}, []
        try:
            user = UserModel.model_validate(__user__)
            wf = json.loads(self._workflow.read_text(encoding="utf-8-sig"))
            cond = wf["136"]["inputs"]
            for key in list(cond):
                if key.startswith(
                    ("ref_images.", "ref_videos.", "ref_video_audios.", "ref_audios.")
                ):
                    del cond[key]
            visual = []
            for ref in references or []:
                resolved = await self._resolve(ref, metadata, __user__)
                suffix = Path(resolved[2]).suffix.lower()
                if suffix in self._images:
                    kind = "image"
                elif suffix in self._videos or resolved[3].lower().startswith("video/"):
                    kind = "video"
                else:
                    raise ValueError(f"Unsupported visual reference: {ref}")
                visual.append((ref, kind, resolved))
            audio = [
                (ref, await self._resolve(ref, metadata, __user__))
                for ref in audio_references or []
            ]
            ni = sum(kind == "image" for _, kind, _ in visual)
            nv = sum(kind == "video" for _, kind, _ in visual)
            if ni > 9 or nv > 3 or len(audio) > 3:
                raise ValueError(
                    "Installed H3 node supports 9 images, 3 videos and 3 standalone audio references."
                )
            selected_audio = set(video_audio_indices or [])
            if any(i < 1 or i > nv for i in selected_audio):
                raise ValueError(
                    "Soundtrack selection must refer to an existing 1-based video number."
                )
            video_info = {}
            for _, kind, resolved in visual:
                if kind == "video":
                    video_info[resolved[1]] = await asyncio.to_thread(
                        self._probe, resolved[1]
                    )
            if aspect_ratio.lower() == "auto":
                ratio = 16 / 9
                if visual:
                    _, kind, resolved = visual[0]
                    if kind == "image":
                        with Image.open(resolved[1]) as im:
                            w, h = im.size
                            if im.getexif().get(274) in (5, 6, 7, 8):
                                w, h = h, w
                            ratio = w / h
                    else:
                        ratio = self._video_ratio(video_info[resolved[1]])
            else:
                w, h = map(float, aspect_ratio.split(":"))
                ratio = w / h
            width, height = self._dimensions(ratio, megapixels)
            if not math.isfinite(duration) or duration <= 0:
                raise ValueError("Duration must be positive and finite.")
            raw = max(5, round(duration * 24))
            frames = raw + (5 - raw % 17) % 17
            actual_seed = secrets.randbits(64) if seed == -1 else seed
            cond.update(
                width=width, height=height, length=frames, ref_image_size=ref_image_size
            )
            wf["138"]["inputs"]["value"] = prompt
            wf["129"]["inputs"]["noise_seed"] = actual_seed
            sampler = self.valves.default_sampler if sampler is None else sampler
            scheduler = (
                self.valves.default_scheduler if scheduler is None else scheduler
            )
            turbo = self.valves.default_turbo if turbo is None else turbo
            wf["123"]["inputs"]["sampler_name"] = sampler
            wf["124"]["inputs"]["scheduler"] = scheduler
            base_checkpoint = wf["127"]["inputs"]["unet_name"]
            checkpoint = checkpoint or self.valves.default_checkpoint
            if checkpoint in ("", WORKFLOW_CHECKPOINT):
                checkpoint = base_checkpoint
            wf["127"]["inputs"]["unet_name"] = checkpoint
            turbo_lora = wf["145"]["inputs"].copy()
            actual_steps = (
                steps if steps is not None else (self.valves.default_steps or None)
            )
            if actual_steps is None:
                actual_steps = wf["144" if turbo else "143"]["inputs"]["value"]
            helper = run_path(LORA_HELPER)
            selections = list(loras or [])
            if lora_strengths is not None:
                if len(selections) != len(lora_strengths):
                    raise ValueError(
                        "Supply one strength per explicitly selected LoRA."
                    )
                if any("=" in name for name in selections):
                    raise ValueError(
                        "Use inline LoRA strengths or lora_strengths, not both."
                    )
                selections = [
                    f"{name}={helper['strength'](value)}"
                    for name, value in zip(selections, lora_strengths)
                ]
            use_defaults = self.valves.enable_default_loras and (
                checkpoint == base_checkpoint
                or self.valves.apply_defaults_to_alternate_checkpoints
            )
            selected = helper["resolve"](
                LORA_WORKFLOW,
                self.valves.default_loras,
                use_defaults,
                lora_mode,
                selections,
                default_selection=self.valves.selected_default_loras,
            )
            if any(
                entry["filename"].replace(chr(92), "/").rsplit("/", 1)[-1].casefold()
                == turbo_lora["lora_name"]
                .replace(chr(92), "/")
                .rsplit("/", 1)[-1]
                .casefold()
                for entry in selected
            ):
                raise ValueError(
                    "Use the turbo setting for the Ref2VA Turbo LoRA, not creative selections."
                )
            chain = [(entry["filename"], entry["strength"]) for entry in selected]
            if turbo:
                chain.insert(0, (turbo_lora["lora_name"], turbo_lora["strength_model"]))
            model = ["127", 0]
            for name, strength in chain:
                node = self._add(
                    wf,
                    "LoraLoaderModelOnly",
                    {"lora_name": name, "strength_model": strength, "model": model},
                    "Reference video LoRA",
                )
                model = [node, 0]
            # Apply optimization patches after the complete dynamic LoRA chain.
            if self.valves.enable_h3_memory_optimization:
                node = self._add(
                    wf,
                    "H3MemoryOptimization",
                    {
                        "model": model,
                        "fused_qkv": "auto",
                        "mlp_memory": self.valves.h3_mlp_memory,
                        "chunk_rows": self.valves.h3_chunk_rows,
                        "preserve_precision": True,
                        "precision_mode": self.valves.h3_precision_mode,
                        "qkv_streaming_mode": self.valves.h3_qkv_streaming_mode,
                        "embedding_memory_mode": "Auto",
                        "kitchen_v_memory_mode": self.valves.h3_attention_memory_mode,
                    },
                    "H3 Memory Optimization",
                )
                model = [node, 0]
            if self.valves.enable_h3_sparse_attention:
                node = self._add(
                    wf,
                    "H3SparseAttention",
                    {
                        "model": model,
                        "video_budget": self.valves.h3_video_attention_budget,
                        "denser_early_late_steps": self.valves.h3_denser_early_ramp,
                    },
                    "H3 Sparse Attention",
                )
                model = [node, 0]
            wf["124"]["inputs"].update(model=model, steps=actual_steps)
            wf["126"]["inputs"]["model"] = model
            # Remove only disconnected control/placeholder nodes from this request copy.
            for node in (
                "115",
                "131",
                "132",
                "137",
                "141",
                "142",
                "143",
                "144",
                "145",
                "146",
                "147",
                "148",
            ):
                wf.pop(node, None)
            if not generated_audio:
                wf["130"]["inputs"].pop("audio", None)
            wf["92"]["inputs"].update(
                {"format": "mp4", "format.codec": "h264", "codec": "h264"}
            )
            settings = {
                "checkpoint": checkpoint,
                "width": width,
                "height": height,
                "megapixels_requested": megapixels,
                "duration_requested": duration,
                "frames": frames,
                "fps": 24,
                "nominal_duration_seconds": frames / 24,
                "steps": actual_steps,
                "turbo": turbo,
                "loras": chain,
                "creative_loras": selected,
                "lora_mode": lora_mode,
                "creative_defaults_eligible": use_defaults,
                "turbo_lora": (
                    {
                        "filename": turbo_lora["lora_name"],
                        "strength": turbo_lora["strength_model"],
                    }
                    if turbo
                    else None
                ),
                "seed": actual_seed,
                "sampler": sampler,
                "scheduler": scheduler,
                "ref_image_size": ref_image_size,
                "generated_audio": generated_audio,
                "h3_optimizations": {
                    "memory": self.valves.enable_h3_memory_optimization,
                    "mlp_memory": self.valves.h3_mlp_memory,
                    "chunk_rows": self.valves.h3_chunk_rows,
                    "precision": self.valves.h3_precision_mode,
                    "qkv_streaming": self.valves.h3_qkv_streaming_mode,
                    "attention_memory": self.valves.h3_attention_memory_mode,
                    "sparse": self.valves.enable_h3_sparse_attention,
                    "video_budget": self.valves.h3_video_attention_budget,
                    "denser_early_ramp": self.valves.h3_denser_early_ramp,
                },
                "reference_tags": {},
            }
            await __event_emitter__(
                {
                    "type": "status",
                    "data": {
                        "description": f"Generating H3 Ref2VA ({width} x {height}, {frames} frames, {actual_steps} steps)...",
                        "done": False,
                    },
                }
            )
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=self._http_timeout)
            ) as session:
                image_index = video_index = audio_index = 0
                tags = settings["reference_tags"]
                for ref, kind, resolved in visual:
                    filename = await self._stage(session, resolved)
                    if kind == "image":
                        node = self._add(
                            wf, "LoadImage", {"image": filename}, "Reference image"
                        )
                        cond[f"ref_images.ref_image_{image_index}"] = [node, 0]
                        image_index += 1
                        tags[f"<Picture {image_index}>"] = ref
                    else:
                        node = self._add(
                            wf,
                            "VHS_LoadVideoFFmpeg",
                            {
                                "video": filename,
                                "force_rate": 24,
                                "custom_width": 0,
                                "custom_height": 0,
                                "frame_load_cap": 0,
                                "start_time": 0.0,
                                "format": "None",
                            },
                            "Reference video at 24 fps",
                        )
                        cond[f"ref_videos.ref_video_{video_index}"] = [node, 0]
                        if video_index + 1 in selected_audio:
                            if not any(
                                s.get("codec_type") == "audio"
                                for s in video_info[resolved[1]]
                            ):
                                raise ValueError(
                                    f"Selected reference has no audio track: {ref}"
                                )
                            cond[f"ref_video_audios.ref_video_audio_{video_index}"] = [
                                node,
                                2,
                            ]
                            audio_index += 1
                            tags[f"<Audio {audio_index}>"] = ref + " (soundtrack)"
                        video_index += 1
                        tags[f"<Video {video_index}>"] = ref
                for i, (ref, resolved) in enumerate(audio):
                    filename = await self._stage(session, resolved)
                    node = self._add(
                        wf,
                        "LoadAudio",
                        {"audio": filename},
                        "Standalone reference audio",
                    )
                    cond[f"ref_audios.ref_audio_{i}"] = [node, 0]
                    audio_index += 1
                    tags[f"<Audio {audio_index}>"] = ref
                payload = {
                    "workflow": wf,
                    "wait_for_result": True,
                    "timeout": self._execution_timeout,
                }
                # Progress is optional; a missing/broken helper never prevents the original POST.
                try:
                    progress_execute = run_path(
                        r"C:\HavenExample\Haven-v2\build\helpers\haven_progress.py"
                    )["execute"]
                except Exception:
                    progress_execute = None
                if progress_execute is None:
                    async with session.post(
                        self._endpoint + "/execute", json=payload
                    ) as response:
                        if response.status >= 400:
                            raise RuntimeError(
                                f"Execution HTTP {response.status}: {await response.text()}"
                            )
                        result = await response.json()
                else:
                    result = await progress_execute(
                        session,
                        self._endpoint + "/execute",
                        payload,
                        __event_emitter__,
                        "H3 Ref2VA",
                    )
            if result.get("status") != "completed":
                raise RuntimeError(str(result))
            attachments = []
            root = (self._output / "Haven").resolve()
            for url in dict.fromkeys(result.get("images_by_var", {}).get("video", [])):
                query = parse_qs(urlparse(url).query)
                filename = query.get("filename", [""])[0]
                if Path(filename).suffix.lower() != ".mp4":
                    continue
                if query.get("type", [""])[0] != "output":
                    raise RuntimeError("Unexpected output type.")
                path = (
                    self._output / query.get("subfolder", [""])[0] / filename
                ).resolve()
                if not path.is_relative_to(root):
                    raise RuntimeError("Unexpected output location.")
                saved_files.append(path.relative_to(self._output).as_posix())
                _, attachment = await upload_image(
                    __request__,
                    path.read_bytes(),
                    "video/mp4",
                    metadata,
                    user,
                    name=path.stem,
                )
                attachments.append(
                    {**attachment, "type": "video", "url": str(attachment["url"])}
                )
            if not attachments:
                raise RuntimeError(
                    "No MP4 returned under the registered video output marker."
                )

            db_files = await Chats.add_message_files_by_id_and_message_id(
                metadata["chat_id"],
                metadata["message_id"],
                attachments,
            )

            await __event_emitter__(
                {
                    "type": "chat:message:files",
                    "data": {
                        "files": db_files if db_files is not None else attachments
                    },
                }
            )
            await __event_emitter__(
                {
                    "type": "status",
                    "data": {
                        "description": "H3 Ref2VA generation complete",
                        "done": True,
                    },
                }
            )
            return {
                "status": "completed",
                "workflow": "haven-h3-ref2va",
                "settings": settings,
                "prompt_id": result.get("prompt_id"),
                "saved_files": saved_files,
                "videos": attachments,
                "message": "Video generated and already displayed and saved in the conversation. Do not display it again. Visual inspection is separate. Respond naturally or continue the requested task.",
            }
        except Exception as error:
            await __event_emitter__(
                {
                    "type": "status",
                    "data": {"description": "H3 Ref2VA tool failed", "done": True},
                }
            )
            return {
                "error": str(error),
                "settings": settings,
                "prompt_id": result.get("prompt_id"),
                "saved_files": saved_files,
                "generation_status": result.get("status", "not confirmed"),
                "message": "Report the failure. Do not blindly resubmit uncertain execution; a disconnect or timeout does not prove the job stopped. Deliberate refinement after a successful run remains available.",
            }
