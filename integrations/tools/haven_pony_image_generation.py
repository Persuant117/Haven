"""
title: Haven - Pony Image Generation
author: Haven
description: Generate images using the local Pony ComfyUI workflow with optional generation controls and recorded settings.
version: 0.2.1
required_open_webui_version: 0.13.5
"""

import hashlib
import io
import json
import secrets
import time
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse, parse_qs

import aiohttp
from PIL import Image

from open_webui.models.users import UserModel
from open_webui.routers.images import upload_image
from open_webui.models.chats import Chats

WORKFLOW_NAME = "haven-pony-txt2img"
WORKFLOW_PATH = Path(
    r"C:\HavenExample\Haven-v2\build\comfy\api_workflows\haven-pony-txt2img.json"
)
OUTPUT_ROOT = Path(r"C:\HavenExample\Haven-v2-Private\Output\Haven")
ENDPOINT = "http://127.0.0.1:8090/upstream/comfyui_auto/rest/v1/execute"

# Explicit mapping to the currently registered workflow. Fail rather than
# silently patch a different node if the workflow is replaced.
FIELDS = {
    "prompt": ("6", "CLIPTextEncode", "text"),
    "negative_prompt": ("7", "CLIPTextEncode", "text"),
    "seed": ("3", "KSampler", "seed"),
    "steps": ("3", "KSampler", "steps"),
    "cfg": ("3", "KSampler", "cfg"),
    "sampler": ("3", "KSampler", "sampler_name"),
    "scheduler": ("3", "KSampler", "scheduler"),
    "width": ("5", "EmptyLatentImage", "width"),
    "height": ("5", "EmptyLatentImage", "height"),
    "checkpoint": ("4", "CheckpointLoaderSimple", "ckpt_name"),
    "denoise": ("3", "KSampler", "denoise"),
    "batch_size": ("5", "EmptyLatentImage", "batch_size"),
    "sage_attention": ("45", "PathchSageAttentionKJ", "sage_attention"),
    "allow_compile": ("45", "PathchSageAttentionKJ", "allow_compile"),
}


def _inputs(graph, node_id, node_type):
    node = graph[node_id]
    if node["class_type"] != node_type:
        raise ValueError(f"Workflow node {node_id} is not {node_type}.")
    return node["inputs"]


def _settings(graph):
    return {
        name: _inputs(graph, node_id, node_type)[field]
        for name, (node_id, node_type, field) in FIELDS.items()
    }


def _executable_graph(graph):
    # Ignore display titles, but retain every executable node and input.
    return {
        node_id: {"class_type": node["class_type"], "inputs": node["inputs"]}
        for node_id, node in graph.items()
    }


def _graph_hash(graph):
    # Preserve the original representation-sensitive hash for provenance.
    data = json.dumps(
        _executable_graph(graph),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _equivalent(a, b):
    # ComfyUI can normalize numeric inputs (e.g. denoise 1 to 1.0).
    # Permit exact numeric equality only; do not coerce strings or booleans,
    # round values, ignore changed fields, or discard executable nodes.
    if type(a) in (int, float) and type(b) in (int, float):
        return a == b
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_equivalent(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(_equivalent(x, y) for x, y in zip(a, b))
    return a == b


def _prepare_graph(graph, overrides):
    _settings(graph)  # Check all expected fields before making changes.
    for name, value in overrides.items():
        if value is None:
            continue
        node_id, node_type, field = FIELDS[name]
        if name == "seed" and value == -1:
            value = secrets.randbits(53)
        _inputs(graph, node_id, node_type)[field] = value
    return graph


def _record_output(
    data, filename, subfolder, submitted, submitted_hash, submitted_graph
):
    record = {
        "filename": filename,
        "subfolder": subfolder,
        "sha256": hashlib.sha256(data).hexdigest(),
        "settings_verified": False,
    }
    try:
        with Image.open(io.BytesIO(data)) as png:
            record["actual_width"], record["actual_height"] = png.size
            raw = png.info.get("prompt")
        if not raw:
            record["metadata_warning"] = (
                "PNG has no embedded ComfyUI prompt; settings are submitted only."
            )
            return record
        graph = json.loads(raw)
        recorded = _settings(graph)
        recorded_hash = _graph_hash(graph)
        record["recorded_settings"] = recorded
        record["recorded_graph_sha256"] = recorded_hash
        record["graph_hash_match"] = recorded_hash == submitted_hash
        record["graph_equivalent"] = _equivalent(
            _executable_graph(graph), _executable_graph(submitted_graph)
        )
        record["settings_verified"] = (
            _equivalent(recorded, submitted)
            and record["graph_equivalent"]
            and record["actual_width"] == submitted["width"]
            and record["actual_height"] == submitted["height"]
        )
        if not record["settings_verified"]:
            record["metadata_warning"] = (
                "Recorded graph/settings or image dimensions differ from submitted values; investigate before using this run as controlled evidence."
            )
        elif not record["graph_hash_match"]:
            record["metadata_note"] = (
                "Executable graphs are equivalent; representation-sensitive hashes differ because of exact numeric normalization (such as 1 versus 1.0). Both hashes are retained."
            )
    except Exception as error:
        record["metadata_warning"] = (
            f"Could not verify PNG generation metadata: {error}"
        )
    return record


class Tools:
    async def generate_pony_image(
        self,
        prompt: str,
        negative_prompt: Optional[str] = None,
        seed: Optional[int] = None,
        width: Optional[int] = None,
        height: Optional[int] = None,
        steps: Optional[int] = None,
        cfg: Optional[float] = None,
        sampler: Optional[str] = None,
        scheduler: Optional[str] = None,
        checkpoint: Optional[str] = None,
        __request__=None,
        __user__: dict = None,
        __metadata__: dict = None,
        __event_emitter__=None,
    ) -> dict:
        """
        Generate a new image using the CyberRealistic Pony workflow.
        Omitted controls retain the current saved workflow defaults.
        Do not change defaults unless useful or requested.

        :param prompt: Positive image generation prompt.
        :param negative_prompt: Optional negative prompt. Empty string clears it.
        :param seed: Optional integer seed. Omit for saved seed; -1 chooses a fresh random seed and reports it.
        :param width: Optional image width in pixels, supported by the workflow.
        :param height: Optional image height in pixels, supported by the workflow.
        :param steps: Optional sampling steps.
        :param cfg: Optional classifier-free guidance scale.
        :param sampler: Optional exact ComfyUI sampler name, such as euler.
        :param scheduler: Optional exact ComfyUI scheduler name, such as normal.
        :param checkpoint: Optional exact installed checkpoint filename compatible with this Pony/SDXL graph. Do not assume other architectures are compatible.
        :return: Saved image attachments, submitted settings, and settings verified from original PNG metadata where available.
        """
        started = time.perf_counter()
        metadata = {
            key: (__metadata__ or {}).get(key)
            for key in ("chat_id", "message_id", "session_id")
        }
        if not metadata["chat_id"] or not __event_emitter__:
            return {"error": "Use this tool in a saved chat."}

        prompt_id = None
        submitted_settings = None
        submission_started = False
        try:
            user = UserModel.model_validate(__user__)
            root = OUTPUT_ROOT.resolve()
            raw = WORKFLOW_PATH.read_bytes()
            graph = json.loads(raw.decode("utf-8-sig"))
            graph = _prepare_graph(
                graph,
                {
                    "prompt": prompt,
                    "negative_prompt": negative_prompt,
                    "seed": seed,
                    "width": width,
                    "height": height,
                    "steps": steps,
                    "cfg": cfg,
                    "sampler": sampler,
                    "scheduler": scheduler,
                    "checkpoint": checkpoint,
                },
            )
            submitted_settings = _settings(graph)
            submitted_hash = _graph_hash(graph)

            # Submit an in-memory graph, never alter the saved workflow.
            # Retain the existing prompt and output markers for REST API compatibility.
            payload = {
                "workflow": graph,
                "params": {"prompt": prompt},
                "wait_for_result": True,
                "timeout": 300,
            }
            await __event_emitter__(
                {
                    "type": "status",
                    "data": {
                        "description": "Generating image with Pony...",
                        "done": False,
                    },
                }
            )

            request_started = time.perf_counter()
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=660)
            ) as session:
                submission_started = True
                async with session.post(ENDPOINT, json=payload) as response:
                    response.raise_for_status()
                    result = await response.json()
            request_seconds = time.perf_counter() - request_started
            prompt_id = result.get("prompt_id")
            if result.get("status") != "completed":
                raise RuntimeError(str(result))
            urls = result.get("images_by_var", {}).get("image", [])
            if not urls:
                raise RuntimeError("No generated images returned.")

            attachments = []
            output_records = []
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
                data = path.read_bytes()
                output_records.append(
                    _record_output(
                        data,
                        filename,
                        subfolder,
                        submitted_settings,
                        submitted_hash,
                        graph,
                    )
                )
                _, image = await upload_image(
                    __request__, data, "image/png", metadata, user, name=path.stem
                )
                attachments.append({**image, "type": "image", "url": str(image["url"])})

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
                    "data": {"description": "Image generation complete", "done": True},
                }
            )
            return {
                "status": "completed",
                "workflow": WORKFLOW_NAME,
                "prompt": prompt,
                "prompt_id": prompt_id,
                "submitted_settings": submitted_settings,
                "workflow_file_sha256": hashlib.sha256(raw).hexdigest(),
                "submitted_graph_sha256": submitted_hash,
                "settings_verified": all(
                    r["settings_verified"] for r in output_records
                ),
                "outputs": output_records,
                "request_seconds": round(request_seconds, 3),
                "total_seconds": round(time.perf_counter() - started, 3),
                "images": attachments,
                "message": (
                    "Image generation succeeded. The image is already displayed and saved in the conversation. "
                    "Do not call display_file or display the image again. Respond naturally to the user. "
                    "Treat submitted settings as unverified unless settings_verified is true. "
                    "PNG metadata verifies recorded graph settings, not bitwise determinism or model file identity."
                ),
            }
        except Exception as error:
            await __event_emitter__(
                {
                    "type": "status",
                    "data": {"description": "Image tool failed", "done": True},
                }
            )
            return {
                "error": str(error),
                "prompt_id": prompt_id,
                "submitted_settings": submitted_settings,
                "submission_attempted": submission_started,
                "message": "Do not automatically retry. Report the error to the user. If submission was attempted, check whether the job ran before resubmitting.",
            }
