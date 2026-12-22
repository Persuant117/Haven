"""
title: Haven - Wan Video Generation
author: Haven
description: Animate existing images with the local Wan 2.2 workflow and attach playable videos.
version: 0.1.0
required_open_webui_version: 0.13.5
"""

import json
import math
from typing import Optional
import secrets
from pathlib import Path
from urllib.parse import urlparse, parse_qs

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
            r"C:\HavenExample\Haven-v2\build\comfy"
            r"\api_workflows\haven-wan-img2video.json"
        )
        self._endpoint = "http://127.0.0.1:8090/upstream/" "comfyui_auto/rest/v1"
        self._execution_timeout = 1800
        self._http_timeout = 2160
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

    @staticmethod
    def _dimensions(path, width, height, baseline_width, baseline_height):
        if width < 0 or height < 0:
            raise ValueError(
                "Dimensions must be positive, or zero for automatic sizing."
            )
        with Image.open(path) as image:
            sw, sh = image.size
            if image.getexif().get(274) in (5, 6, 7, 8):
                sw, sh = sh, sw
        if width == 0 and height == 0:
            scale = math.sqrt(baseline_width * baseline_height / (sw * sh))
            width, height = sw * scale, sh * scale
        elif width == 0:
            width = height * sw / sh
        elif height == 0:
            height = width * sh / sw
        return tuple(max(16, int(x / 16 + 0.5) * 16) for x in (width, height))

    async def generate_wan_video(
        self,
        reference: str,
        prompt: str,
        negative_prompt: Optional[str] = None,
        width: int = 0,
        height: int = 0,
        frames: int = 81,
        fps: float = 16,
        steps: int = 6,
        split_step: int = 4,
        high_cfg: float = 1.0,
        low_cfg: float = 1.0,
        seed: int = -1,
        crf: int = 23,
        __request__=None,
        __user__: dict = None,
        __metadata__: dict = None,
        __event_emitter__=None,
    ) -> dict:
        """
        Animate an existing image using Wan 2.2 Remix image-to-video.
        Describe motion, subject actions, scene changes and camera movement
        in natural language. Rewrite the prompt when refining a result.
        Generate another video when requested; this tool does not inspect video.

        :param reference: One image: conversation:<file_id>, input:<relative filename>, or output:<relative filename>. Use image inspection/discovery tools if needed.
        :param prompt: Natural-language description of motion and camera behavior.
        :param negative_prompt: Omit or use null to retain the workflow default; use an empty string to clear it.
        :param width: Output width; zero means automatic aspect-aware sizing. Aligned to multiples of 16.
        :param height: Output height; zero means automatic aspect-aware sizing. Aligned to multiples of 16.
        :param frames: Requested frame count, default 81; adjusted down to 4n+1.
        :param fps: Playback frames per second, default 16.
        :param steps: Total sampling steps, default 6.
        :param split_step: High-to-low noise stage transition, default 4.
        :param high_cfg: High-noise CFG, default 1.
        :param low_cfg: Low-noise CFG, default 1.
        :param seed: -1 generates a random seed; use a nonnegative explicit seed for repeatable experiments.
        :param crf: H.264 encoding quality; default 23, lower means higher encoding quality.
        :return: Saved video attachment, source, and actual generation settings.
        """
        metadata = {
            key: (__metadata__ or {}).get(key)
            for key in ("chat_id", "message_id", "session_id")
        }
        if not metadata["chat_id"] or not __event_emitter__:
            return {"error": "Use this tool in a saved chat."}
        saved_files = []
        result = {}
        settings = {}
        try:
            user = UserModel.model_validate(__user__)
            source, separator, image = reference.partition(":")
            source = source.lower()
            if not separator or not image:
                raise ValueError(
                    "Use conversation:<file_id>, input:<filename>, or output:<filename>."
                )
            path, name, mime = await self._resolve_image(
                source, image, metadata, __user__
            )
            workflow = json.loads(self._workflow.read_text(encoding="utf-8-sig"))
            if frames < 1 or fps <= 0:
                raise ValueError("Frame count and playback FPS must be positive.")
            if seed < -1 or seed > 2**50:
                raise ValueError(
                    "Use -1 for random or a seed from 0 through 1125899906842624 (rgthree node range)."
                )
            actual_seed = secrets.randbelow(2**50) + 1 if seed == -1 else seed
            actual_frames = ((frames - 1) // 4) * 4 + 1
            actual_width, actual_height = self._dimensions(
                path,
                width,
                height,
                workflow["131"]["inputs"]["value"],
                workflow["130"]["inputs"]["value"],
            )
            workflow["6"]["inputs"]["text"] = prompt
            if negative_prompt is not None:
                workflow["7"]["inputs"]["text"] = negative_prompt
            workflow["131"]["inputs"]["value"] = actual_width
            workflow["130"]["inputs"]["value"] = actual_height
            workflow["132"]["inputs"]["value"] = actual_frames
            workflow["67"]["inputs"]["value"] = split_step
            workflow["68"]["inputs"]["value"] = steps
            workflow["105"]["inputs"]["seed"] = actual_seed
            workflow["57"]["inputs"]["cfg"] = high_cfg
            workflow["58"]["inputs"]["cfg"] = low_cfg
            workflow["226"]["inputs"]["frame_rate"] = fps
            workflow["226"]["inputs"]["crf"] = crf
            settings = {
                "reference": reference,
                "prompt": prompt,
                "negative_prompt": workflow["7"]["inputs"]["text"],
                "requested_width": width,
                "requested_height": height,
                "width": actual_width,
                "height": actual_height,
                "requested_frames": frames,
                "frames": actual_frames,
                "fps": fps,
                "nominal_duration_seconds": actual_frames / fps,
                "steps": steps,
                "split_step": split_step,
                "high_cfg": high_cfg,
                "low_cfg": low_cfg,
                "seed": actual_seed,
                "crf": crf,
            }
            await __event_emitter__(
                {
                    "type": "status",
                    "data": {
                        "description": f"Generating Wan video ({actual_width} x {actual_height}, {actual_frames} frames at {fps:g} FPS)...",
                        "done": False,
                    },
                }
            )
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=self._http_timeout)
            ) as session:
                if source == "input":
                    input_name = path.relative_to(self._input).as_posix()
                else:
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
                            uploaded = await response.json()
                    input_name = uploaded["files"][0]["name"]
                workflow["282"]["inputs"]["image"] = input_name
                payload = {
                    "workflow": workflow,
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
            urls = result.get("images_by_var", {}).get("video", [])
            root = (self._output / "Haven").resolve()
            attachments = []
            for url in dict.fromkeys(urls):
                query = parse_qs(urlparse(url).query)
                filename = query.get("filename", [""])[0]
                if Path(filename).suffix.lower() != ".mp4":
                    continue  # VHS can also report a PNG metadata/preview image.
                if query.get("type", [""])[0] != "output":
                    raise RuntimeError("Unexpected video output type.")
                subfolder = query.get("subfolder", [""])[0]
                output_path = (self._output / subfolder / filename).resolve()
                if not output_path.is_relative_to(root):
                    raise RuntimeError("Unexpected output location.")
                saved_files.append(output_path.relative_to(self._output).as_posix())
                _, attachment = await upload_image(
                    __request__,
                    output_path.read_bytes(),
                    "video/mp4",
                    metadata,
                    user,
                    name=output_path.stem,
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
                        "description": "Wan video generation complete",
                        "done": True,
                    },
                }
            )
            return {
                "status": "completed",
                "workflow": "haven-wan-img2video",
                "settings": settings,
                "prompt_id": result.get("prompt_id"),
                "saved_files": saved_files,
                "videos": attachments,
                "message": "Video generated and attached to the conversation. Do not display it again. Actual visual inspection is separate. Respond naturally or continue the requested task.",
            }
        except Exception as error:
            await __event_emitter__(
                {
                    "type": "status",
                    "data": {"description": "Wan video tool failed", "done": True},
                }
            )
            return {
                "error": str(error),
                "settings": settings,
                "prompt_id": result.get("prompt_id"),
                "saved_files": saved_files,
                "generation_status": result.get("status", "not confirmed"),
                "message": "Report the error. Do not blindly resubmit an uncertain execution; timeout or disconnect does not prove generation stopped. Deliberate refinement after successful generation remains available.",
            }
