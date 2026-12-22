"""
title: Haven - Native Video Input
author: Haven
version: 1.0.3
required_open_webui_version: 0.13.5
"""

import base64
import json
import mimetypes
from pathlib import Path
from pydantic import BaseModel, Field
from open_webui.models.chats import Chats
from open_webui.models.chat_messages import ChatMessages
from open_webui.models.files import Files
from open_webui.utils.misc import get_content_from_message

# Adjustable target; only enable this payload for a compatible local model.
MODEL_IDS = {"bonsai", "haven"}
ROOTS = {"input": Path(r"C:\HavenExample\Haven-v2-Private\Input"), "output": Path(r"C:\HavenExample\Haven-v2-Private\Output")}
IMAGE_NOTICE = "Here are the images from the tool results above. Please analyze them."
VIDEO_NOTICE = "Haven native video inspection results:"


def is_video(filename, content_type=None):
    mime = content_type or ""
    guessed = mimetypes.guess_type(str(filename))[0] or ""
    return (
        mime.lower().startswith("video/")
        or guessed.lower().startswith("video/")
        or Path(filename).suffix.lower()
        in {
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
    )


def synthetic_media(message):
    content = message.get("content")
    if message.get("role") != "user" or not isinstance(content, list):
        return False
    text = [
        p.get("text", "")
        for p in content
        if isinstance(p, dict) and p.get("type") == "text"
    ]
    return bool(text and (text[0] == IMAGE_NOTICE or text[0] == VIDEO_NOTICE))


def select_references(messages):
    def parse_object(raw):
        if isinstance(raw, dict):
            return raw
        try:
            result = json.loads(raw)
            return result if isinstance(result, dict) else {}
        except (ValueError, TypeError):
            return {}

    def extract_references(result):
        if result.get("status") != "requested":
            return []
        refs = result.get("haven_video_references")
        if not isinstance(refs, list):
            return []
        return [ref for ref in refs if isinstance(ref, str)]

    start = 0
    for i, message in enumerate(messages):
        if message.get("role") == "user" and not synthetic_media(message):
            start = i + 1

    current = messages[start:]
    starts = [
        i
        for i, message in enumerate(current)
        if message.get("role") == "assistant" and message.get("tool_calls")
    ]

    for index in range(len(starts) - 1, -1, -1):
        end = starts[index + 1] if index + 1 < len(starts) else len(current)
        batch = current[starts[index] : end]

        calls = {
            call["id"]: (call.get("function") or {}).get("name")
            for call in batch[0].get("tool_calls", [])
            if call.get("id")
        }

        refs = []

        for message in batch[1:]:
            if message.get("role") != "tool":
                continue

            name = calls.get(message.get("tool_call_id"))
            result = parse_object(get_content_from_message(message))

            if name == "inspect_video":
                refs.extend(extract_references(result))

            elif name == "call_tool":
                for entry in result.get("results", []):
                    if not isinstance(entry, dict):
                        continue
                    if entry.get("tool_name") != "inspect_video":
                        continue
                    if entry.get("status") != "completed":
                        continue

                    for part in entry.get("output", []):
                        if isinstance(part, dict) and part.get("type") == "input_text":
                            refs.extend(
                                extract_references(parse_object(part.get("text")))
                            )

        if refs:
            return list(dict.fromkeys(refs))

    return []


async def resolve_video(reference, metadata, user):
    source, sep, name = reference.partition(":")
    source = source.lower()
    if not sep or not name:
        raise ValueError("Invalid video reference.")
    if source in ROOTS:
        root = ROOTS[source].resolve()
        path = (root / name).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            raise ValueError("Video not found within the selected folder.")
        if not is_video(path.name):
            raise ValueError("File is not recognized as a video.")
        return path
    if source != "conversation":
        raise ValueError("Use conversation, input or output video references.")
    chat_id = (metadata or {}).get("chat_id")
    user_id = (user or {}).get("id")
    if not chat_id or not user_id:
        raise ValueError("No authenticated saved conversation.")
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
            a.get("id") for a in message.get("files") or [] if isinstance(a, dict)
        )
        if name not in ids:
            continue
        file = await Files.get_file_by_id_and_user_id(name, user_id)
        if (
            file
            and file.path
            and is_video(file.filename, (file.meta or {}).get("content_type"))
        ):
            path = Path(file.path)
            if path.is_file():
                return path
    raise ValueError("Video is not an available owned attachment in this conversation.")


class Filter:
    class Valves(BaseModel):
        native_video_diagnostics: bool = Field(
            default=False,
            description="Temporarily report native-video counts and fixed diagnostic categories.",
        )

    def __init__(self):
        self.valves = self.Valves()

    @staticmethod
    def _diagnostic(stage, **fields):
        print("[Haven video diag] " + json.dumps({"stage": stage, **fields}), flush=True)
    async def request(
        self, body: dict, __user__: dict = None, __metadata__: dict = None
    ) -> dict:
        diagnostics = self.valves.native_video_diagnostics
        if diagnostics:
            messages_for_counts = body.get("messages")
            if not isinstance(messages_for_counts, list):
                messages_for_counts = []
            model_pass = body.get("model") in MODEL_IDS
            auth_pass = bool((__user__ or {}).get("id"))
            self._diagnostic(
                "request",
                model_gate="pass" if model_pass else "fail",
                auth_gate="pass" if auth_pass else "fail",
                tool_calls=sum(
                    len(m["tool_calls"]) for m in messages_for_counts
                    if isinstance(m, dict) and m.get("role") == "assistant"
                    and isinstance(m.get("tool_calls"), list)
                ),
                tool_results=sum(
                    m.get("role") == "tool" for m in messages_for_counts if isinstance(m, dict)
                ),
            )
        if body.get("model") not in MODEL_IDS:
            return body
        if not (__user__ or {}).get("id"):
            return body
        messages = body.get("messages", [])
        metadata = __metadata__ or {}
        current_files = (metadata.get("user_message") or {}).get("files") or []
        uploaded = []
        for attachment in current_files:
            if not isinstance(attachment, dict) or not attachment.get("id"):
                continue
            file = await Files.get_file_by_id_and_user_id(
                attachment["id"], __user__["id"]
            )
            if file and is_video(file.filename, (file.meta or {}).get("content_type")):
                uploaded.append("conversation:" + str(file.id))
        requested = select_references(messages)
        references = list(dict.fromkeys([*uploaded, *requested]))
        if current_files or requested:
            print(
                f"[Haven] Current attachments: {len(current_files)}; uploaded videos: {len(uploaded)}; requested videos: {len(requested)}",
                flush=True,
            )
        if diagnostics:
            self._diagnostic(
                "selection",
                uploaded=len(uploaded),
                requested=len(requested),
                selected=len(references),
                category="references_selected" if references else "no_video_references",
            )
        if not references:
            return body
        parts = [{"type": "text", "text": VIDEO_NOTICE}]
        count = 0
        if diagnostics:
            failures = {"resolution_failed": 0, "read_or_encode_failed": 0}
        for reference in references:
            try:
                if diagnostics:
                    failure_category = "resolution_failed"
                path = await resolve_video(reference, __metadata__, __user__)
                if diagnostics:
                    failure_category = "read_or_encode_failed"
                encoded = base64.b64encode(path.read_bytes()).decode("ascii")
                parts.extend(
                    [
                        {"type": "text", "text": f"Video reference: {reference}"},
                        {"type": "input_video", "input_video": {"data": encoded}},
                    ]
                )
                count += 1
            except Exception as error:
                if diagnostics:
                    failures[failure_category] += 1
                parts.append(
                    {
                        "type": "text",
                        "text": f"Video delivery failed for {reference}: {error}",
                    }
                )
        parts.append(
            {
                "type": "text",
                "text": "The supplied input_video content contains the actual video for direct visual and temporal inspection. Analyze it directly. Frame extraction is unnecessary unless you need closer inspection of a specific moment. Do not claim to have seen any video whose delivery failed.",
            }
        )
        # Do not modify saved messages or retain base64 in tool results.
        # Replace any earlier copy of our own synthetic message, if present.
        cleaned = [
            m
            for m in messages
            if not (
                synthetic_media(m)
                and any(
                    isinstance(p, dict)
                    and p.get("type") == "text"
                    and p.get("text") == VIDEO_NOTICE
                    for p in m.get("content", [])
                )
            )
        ]
        body["messages"] = [*cleaned, {"role": "user", "content": parts}]
        if diagnostics:
            self._diagnostic(
                "delivery",
                uploaded=len(uploaded),
                requested=len(requested),
                selected=len(references),
                supplied=count,
                **failures,
            )
        print(
            f"[Haven] Native video input: {count}/{len(references)} supplied.",
            flush=True,
        )
        return body
