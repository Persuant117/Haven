"""
title: Haven - Media Processing
author: Haven
description: Inspect, extract frames and audio, edit and concatenate local videos using FFmpeg.
version: 0.2.0
required_open_webui_version: 0.13.5
"""

import asyncio
import json
import math
import os
import tempfile
from fractions import Fraction
import shutil
import subprocess
from pathlib import Path
from uuid import uuid4
from typing import Optional

from open_webui.models.chats import Chats
from open_webui.models.chat_messages import ChatMessages
from open_webui.models.files import Files
from open_webui.models.users import UserModel
from open_webui.routers.images import upload_image

# User-editable settings. Executable names can also be absolute paths.
FFMPEG = "ffmpeg"
FFPROBE = "ffprobe"
INPUT_ROOT = Path(r"C:\HavenExample\Haven-v2-Private\Input")
OUTPUT_ROOT = Path(r"C:\HavenExample\Haven-v2-Private\Output")
PROCESS_TIMEOUT = 600  # seconds per invocation; configurable
VIDEO_PRESET = "fast"
VIDEO_CRF = 18

# Ordinary standalone media containers; no playlists or network inputs.
MEDIA_EXTENSIONS = {
    ".mp4",
    ".m4v",
    ".mov",
    ".mkv",
    ".webm",
    ".avi",
    ".mpeg",
    ".mpg",
    ".wmv",
    ".wav",
    ".mp3",
    ".m4a",
    ".aac",
    ".flac",
    ".ogg",
    ".opus",
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".gif",
}
DEMUXERS = "mov,matroska,avi,mpeg,asf,wav,mp3,aac,flac,ogg,png_pipe,jpeg_pipe,webp_pipe,gif,image2"


class Tools:
    def __init__(self):
        self._roots = {"input": INPUT_ROOT.resolve(), "output": OUTPUT_ROOT.resolve()}

    async def _resolve(self, reference, metadata, user):
        source, sep, name = reference.partition(":")
        source = source.lower()
        if not sep or not name:
            raise ValueError(
                "Use input:<filename>, output:<filename>, or conversation:<file_id>."
            )
        if source in self._roots:
            root = self._roots[source]
            path = (root / name).resolve()
            if not path.is_relative_to(root) or not path.is_file():
                raise ValueError("Media not found within the selected folder.")
            filename = path.name
        elif source == "conversation":
            chat_id, user_id = (metadata or {}).get("chat_id"), (user or {}).get("id")
            if not chat_id or not user_id:
                raise ValueError("Use a saved authenticated conversation.")
            chat = await Chats.get_chat_by_id_and_user_id(chat_id, user_id)
            if not chat:
                raise ValueError("Conversation unavailable.")
            messages = (await ChatMessages.get_messages_map_by_chat_id(chat_id)) or {}
            if not messages:
                messages = (chat.chat or {}).get("history", {}).get("messages", {})
            found = False
            for mid, message in messages.items():
                links = await Chats.get_chat_files_by_chat_id_and_message_id(
                    chat_id, mid
                )
                ids = [link.file_id for link in (links or [])]
                ids.extend(
                    a.get("id")
                    for a in (message.get("files") or [])
                    if isinstance(a, dict)
                )
                if name in ids:
                    found = True
                    break
            if not found:
                raise ValueError("Attachment is not in this conversation.")
            file = await Files.get_file_by_id_and_user_id(name, user_id)
            if not file or not file.path or not Path(file.path).is_file():
                raise ValueError("Owned attachment is unavailable on disk.")
            path, filename = Path(file.path).resolve(), file.filename
        else:
            raise ValueError("Unknown media reference source.")
        if Path(filename).suffix.lower() not in MEDIA_EXTENSIONS:
            raise ValueError(
                "Unsupported media extension; use an ordinary standalone media file."
            )
        return path

    @staticmethod
    def _input(path):
        return [
            "-protocol_whitelist",
            "file",
            "-format_whitelist",
            DEMUXERS,
            "-i",
            str(path),
        ]

    @staticmethod
    def _number(value, label, positive=False):
        if not math.isfinite(value) or value < 0 or (positive and value == 0):
            raise ValueError(
                f"{label} must be {'positive' if positive else 'nonnegative'} and finite."
            )
        return format(value, ".12g")

    @staticmethod
    async def _run(executable, args):
        binary = shutil.which(executable)
        if not binary:
            raise RuntimeError(
                f"{executable} is not available to Open WebUI. Restart its launcher after PATH changes or set the executable path at the top of this tool."
            )
        completed = await asyncio.to_thread(
            subprocess.run,
            [binary, *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=PROCESS_TIMEOUT,
            shell=False,
        )
        if completed.returncode:
            raise RuntimeError(
                completed.stderr.strip()
                or f"FFmpeg exited with code {completed.returncode}."
            )
        return completed.stdout

    def _destination(self, extension):
        root = self._roots["output"]
        folder = root / "Haven" / "MediaProcessing"
        folder.mkdir(parents=True, exist_ok=True)
        if not folder.resolve().is_relative_to(root):
            raise ValueError("Media output folder resolves outside the output root.")
        return folder / f"media_{uuid4().hex}{extension}"

    async def _render(self, args, destination):
        try:
            await self._run(
                FFMPEG,
                [
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-nostdin",
                    "-n",
                    *args,
                    str(destination),
                ],
            )
            if not destination.is_file() or not destination.stat().st_size:
                raise RuntimeError("No media output was produced.")
        except Exception:
            destination.unlink(missing_ok=True)
            raise

    async def _deliver(self, path, request, user, metadata, emitter):
        reference = "output:" + path.relative_to(self._roots["output"]).as_posix()
        result = {"status": "completed", "reference": reference, "filename": path.name}
        mime = {".png": "image/png", ".mp4": "video/mp4"}.get(path.suffix.lower())
        if not mime:
            result["message"] = (
                "Audio saved to output folder. Inline audio attachment is not implemented in this version."
            )
            return result
        try:
            meta = {
                key: (metadata or {}).get(key)
                for key in ("chat_id", "message_id", "session_id")
            }
            if not all((request, user, emitter, meta["chat_id"], meta["message_id"])):
                raise ValueError("No saved conversation delivery context.")
            owner = UserModel.model_validate(user)
            if not await Chats.get_chat_by_id_and_user_id(meta["chat_id"], owner.id):
                raise ValueError("Conversation unavailable.")
            _, attachment = await upload_image(
                request, path.read_bytes(), mime, meta, owner, name=path.stem
            )
            attachment = {
                **attachment,
                "type": "image" if mime.startswith("image/") else "video",
                "url": str(attachment["url"]),
            }
            saved = await Chats.add_message_files_by_id_and_message_id(
                meta["chat_id"], meta["message_id"], [attachment]
            )
            await emitter(
                {
                    "type": "chat:message:files",
                    "data": {"files": saved if saved is not None else [attachment]},
                }
            )
            result.update(
                files=[attachment],
                message="Media already displayed and saved. Do not display it again. Visual inspection is separate.",
            )
        except Exception as error:
            result.update(
                delivery_error=str(error),
                message="Processing succeeded; attachment delivery did not. Use the existing show_media tool with the output reference if needed.",
            )
        return result

    async def probe_media(
        self, reference: str, __user__: dict = None, __metadata__: dict = None
    ) -> dict:
        """Inspect actual media duration, streams, codecs, resolution, and frame rate using FFprobe.

        :param reference: input:<filename>, output:<filename>, or conversation:<file_id>. Discover references with Media Inspection if needed.
        """
        try:
            path = await self._resolve(reference, __metadata__, __user__)
            output = await self._run(
                FFPROBE,
                [
                    "-v",
                    "error",
                    "-protocol_whitelist",
                    "file",
                    "-format_whitelist",
                    DEMUXERS,
                    "-show_format",
                    "-show_streams",
                    "-of",
                    "json",
                    str(path),
                ],
            )
            info = json.loads(output)
            info.get("format", {}).pop("filename", None)
            return {"status": "completed", "reference": reference, "metadata": info}
        except Exception as error:
            return {"error": str(error)}

    async def extract_video_frame(
        self,
        reference: str,
        timestamp: float = 0.0,
        __request__=None,
        __user__: dict = None,
        __metadata__: dict = None,
        __event_emitter__=None,
    ) -> dict:
        """Extract a real video frame to PNG and display it in the chat. No AI generation.

        :param reference: Video reference: input:<filename>, output:<filename>, or conversation:<file_id>.
        :param timestamp: Time in seconds from the start; default 0. Must be within the video duration.
        """
        try:
            path = await self._resolve(reference, __metadata__, __user__)
            seconds = self._number(timestamp, "Timestamp")
            dest = self._destination(".png")
            await self._render(
                [
                    *self._input(path),
                    "-ss",
                    seconds,
                    "-map",
                    "0:v:0",
                    "-frames:v",
                    "1",
                    "-update",
                    "1",
                ],
                dest,
            )
            return await self._deliver(
                dest, __request__, __user__, __metadata__, __event_emitter__
            )
        except Exception as error:
            return {"error": str(error)}

    async def edit_video(
        self,
        reference: str,
        start: float = 0.0,
        duration: Optional[float] = None,
        crop: Optional[list[int]] = None,
        resize: Optional[list[int]] = None,
        remove_audio: bool = False,
        replacement_audio: Optional[str] = None,
        __request__=None,
        __user__: dict = None,
        __metadata__: dict = None,
        __event_emitter__=None,
    ) -> dict:
        """Trim, crop, resize, mute, or replace audio in a video; combine operations in one call. Creates a new H.264/AAC MP4, preserves the original.

        :param reference: Video reference: input:<filename>, output:<filename>, or conversation:<file_id>.
        :param start: Start time in seconds; default 0.
        :param duration: Optional output duration in seconds, from start; omit to keep the remaining video.
        :param crop: Optional [width, height, x, y] pixel rectangle, applied before resize.
        :param resize: Optional [width, height] output dimensions; stretches to that size. Odd dimensions are padded to even for H.264 compatibility.
        :param remove_audio: Remove the audio track, default false.
        :param replacement_audio: Optional audio media reference, starting at its beginning; shorter audio is padded with silence, longer audio is truncated to the video. Mutually exclusive with remove_audio.
        """
        try:
            if remove_audio and replacement_audio:
                raise ValueError("Choose removal or replacement, not both.")
            path = await self._resolve(reference, __metadata__, __user__)
            args = ["-ss", self._number(start, "Start"), *self._input(path)]
            if replacement_audio:
                audio = await self._resolve(replacement_audio, __metadata__, __user__)
                args.extend(self._input(audio))
            args.extend(["-map", "0:v:0"])
            if duration is not None:
                args.extend(["-t", self._number(duration, "Duration", True)])
            filters = []
            if crop is not None:
                if (
                    len(crop) != 4
                    or any(type(v) is not int for v in crop)
                    or min(crop[:2]) <= 0
                    or min(crop[2:]) < 0
                ):
                    raise ValueError(
                        "Crop requires [positive width, positive height, nonnegative x, nonnegative y]."
                    )
                w, h, x, y = crop
                filters.append(f"crop={w}:{h}:{x}:{y}:exact=1")
            if resize is not None:
                if len(resize) != 2 or any(
                    type(v) is not int or v <= 0 for v in resize
                ):
                    raise ValueError(
                        "Resize requires [positive width, positive height]."
                    )
                filters.append(f"scale={resize[0]}:{resize[1]}")
            filters.append("pad=ceil(iw/2)*2:ceil(ih/2)*2")
            args.extend(
                [
                    "-vf",
                    ",".join(filters),
                    "-c:v",
                    "libx264",
                    "-preset",
                    VIDEO_PRESET,
                    "-crf",
                    str(VIDEO_CRF),
                    "-pix_fmt",
                    "yuv420p",
                ]
            )
            if remove_audio:
                args.append("-an")
            elif replacement_audio:
                args.extend(
                    [
                        "-map",
                        "1:a:0",
                        "-af",
                        "apad",
                        "-shortest",
                        "-c:a",
                        "aac",
                        "-b:a",
                        "192k",
                    ]
                )
            else:
                args.extend(["-map", "0:a:0?", "-c:a", "aac", "-b:a", "192k"])
            args.extend(["-movflags", "+faststart"])
            dest = self._destination(".mp4")
            await self._render(args, dest)
            return await self._deliver(
                dest, __request__, __user__, __metadata__, __event_emitter__
            )
        except Exception as error:
            return {"error": str(error)}

    async def extract_audio(
        self, reference: str, __user__: dict = None, __metadata__: dict = None
    ) -> dict:
        """Extract the first audio stream into a new WAV file in the output folder. Inline playback not yet implemented; use the returned output reference for further processing.

        :param reference: Video/audio media reference: input:<filename>, output:<filename>, or conversation:<file_id>.
        """
        try:
            path = await self._resolve(reference, __metadata__, __user__)
            dest = self._destination(".wav")
            await self._render(
                [*self._input(path), "-map", "0:a:0", "-vn", "-c:a", "pcm_s16le"], dest
            )
            return await self._deliver(dest, None, __user__, __metadata__, None)
        except Exception as error:
            return {"error": str(error)}

    async def concatenate_videos(
        self,
        references: list[str],
        __request__=None,
        __user__: dict = None,
        __metadata__: dict = None,
        __event_emitter__=None,
    ) -> dict:
        """Join videos sequentially into one MP4, in the supplied order. Tries stream copy for compatible H.264/AAC MP4s; otherwise re-encodes to H.264/AAC. Keeps first audio track; silent clips receive silence if needed. Originals are unchanged.

        :param references: Ordered list of at least two video references (input:<filename>, output:<filename>, or conversation:<file_id>). Discover exact references with Media Inspection if needed. When re-encoding, uses first video's dimensions and frame rate with aspect-preserving padding, and stereo audio if any clip has audio.
        """
        dest = None
        try:
            if not isinstance(references, list) or len(references) < 2:
                raise ValueError("Supply at least two ordered video references.")
            paths = []
            clips = []
            for reference in references:
                path = await self._resolve(reference, __metadata__, __user__)
                raw = await self._run(
                    FFPROBE,
                    [
                        "-v",
                        "error",
                        "-protocol_whitelist",
                        "file",
                        "-format_whitelist",
                        DEMUXERS,
                        "-show_format",
                        "-show_streams",
                        "-show_data_hash",
                        "sha256",
                        "-of",
                        "json",
                        str(path),
                    ],
                )
                info = json.loads(raw)
                streams = info.get("streams", [])
                video = next(
                    (
                        s
                        for s in streams
                        if s.get("codec_type") == "video"
                        and not s.get("disposition", {}).get("attached_pic")
                    ),
                    None,
                )
                audio = next(
                    (s for s in streams if s.get("codec_type") == "audio"), None
                )
                if not video:
                    raise ValueError(f"No playable video stream in {reference}.")
                duration = None
                for value in (
                    video.get("duration"),
                    info.get("format", {}).get("duration"),
                ):
                    try:
                        candidate = float(value)
                        if math.isfinite(candidate) and candidate > 0:
                            duration = candidate
                            break
                    except (TypeError, ValueError):
                        pass
                if duration is None:
                    raise ValueError(
                        f"Cannot determine video duration for {reference}."
                    )
                paths.append(path)
                clips.append((info, video, audio, duration))

            dest = self._destination(".mp4")
            has_audio = any(c[2] is not None for c in clips)
            first = clips[0]
            # Conservative copy eligibility: only browser-friendly MP4 streams,
            # same stream order, timing, codec configuration and display metadata.
            video_keys = (
                "codec_name",
                "profile",
                "level",
                "codec_tag_string",
                "width",
                "height",
                "pix_fmt",
                "sample_aspect_ratio",
                "r_frame_rate",
                "avg_frame_rate",
                "time_base",
                "field_order",
                "color_range",
                "color_space",
                "color_transfer",
                "color_primaries",
                "chroma_location",
                "extradata_hash",
                "side_data_list",
            )
            audio_keys = (
                "codec_name",
                "profile",
                "codec_tag_string",
                "sample_fmt",
                "sample_rate",
                "channels",
                "channel_layout",
                "time_base",
                "extradata_hash",
            )

            def signature(clip):
                _, video, audio, _ = clip
                return (
                    [video.get(k) for k in video_keys],
                    [audio.get(k) for k in audio_keys] if audio else None,
                )

            def copy_eligible(clip):
                info, video, audio, duration = clip
                streams = info.get("streams", [])
                if (
                    video.get("codec_name") != "h264"
                    or video.get("pix_fmt") != "yuv420p"
                    or not video.get("extradata_hash")
                    or "mp4"
                    not in info.get("format", {}).get("format_name", "").split(",")
                    or [s.get("codec_type") for s in streams]
                    != (["video", "audio"] if audio else ["video"])
                    or (
                        audio
                        and (
                            audio.get("codec_name") != "aac"
                            or not audio.get("extradata_hash")
                        )
                    )
                    or signature(clip) != signature(first)
                ):
                    return False
                try:
                    # Large start/duration differences can create gaps in a stream-copy join.
                    return (
                        all(
                            abs(float(s.get("start_time", 0))) <= 0.05
                            and abs(float(s["duration"]) - duration) <= 0.05
                            for s in streams
                        )
                        and abs(float(info["format"]["duration"]) - duration) <= 0.05
                    )
                except (KeyError, TypeError, ValueError):
                    return False

            mode = "reencoded"
            if all(copy_eligible(c) for c in clips):
                try:
                    # Only tool-generated relative names enter the concat manifest.
                    # Keep safe=1; never accept a user-supplied playlist or FFmpeg flags.
                    with tempfile.TemporaryDirectory(
                        prefix="concat_", dir=dest.parent
                    ) as tmp:
                        folder = Path(tmp)
                        lines = ["ffconcat version 1.0"]
                        for i, path in enumerate(paths):
                            alias = folder / f"clip_{i:06d}.mp4"
                            try:
                                os.link(path, alias)
                            except OSError:
                                await asyncio.to_thread(shutil.copyfile, path, alias)
                            lines.append(f"file {alias.name}")
                        manifest = folder / "join.ffconcat"
                        manifest.write_text("\n".join(lines) + "\n", encoding="ascii")
                        args = [
                            "-protocol_whitelist",
                            "file",
                            "-format_whitelist",
                            "concat," + DEMUXERS,
                            "-f",
                            "concat",
                            "-safe",
                            "1",
                            "-i",
                            str(manifest),
                            "-map",
                            "0:v:0",
                        ]
                        if has_audio:
                            args.extend(["-map", "0:a:0"])
                        args.extend(["-c", "copy", "-movflags", "+faststart"])
                        await self._render(args, dest)
                    mode = "stream_copy"
                except Exception:
                    dest.unlink(missing_ok=True)
                    # Copy failed; use the normalized encoding path instead.

            if mode == "reencoded":
                video = first[1]
                width, height = int(video["width"]), int(video["height"])
                rotation = next(
                    (
                        d.get("rotation", 0)
                        for d in video.get("side_data_list", [])
                        if "rotation" in d
                    ),
                    0,
                )
                if abs(int(rotation)) % 180 == 90:
                    width, height = height, width
                width, height = width + width % 2, height + height % 2
                fps = None
                for value in (video.get("avg_frame_rate"), video.get("r_frame_rate")):
                    try:
                        rate = Fraction(value)
                        if rate > 0:
                            fps = rate
                            break
                    except (TypeError, ValueError, ZeroDivisionError):
                        pass
                if fps is None:
                    raise ValueError("Cannot determine the first video's frame rate.")
                args = []
                filters = []
                labels = []
                for i, (path, clip) in enumerate(zip(paths, clips)):
                    _, v, a, duration = clip
                    args.extend(self._input(path))
                    # Fit display aspect ratio, including non-square source pixels.
                    filters.append(
                        f"[{i}:{v['index']}]setpts=PTS-STARTPTS,"
                        f"scale=w='max(2,trunc(min({width},{height}*dar)/2)*2)':"
                        f"h='max(2,trunc(min({height},{width}/dar)/2)*2)',"
                        f"setsar=1,pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,"
                        f"fps={fps.numerator}/{fps.denominator},format=yuv420p[v{i}]"
                    )
                    labels.append(f"[v{i}]")
                    if has_audio:
                        seconds = self._number(duration, "Video duration", True)
                        if a:
                            filters.append(
                                f"[{i}:{a['index']}]asetpts=PTS-STARTPTS,aresample=48000,"
                                f"aformat=sample_fmts=fltp:channel_layouts=stereo,"
                                f"apad,atrim=duration={seconds}[a{i}]"
                            )
                        else:
                            filters.append(
                                f"anullsrc=r=48000:cl=stereo,atrim=duration={seconds}[a{i}]"
                            )
                        labels.append(f"[a{i}]")
                filters.append(
                    "".join(labels)
                    + f"concat=n={len(clips)}:v=1:a={int(has_audio)}[v]"
                    + ("[a]" if has_audio else "")
                )
                args.extend(
                    [
                        "-filter_complex",
                        ";".join(filters),
                        "-map",
                        "[v]",
                        "-c:v",
                        "libx264",
                        "-preset",
                        VIDEO_PRESET,
                        "-crf",
                        str(VIDEO_CRF),
                        "-pix_fmt",
                        "yuv420p",
                    ]
                )
                if has_audio:
                    args.extend(["-map", "[a]", "-c:a", "aac", "-b:a", "192k"])
                args.extend(["-movflags", "+faststart"])
                await self._render(args, dest)

            result = await self._deliver(
                dest, __request__, __user__, __metadata__, __event_emitter__
            )
            result.update(
                join_mode=mode,
                clip_count=len(clips),
                expected_video_duration_seconds=sum(c[3] for c in clips),
            )
            return result
        except Exception as error:
            if dest is not None:
                dest.unlink(missing_ok=True)
            return {"error": str(error)}
