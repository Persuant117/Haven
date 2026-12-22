"""
title: Haven - Image Upscaling
author: Haven
description: Upscale an existing image locally using a selectable ComfyUI super-resolution model.
version: 0.1.0
required_open_webui_version: 0.13.5
"""

import json
import mimetypes
import time
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, urlparse

import aiohttp
from PIL import Image
from open_webui.models.chats import Chats
from open_webui.models.chat_messages import ChatMessages
from open_webui.models.files import Files
from open_webui.models.users import UserModel
from open_webui.routers.images import upload_image


class Tools:
    def __init__(self):
        self._input = Path(r"C:\HavenExample\Haven-v2-Private\Input").resolve()
        self._output = Path(r"C:\HavenExample\Haven-v2-Private\Output").resolve()
        self._workflow = Path(
            r"C:\HavenExample\Haven-v2\build\comfy\api_workflows\haven-image-upscale.json"
        )
        self._endpoint = "http://127.0.0.1:8090/upstream/comfyui_auto/rest/v1"
        # Reuse Haven's existing longer media execution/HTTP timeouts.
        self._execution_timeout = 3600
        self._http_timeout = 3960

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
                raise ValueError("Image not found in the selected folder.")
            return path, path.name, mimetypes.guess_type(path.name)[0]
        if source != "conversation":
            raise ValueError("Unknown reference source.")
        chat_id, user_id = metadata["chat_id"], user.id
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
                mime = (file.meta or {}).get("content_type") or mimetypes.guess_type(
                    file.filename
                )[0]
                return Path(file.path), file.filename, mime
        raise ValueError("Image is not an available owned attachment in this chat.")

    async def upscale_image(
        self,
        reference: str,
        model: Optional[str] = None,
        __request__=None,
        __user__: dict = None,
        __metadata__: dict = None,
        __event_emitter__=None,
    ) -> dict:
        """Upscale an existing image with a local super-resolution model. Preserve the original and return a separate image. Current installed models perform native 4x enlargement; use this for detail enhancement, not exact ground-truth recovery.

        :param reference: Exact image reference: conversation:<file_id>, input:<filename>, or output:<filename> (including relative subfolder). Resolve the user's intended image, not an arbitrary recent file.
        :param model: Exact installed upscale model filename. Omit for saved workflow default (RealESRGAN_x4plus.pth). Known alternatives: 4x-UltraSharp.pth, 4x-AnimeSharp.pth. Other compatible installed models may be used.
        :return: Persistent image attachment, saved output path, model, and actual input/output dimensions.
        """
        started = time.perf_counter()
        metadata = {
            key: (__metadata__ or {}).get(key)
            for key in ("chat_id", "message_id", "session_id")
        }
        if (
            not metadata["chat_id"]
            or not metadata["message_id"]
            or not __event_emitter__
        ):
            return {"error": "Use this tool in a saved chat."}
        result, saved_files, attachments = {}, [], []
        submitted = False
        try:
            user = UserModel.model_validate(__user__)
            path, name, mime = await self._resolve(reference, metadata, user)
            with Image.open(path) as im:
                input_width, input_height = im.size
                if im.getexif().get(274) in (5, 6, 7, 8):
                    input_width, input_height = input_height, input_width
                if getattr(im, "n_frames", 1) != 1:
                    raise ValueError(
                        "This workflow is for still images; use a video workflow for animation."
                    )
                mime = Image.MIME.get(im.format) or mime or "application/octet-stream"
            wf = json.loads(self._workflow.read_text(encoding="utf-8-sig"))
            for node, kind in {
                "1": "LoadImage",
                "2": "UpscaleModelLoader",
                "5": "ImageUpscaleWithModel",
                "6": "SaveImage",
            }.items():
                if wf[node]["class_type"] != kind:
                    raise ValueError(
                        f"Unexpected registered workflow node {node}; expected {kind}."
                    )
            selected_model = (
                model if model is not None else wf["2"]["inputs"]["model_name"]
            )
            await __event_emitter__(
                {
                    "type": "status",
                    "data": {
                        "description": f"Upscaling image with {selected_model}...",
                        "done": False,
                    },
                }
            )
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=self._http_timeout)
            ) as session:
                # Stage the exact source through the existing REST upload endpoint.
                # ComfyUI receives a copy; the original is never modified.
                with path.open("rb") as handle:
                    form = aiohttp.FormData()
                    form.add_field("file", handle, filename=name, content_type=mime)
                    async with session.post(
                        self._endpoint + "/upload", data=form
                    ) as response:
                        if response.status >= 400:
                            raise RuntimeError(
                                f"Upload HTTP {response.status}: {await response.text()}"
                            )
                        staged = (await response.json())["files"][0]["name"]
                wf["1"]["inputs"]["image"] = staged
                wf["2"]["inputs"]["model_name"] = selected_model
                payload = {
                    "workflow": wf,
                    "params": {"image": staged, "model": selected_model},
                    "wait_for_result": True,
                    "timeout": self._execution_timeout,
                }
                submitted = True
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
            root = (self._output / "Haven").resolve()
            outputs = []
            for url in dict.fromkeys(result.get("images_by_var", {}).get("image", [])):
                query = parse_qs(urlparse(url).query)
                if query.get("type", [""])[0] != "output":
                    raise RuntimeError("Unexpected output type.")
                out = (
                    self._output
                    / query.get("subfolder", [""])[0]
                    / query["filename"][0]
                ).resolve()
                if (
                    not out.is_relative_to(root)
                    or out.suffix.lower() != ".png"
                    or out == path.resolve()
                ):
                    raise RuntimeError(
                        "Unexpected output location, format, or source overwrite."
                    )
                saved_files.append(out.relative_to(self._output).as_posix())
                with Image.open(out) as im:
                    width, height = im.size
                _, attachment = await upload_image(
                    __request__,
                    out.read_bytes(),
                    "image/png",
                    metadata,
                    user,
                    name=out.stem,
                )
                attachments.append(
                    {**attachment, "type": "image", "url": str(attachment["url"])}
                )
                outputs.append(
                    {
                        "file": saved_files[-1],
                        "width": width,
                        "height": height,
                        "scale_x": width / input_width,
                        "scale_y": height / input_height,
                    }
                )
            if not attachments:
                raise RuntimeError(
                    "No PNG returned under the registered image output marker."
                )
            db_files = await Chats.add_message_files_by_id_and_message_id(
                metadata["chat_id"], metadata["message_id"], attachments
            )
            if db_files is None:
                raise RuntimeError(
                    "Image saved, but message attachment persistence could not be confirmed."
                )
            await __event_emitter__(
                {"type": "chat:message:files", "data": {"files": db_files}}
            )
            await __event_emitter__(
                {
                    "type": "status",
                    "data": {"description": "Image upscaling complete", "done": True},
                }
            )
            return {
                "status": "completed",
                "workflow": "haven-image-upscale",
                "source": reference,
                "model": selected_model,
                "input_width": input_width,
                "input_height": input_height,
                "outputs": outputs,
                "images": attachments,
                "prompt_id": result.get("prompt_id"),
                "total_seconds": round(time.perf_counter() - started, 3),
                "message": "Upscaled image is already displayed and saved. Do not display it again. Original image preserved. Report actual dimensions and selected model.",
            }
        except Exception as error:
            await __event_emitter__(
                {
                    "type": "status",
                    "data": {
                        "description": "Image upscaling tool failed",
                        "done": True,
                    },
                }
            )
            return {
                "error": str(error),
                "prompt_id": result.get("prompt_id"),
                "saved_files": saved_files,
                "images": attachments,
                "submission_attempted": submitted,
                "generation_status": result.get("status", "not confirmed"),
                "message": "Report the failure. If execution was attempted, check whether it completed before retrying.",
            }
