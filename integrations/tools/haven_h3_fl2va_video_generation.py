"""
title: Haven - H3 FL2VA Video Generation
author: Haven
description: Generate audio-video with MiniMax H3 FL2VA and optional first and last images.
version: 0.2.1
required_open_webui_version: 0.13.5
"""

import json
import math
import mimetypes
import secrets
from pathlib import Path
from runpy import run_path
from typing import Optional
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
LORA_WORKFLOW = "h3_fl2va"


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
            description="Choose a candidate from local diffusion model folders. Inventory does not establish FL2VA compatibility or ComfyUI registration.",
            json_schema_extra={
                "input": {"type": "select", "options": "get_checkpoint_options"}
            },
        )
        default_steps: int = Field(
            default=0,
            title="Default Sampling Steps",
            description="0 = automatic workflow steps (20 standard / 8 Turbo). Other values are explicit step overrides.",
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
            description="Select registered FL2VA creative LoRAs to apply automatically.",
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
            description="Off limits automatic creative LoRAs to the workflow base checkpoint. Explicit registered selections still work.",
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
            r"C:\HavenExample\Haven-v2\build\comfy\api_workflows\haven-h3-fl2va.json"
        )
        self._endpoint = "http://127.0.0.1:8090/upstream/comfyui_auto/rest/v1"
        self._execution_timeout = 3600
        self._http_timeout = 3960
        self._images = {".png", ".jpg", ".jpeg", ".webp"}

    def list_fl2va_model_files(self, search: str = "") -> dict:
        """List local diffusion checkpoints and LoRA filenames in Haven's known model directories. These are candidates, not a compatibility test.

        :param search: Optional case-insensitive filename search; empty lists all.
        """
        result = _model_inventory(search)
        return {
            **{k: sorted(set(v)) for k, v in result.items()},
            "message": "Disk inventory only. UNETLoader compatibility and actual ComfyUI registration are not guaranteed. Use FL2VA-compatible checkpoints. Ref2VA-only and GGUF models may require a different graph/loader.",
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
    def _add(wf, class_type, inputs, title):
        node = str(max(int(k) for k in wf if k.isdecimal()) + 1)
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

    async def generate_h3_fl2va(
        self,
        prompt: str,
        first_frame: Optional[str] = None,
        last_frame: Optional[str] = None,
        aspect_ratio: str = "auto",
        megapixels: float = 0.4,
        duration: float = 5.0,
        checkpoint: Optional[str] = None,
        turbo: Optional[bool] = None,
        turbo_strength: float = 1.0,
        steps: Optional[int] = None,
        loras: Optional[list[str]] = None,
        lora_strengths: Optional[list[float]] = None,
        lora_mode: str = "default",
        seed: int = -1,
        sampler: Optional[str] = None,
        scheduler: Optional[str] = None,
        generated_audio: bool = True,
        __request__=None,
        __user__: dict = None,
        __metadata__: dict = None,
        __event_emitter__=None,
    ) -> dict:
        """Generate audio-video with H3 FL2VA. Prefer this for text-only H3 generation or animating the supplied starting composition, especially with optional ending-frame control. Prefer Ref2VA for appearance, scene, motion or audio references that need not be exact keyframes. Wan is another starting-image animation option. Follow the user's requested compatible workflow/model. These are preferences, not restrictions. Native latent anchors are not guaranteed pixel-identical frames.

        :param prompt: Natural-language action, scene, camera, dialogue and sound. Both frame inputs are optional; no reference tags required.
        :param first_frame: Optional starting image: conversation:<file_id>, input:<filename>, or output:<filename>. PNG/JPEG/WebP. Use Media Inspection to discover IDs if necessary.
        :param last_frame: Optional ending image, same source syntax. May be supplied independently or with first_frame.
        :param aspect_ratio: auto matches first image, otherwise last image, otherwise 16:9; or explicit W:H. Mismatched first frame may stretch; last frame may crop.
        :param megapixels: Target area in units of 1024*1024 pixels; default 0.4. Dimensions aligned to 32.
        :param duration: Requested seconds; frames rounded up to native 17n+5 at 24 FPS.
        :param checkpoint: Compatible FL2VA UNETLoader filename. Omit to use the configured Valve; __workflow__ selects the native workflow checkpoint. Other checkpoints may need different sampling settings. Disk inventory is not proof of compatibility.
        :param turbo: Apply external 8-step Turbo LoRA; omit to use Valve. Explicit false disables it. Do not stack on baked Turbo unless intentionally requested.
        :param turbo_strength: Strength of registered turbo LoRA when enabled; default 1.0.
        :param steps: Explicit sampling steps; omit to use Valve (0 in Valve = automatic workflow steps, 20 standard / 8 Turbo).
        :param loras: Registered FL2VA creative LoRA names or filenames, optionally name=strength. Empty means no explicit selections.
        :param lora_strengths: Legacy parallel strengths for explicit selections only; do not combine with inline strengths.
        :param lora_mode: default merges enabled selected defaults and explicit selections; none disables creative LoRAs only; only uses explicit selections alone. Turbo is independent.
        :param seed: -1 random, otherwise explicit native seed.
        :param sampler: Native sampler name; omit to use the configured Valve.
        :param scheduler: Native scheduler name; omit to use the configured Valve.
        :param generated_audio: Include generated audio track, true by default. False omits it from output.
        :return: Actual settings and persistent playable video attachments.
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
            cond = wf["105:104"]["inputs"]
            anchors = {}
            for key, ref in (("first_frame", first_frame), ("last_frame", last_frame)):
                cond.pop(key, None)
                if ref is not None:
                    resolved = await self._resolve(ref, metadata, __user__)
                    if Path(resolved[2]).suffix.lower() not in self._images:
                        raise ValueError("Frame images must be PNG, JPEG or WebP.")
                    anchors[key] = resolved
            if aspect_ratio.lower() == "auto":
                ratio = 16 / 9
                if anchors:
                    with Image.open(next(iter(anchors.values()))[1]) as im:
                        w, h = im.size
                        if im.getexif().get(274) in (5, 6, 7, 8):
                            w, h = h, w
                        ratio = w / h
            else:
                w, h = map(float, aspect_ratio.split(":"))
                ratio = w / h
            width, height = self._dimensions(ratio, megapixels)
            if not math.isfinite(duration) or duration <= 0:
                raise ValueError("Duration must be positive and finite.")
            raw = max(5, round(duration * 24))
            frames = raw + (5 - raw % 17) % 17
            actual_seed = secrets.randbits(64) if seed == -1 else seed
            cond.update(prompt=prompt, width=width, height=height, length=frames)
            wf["105:15"]["inputs"]["noise_seed"] = actual_seed
            sampler = self.valves.default_sampler if sampler is None else sampler
            scheduler = (
                self.valves.default_scheduler if scheduler is None else scheduler
            )
            turbo = self.valves.default_turbo if turbo is None else turbo
            wf["105:17"]["inputs"]["sampler_name"] = sampler
            wf["105:9"]["inputs"]["scheduler"] = scheduler
            base_checkpoint = wf["105:6"]["inputs"]["unet_name"]
            checkpoint = checkpoint or self.valves.default_checkpoint
            if checkpoint in ("", WORKFLOW_CHECKPOINT):
                checkpoint = base_checkpoint
            wf["105:6"]["inputs"]["unet_name"] = checkpoint
            turbo_lora = wf["105:121"]["inputs"].copy()
            actual_steps = (
                steps if steps is not None else (self.valves.default_steps or None)
            )
            if actual_steps is None:
                actual_steps = wf["105:125" if turbo else "105:124"]["inputs"]["value"]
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
                    "Use the turbo setting for the FL2VA Turbo LoRA, not creative selections."
                )
            chain = [(entry["filename"], entry["strength"]) for entry in selected]
            if turbo:
                chain.insert(
                    0, (turbo_lora["lora_name"], helper["strength"](turbo_strength))
                )
            model = ["105:6", 0]
            for name, strength in chain:
                node = self._add(
                    wf,
                    "LoraLoaderModelOnly",
                    {"lora_name": name, "strength_model": strength, "model": model},
                    "FL2VA LoRA",
                )
                model = [node, 0]
            wf["105:9"]["inputs"].update(model=model, steps=actual_steps)
            wf["105:16"]["inputs"]["model"] = model
            # Remove only superseded controls and the placeholder from this request copy.
            for node in (
                "114",
                "115",
                "105:107",
                "105:111",
                "105:121",
                "105:122",
                "105:123",
                "105:124",
                "105:125",
                "105:126",
            ):
                wf.pop(node, None)
            if not generated_audio:
                wf["105:91"]["inputs"].pop("audio", None)
                wf.pop("105:23", None)
                wf.pop("105:24", None)
            wf["92"]["inputs"].update(
                {"format": "mp4", "format.codec": "h264", "codec": "h264"}
            )
            settings = {
                "checkpoint": checkpoint,
                "prompt": prompt,
                "first_frame": first_frame,
                "last_frame": last_frame,
                "aspect_ratio_requested": aspect_ratio,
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
                    {"filename": turbo_lora["lora_name"], "strength": chain[0][1]}
                    if turbo
                    else None
                ),
                "seed": actual_seed,
                "sampler": sampler,
                "scheduler": scheduler,
                "generated_audio": generated_audio,
            }
            await __event_emitter__(
                {
                    "type": "status",
                    "data": {
                        "description": f"Generating H3 FL2VA ({width} x {height}, {frames} frames, {actual_steps} steps)...",
                        "done": False,
                    },
                }
            )
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=self._http_timeout)
            ) as session:
                for key, resolved in anchors.items():
                    filename = await self._stage(session, resolved)
                    node = self._add(wf, "LoadImage", {"image": filename}, key)
                    cond[key] = [node, 0]
                payload = {
                    "workflow": wf,
                    "wait_for_result": True,
                    "timeout": self._execution_timeout,
                }
                async with session.post(
                    self._endpoint + "/execute", json=payload
                ) as response:
                    if response.status >= 400:
                        raise RuntimeError(
                            f"Execution HTTP {response.status}: {await response.text()}"
                        )
                    result = await response.json()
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
                        "description": "H3 FL2VA generation complete",
                        "done": True,
                    },
                }
            )
            return {
                "status": "completed",
                "workflow": "haven-h3-fl2va",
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
                    "data": {"description": "H3 FL2VA tool failed", "done": True},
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
