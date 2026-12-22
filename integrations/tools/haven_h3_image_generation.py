"""
title: Haven - H3 Image Generation
author: Haven
description: Generate images using the local MiniMax H3 workflow and optional registered LoRAs.
version: 0.2.1
required_open_webui_version: 0.13.5
"""

import json
import secrets
from pathlib import Path
from runpy import run_path
from urllib.parse import urlparse, parse_qs

import aiohttp
from pydantic import BaseModel, Field
from open_webui.models.users import UserModel
from open_webui.routers.images import upload_image


class Tools:
    class Valves(BaseModel):
        enable_default_loras: bool = Field(
            True, description="Automatically apply the default LoRAs."
        )
        selected_default_loras: list[str] = Field(
            default_factory=list,
            title="Default LoRAs",
            description="Select registered LoRAs to apply automatically.",
            json_schema_extra={
                "input": {"type": "multiselect", "options": "get_lora_options"}
            },
        )
        default_loras: str = Field(
            "",
            title="Default LoRA strength overrides",
            description="Optional name=strength entries separated by newlines or semicolons. Only affects selected defaults. Blank uses registry strengths.",
        )
        default_megapixels: float = Field(
            1.0, description="Native generation megapixels."
        )
        steps: int = Field(6, description="Sampling steps.")
        cfg: float = Field(1.0, description="Sampler CFG.")
        sampler: str = Field("euler", description="ComfyUI sampler name.")
        scheduler: str = Field("simple", description="ComfyUI scheduler name.")
        execution_timeout: int = Field(
            900, description="REST execution timeout in seconds."
        )
        http_timeout: int = Field(
            1200, description="HTTP timeout in seconds; keep above execution timeout."
        )

        @classmethod
        def get_lora_options(cls) -> list[dict]:
            h = run_path(r"C:\HavenExample\Haven-v2\build\helpers\haven_lora.py")
            return h["valve_options"]("h3_image_generation")

    def __init__(self):
        self.valves = self.Valves()
        self._workflow = Path(
            r"C:\HavenExample\Haven-v2\build\comfy\api_workflows\haven-h3-txt2img.json"
        )

    async def generate_h3_image(
        self,
        prompt: str,
        megapixels: float = 0.0,
        seed: int = -1,
        lora_mode: str = "default",
        loras: list[str] = [],
        __request__=None,
        __user__: dict = None,
        __metadata__: dict = None,
        __event_emitter__=None,
    ) -> dict:
        """Generate a new image using MiniMax H3 Image.
        Use this tool when the user requests H3 specifically. Consult
        haven-h3-image-prompting before constructing generation prompts.
        Preserve exact wording when the user explicitly requests an unmodified prompt.
        :param prompt: Detailed natural-language description of the desired image.
        :param megapixels: Native generation megapixels; omit or use 0 to use tool default (initially 1 MP).
        :param seed: -1 for normal random generation; specify a seed for repeatability.
        :param lora_mode: default merges requested LoRAs with configured defaults; none disables all; only uses requested LoRAs alone. Do not override defaults unless requested.
        :param loras: Registered names or filenames, optionally name=strength. Use list_loras when selecting a specific unknown LoRA; not needed for ordinary requests.
        :return: Generation result and saved image information.
        """
        endpoint = "http://127.0.0.1:8090/upstream/comfyui_auto/rest/v1/execute"
        root = Path(r"C:\HavenExample\Haven-v2-Private\Output\Haven").resolve()
        metadata = {
            key: (__metadata__ or {}).get(key)
            for key in ("chat_id", "message_id", "session_id")
        }
        if not metadata["chat_id"] or not __event_emitter__:
            return {"error": "Use this tool in a saved chat."}
        try:
            user = UserModel.model_validate(__user__)
            v = self.valves
            h = run_path(r"C:\HavenExample\Haven-v2\build\helpers\haven_lora.py")
            selected = h["resolve"](
                "h3_image_generation",
                v.default_loras,
                v.enable_default_loras,
                lora_mode,
                loras,
                default_selection=v.selected_default_loras,
            )
            mp = h["positive_mp"](
                v.default_megapixels if megapixels == 0 else megapixels
            )
            actual_seed = None
            # Submit the saved graph inline and let REST apply its prompt marker.
            if (
                not selected
                and seed == -1
                and mp == 1.0
                and (v.steps, v.cfg, v.sampler, v.scheduler)
                == (6, 1.0, "euler", "simple")
            ):
                payload = {
                    "workflow": json.loads(self._workflow.read_text(encoding="utf-8-sig")),
                    "params": {"prompt": prompt},
                    "megapixels": mp,
                }
            else:
                graph = json.loads(self._workflow.read_text(encoding="utf-8-sig"))
                graph["23:24"]["inputs"]["value"] = prompt
                graph["14"]["inputs"]["megapixels"] = mp
                graph["23:22"]["inputs"]["switch"] = False
                actual_seed = secrets.randbits(64) if seed == -1 else seed
                graph["23:7"]["inputs"].update(
                    seed=actual_seed,
                    steps=v.steps,
                    cfg=v.cfg,
                    sampler_name=v.sampler,
                    scheduler=v.scheduler,
                )
                h["inject"](graph, selected, "23:1", "23:7")
                payload = {"workflow": graph}
            payload.update(wait_for_result=True, timeout=v.execution_timeout)
            await __event_emitter__(
                {
                    "type": "status",
                    "data": {
                        "description": "Generating image with H3...",
                        "done": False,
                    },
                }
            )
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=v.http_timeout)
            ) as session:
                await h["validate_loader"](session, selected)
                async with session.post(endpoint, json=payload) as response:
                    if response.status >= 400:
                        raise RuntimeError(
                            f"Execution HTTP {response.status}: {await response.text()}"
                        )
                    result = await response.json()
            if result.get("status") != "completed":
                raise RuntimeError(str(result))
            urls = result.get("images_by_var", {}).get("image", [])
            if not urls:
                raise RuntimeError("No generated images returned.")
            attachments = []
            for url in urls:
                query = parse_qs(urlparse(url).query)
                if query.get("type", [""])[0] != "output":
                    raise RuntimeError("Unexpected output type.")
                filename = query["filename"][0]
                subfolder = query.get("subfolder", [""])[0]
                path = (root.parent / subfolder / filename).resolve()
                if not path.is_relative_to(root):
                    raise RuntimeError("Unexpected output location.")
                if path.suffix.lower() != ".png":
                    raise RuntimeError("Expected a PNG image.")
                _, image = await upload_image(
                    __request__,
                    path.read_bytes(),
                    "image/png",
                    metadata,
                    user,
                    name=path.stem,
                )
                attachments.append({**image, "type": "image", "url": str(image["url"])})
            await __event_emitter__({"type": "files", "data": {"files": attachments}})
            await __event_emitter__(
                {
                    "type": "status",
                    "data": {
                        "description": "H3 image generation complete",
                        "done": True,
                    },
                }
            )
            return {
                "status": "completed",
                "workflow": "haven-h3-txt2img",
                "prompt": prompt,
                "requested_megapixels": mp,
                "seed": actual_seed,
                "loras": selected,
                "prompt_id": result.get("prompt_id"),
                "images": attachments,
                "message": "Image generation succeeded. The image is already displayed and saved in the conversation. Do not call display_file or display the image again. Respond naturally to the user. LoRA entries report submitted graph settings, not verified weight coverage.",
            }
        except Exception as error:
            await __event_emitter__(
                {
                    "type": "status",
                    "data": {"description": "H3 image tool failed", "done": True},
                }
            )
            return {
                "error": str(error),
                "message": "Do not automatically retry. Report the error to the user.",
            }
