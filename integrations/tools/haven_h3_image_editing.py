"""
title: Haven - H3 Image Editing
author: Haven
description: Edit existing local or conversation images with MiniMax H3 and multiple ordered references.
version: 0.3.1
required_open_webui_version: 0.13.5
"""

import json
import secrets
from runpy import run_path
from pathlib import Path
from urllib.parse import urlparse, parse_qs

import aiohttp
from pydantic import BaseModel, Field

from open_webui.models.chats import Chats
from open_webui.models.chat_messages import ChatMessages
from open_webui.models.files import Files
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
        preserve_original_dimensions: bool = Field(
            True,
            description="By default preserve the primary reference's pixel dimensions.",
        )
        default_scaled_megapixels: float = Field(
            1.0,
            description="Native megapixels when scaled editing is requested without an explicit value.",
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
            return h["valve_options"]("h3_image_editing")

    def __init__(self):
        self.valves = self.Valves()
        self._input = Path(r"C:\HavenExample\Haven-v2-Private\Input").resolve()
        self._output = Path(r"C:\HavenExample\Haven-v2-Private\Output").resolve()
        self._workflow = Path(
            r"C:\HavenExample\Haven-v2\build\comfy"
            r"\api_workflows\haven-h3-img2img.json"
        )
        self._endpoint = "http://127.0.0.1:8090/upstream/" "comfyui_auto/rest/v1"
        self._formats = {
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".webp": "image/webp",
        }

    async def _resolve_image(self, source, image, metadata, user):
        if source in ("input", "output"):
            root = self._input if source == "input" else self._output
            path = (root / image).resolve()
            if not path.is_relative_to(root) or not path.is_file():
                raise ValueError("Image not found inside the selected folder.")
            mime = self._formats.get(path.suffix.lower())
            if not mime:
                raise ValueError("Unsupported source image format.")
            return path, path.name, mime

        if source != "conversation":
            raise ValueError("Source must be conversation, input, or output.")

        chat_id = metadata.get("chat_id")
        user_id = (user or {}).get("id")
        if not chat_id or not user_id:
            raise ValueError("No saved conversation available.")

        chat = await Chats.get_chat_by_id_and_user_id(chat_id, user_id)
        if not chat:
            raise ValueError("Conversation not available.")

        messages = (await ChatMessages.get_messages_map_by_chat_id(chat_id)) or {}
        if not messages:
            messages = (chat.chat or {}).get("history", {}).get("messages", {})

        for message_id, message in messages.items():
            links = await Chats.get_chat_files_by_chat_id_and_message_id(
                chat_id, message_id
            )
            ids = [link.file_id for link in links]
            ids.extend(
                attachment.get("id")
                for attachment in message.get("files") or []
                if isinstance(attachment, dict)
            )
            if image not in ids:
                continue

            file = await Files.get_file_by_id_and_user_id(image, user_id)
            if not file:
                continue
            mime = (file.meta or {}).get("content_type")
            if mime not in self._formats.values():
                raise ValueError("Unsupported conversation image format.")
            if not file.path or not Path(file.path).is_file():
                raise ValueError("Conversation image is not available on disk.")
            return Path(file.path), file.filename, mime

        raise ValueError(
            "Image is not an owned attachment in this conversation. "
            "Use list_conversation_images to find its file ID."
        )

    async def edit_h3_image(
        self,
        references: list[str],
        prompt: str,
        megapixels: float = 0.0,
        seed: int = -1,
        resolution_mode: str = "default",
        lora_mode: str = "default",
        loras: list[str] = [],
        __request__=None,
        __user__: dict = None,
        __metadata__: dict = None,
        __event_emitter__=None,
    ) -> dict:
        """
        Edit an existing image using MiniMax H3 with one or more
        ordered reference images.

        Consult haven-h3-edit-prompting before constructing editing prompts.
        For new images without references, use generate_h3_image instead.

        Use image inspection tools to discover source IDs or filenames
        when needed. Visual inspection is optional if the images are known.
        The first image defines the canvas aspect ratio and default dimensions; later images
        provide references. Images are numbered <Picture 1>, <Picture 2>,
        and so on, in list order.
        Describe the requested changes and what should remain unchanged.

        :param references: Ordered list of image identifiers. Each entry is
            conversation:<file_id>, input:<relative filename>, or
            output:<relative filename>. Obtain file IDs from
            list_conversation_images and filenames from list_images.
            Put the primary image first; source types may be mixed.
            Supply one entry for a single-image edit.
        :param prompt: Natural-language editing instruction. Use numbered
            picture references to distinguish images when appropriate.
        :param megapixels: Omit or use 0 for the tool's default sizing. An explicit positive value requests proportional native megapixel scaling.
        :param seed: Random seed by default (-1); specify a seed for repeatability.
        :param resolution_mode: default honors tool settings (initially original dimensions), original preserves source pixel dimensions, scaled uses requested megapixels or the default scaled value. Omit unless user requests a specific sizing mode.
        :param lora_mode: default merges requested LoRAs with configured defaults; none disables all; only uses requested LoRAs alone. Do not override defaults unless requested.
        :param loras: Registered names or filenames, optionally name=strength. Use list_loras when selecting an unknown specific LoRA; not needed for ordinary requests.
        :return: Saved edited image and execution information.
        """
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
                "h3_image_editing",
                v.default_loras,
                v.enable_default_loras,
                lora_mode,
                loras,
                default_selection=v.selected_default_loras,
            )
            if resolution_mode not in ("default", "original", "scaled"):
                raise ValueError(
                    "resolution_mode must be default, original, or scaled."
                )
            if megapixels != 0:
                h["positive_mp"](megapixels)
            if resolution_mode == "original" and megapixels != 0:
                raise ValueError(
                    "Original dimensions and explicit megapixels are conflicting sizing requests."
                )
            preserve = resolution_mode == "original" or (
                resolution_mode == "default"
                and megapixels == 0
                and v.preserve_original_dimensions
            )
            target_mp = (
                None
                if preserve
                else h["positive_mp"](
                    v.default_scaled_megapixels if megapixels == 0 else megapixels
                )
            )
            sizing = "original dimensions" if preserve else f"{target_mp:g} MP"
            if not references:
                raise ValueError("Supply at least one reference image.")

            resolved = []
            for reference in references:
                source, separator, image = reference.partition(":")
                source = source.lower()
                if not separator or not image:
                    raise ValueError(
                        "Use conversation:<file_id>, input:<filename>, "
                        "or output:<filename> for each reference."
                    )
                path, name, mime = await self._resolve_image(
                    source, image, metadata, __user__
                )
                resolved.append((source, path, name, mime))

            workflow = json.loads(self._workflow.read_text(encoding="utf-8-sig"))
            # This tool extends the single-reference base graph. Do not
            # silently include stale references from a different export.
            conditioning = workflow["32"]["inputs"]
            connected = {key for key in conditioning if key.startswith("images.")}
            if connected != {"images.image_1"}:
                raise ValueError(
                    "Use the registered single-reference haven-h3-img2img.json "
                    "as the base workflow."
                )
            actual_seed = secrets.randbits(64) if seed == -1 else seed

            workflow["43"]["inputs"]["value"] = prompt
            workflow["61"]["inputs"]["value"] = False
            workflow["38"]["inputs"].update(
                seed=actual_seed,
                steps=v.steps,
                cfg=v.cfg,
                sampler_name=v.sampler,
                scheduler=v.scheduler,
            )
            if preserve:
                h["restore_dimensions"](workflow)
            else:
                workflow["56"]["inputs"]["resize_type.megapixels"] = target_mp
            h["inject"](workflow, selected, "29", "38")

            await __event_emitter__(
                {
                    "type": "status",
                    "data": {
                        "description": (
                            f"Editing with H3 ({sizing}, "
                            f"{len(resolved)} reference(s))..."
                        ),
                        "done": False,
                    },
                }
            )

            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=v.http_timeout)
            ) as session:
                await h["validate_loader"](session, selected)
                input_names = []
                for source, path, name, mime in resolved:
                    if source == "input":
                        input_name = path.relative_to(self._input).as_posix()
                    else:
                        # Native REST upload retains a uniquely named copy
                        # in ComfyUI's configured input/tmp folder.
                        with path.open("rb") as handle:
                            form = aiohttp.FormData()
                            form.add_field(
                                "file", handle, filename=name, content_type=mime
                            )
                            async with session.post(
                                self._endpoint + "/upload", data=form
                            ) as response:
                                if response.status >= 400:
                                    raise RuntimeError(
                                        f"Upload HTTP {response.status}: "
                                        f"{await response.text()}"
                                    )
                                uploaded = await response.json()
                        input_name = uploaded["files"][0]["name"]
                    input_names.append(input_name)

                # Preserve the original primary image resize chain. Extra
                # references connect directly, as in the tested API export.
                workflow["45"]["inputs"]["image"] = input_names[0]
                next_id = max(map(int, workflow.keys())) + 1
                for index, filename in enumerate(input_names[1:], start=2):
                    node_id = str(next_id)
                    next_id += 1
                    workflow[node_id] = {
                        "class_type": "LoadImage",
                        "inputs": {"image": filename},
                        "_meta": {"title": f"Reference {index}"},
                    }
                    conditioning[f"images.image_{index}"] = [node_id, 0]

                payload = {
                    "workflow": workflow,
                    "wait_for_result": True,
                    "timeout": v.execution_timeout,
                }
                async with session.post(
                    self._endpoint + "/execute", json=payload
                ) as response:
                    if response.status >= 400:
                        raise RuntimeError(
                            f"Execution HTTP {response.status}: "
                            f"{await response.text()}"
                        )
                    result = await response.json()

            if result.get("status") != "completed":
                raise RuntimeError(str(result))

            urls = result.get("images_by_var", {}).get("image", [])
            if not urls:
                raise RuntimeError("No edited images returned.")

            root = (self._output / "Haven").resolve()
            attachments = []
            saved_files = []
            seen_output_paths = set()

            for url in urls:
                query = parse_qs(urlparse(url).query)
                if query.get("type", [""])[0] != "output":
                    raise RuntimeError("Unexpected output type.")

                filename = query["filename"][0]
                subfolder = query.get("subfolder", [""])[0]
                output_path = (self._output / subfolder / filename).resolve()

                if not output_path.is_relative_to(root):
                    raise RuntimeError("Unexpected output location.")
                if output_path.suffix.lower() != ".png":
                    raise RuntimeError("Expected a PNG output image.")

                # A result may expose the same output through multiple URLs.
                # Attach each physical output file only once per execution.
                if output_path in seen_output_paths:
                    continue
                seen_output_paths.add(output_path)

                _, attachment = await upload_image(
                    __request__,
                    output_path.read_bytes(),
                    "image/png",
                    metadata,
                    user,
                    name=output_path.stem,
                )
                attachments.append(
                    {
                        **attachment,
                        "type": "image",
                        "url": str(attachment["url"]),
                    }
                )
                saved_files.append(output_path.relative_to(self._output).as_posix())

            db_files = await Chats.add_message_files_by_id_and_message_id(
                metadata["chat_id"],
                metadata["message_id"],
                attachments,
            )

            # Open WebUI 0.13.5: this event updates the frontend without
            # persisting the files again. Do not use the "files" event
            # after explicitly saving the cumulative attachment list.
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
                        "description": "H3 image editing complete",
                        "done": True,
                    },
                }
            )
            return {
                "status": "completed",
                "workflow": "haven-h3-img2img",
                "references": references,
                "prompt": prompt,
                "megapixels": target_mp,
                "resolution_mode": "original" if preserve else "scaled",
                "loras": selected,
                "seed": actual_seed,
                "prompt_id": result.get("prompt_id"),
                "saved_files": saved_files,
                # The frontend already displays the attachments. Return
                # reference metadata, not display URLs, so the model does
                # not render another copy in its answer.
                "images": [
                    {
                        "id": item["id"],
                        "name": item.get("name"),
                        "content_type": item.get("content_type"),
                        "reference": f"conversation:{item['id']}",
                    }
                    for item in attachments
                ],
                "message": (
                    "Image editing succeeded. The image is already "
                    "displayed and saved in the conversation. "
                    "Do not call display_file, show_media, or include an inline "
                    "image or Markdown image link for these outputs. "
                    "Respond naturally to the user. LoRA entries report submitted "
                    "graph settings, not verified weight coverage."
                ),
            }

        except Exception as error:
            await __event_emitter__(
                {
                    "type": "status",
                    "data": {
                        "description": "H3 image editing failed",
                        "done": True,
                    },
                }
            )
            return {
                "error": str(error),
                "message": (
                    "Do not automatically retry. Report the error to the user. "
                    "A timeout or disconnect does not prove that generation stopped."
                ),
            }
