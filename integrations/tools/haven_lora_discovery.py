"""
title: Haven - LoRA Discovery
author: Haven
description: List manually registered local LoRAs and their workflow compatibility.
version: 0.1.0
required_open_webui_version: 0.13.5
"""

from runpy import run_path


class Tools:
    async def list_loras(self, workflow: str = "") -> dict:
        """List registered LoRAs. Use when choosing a specific LoRA or advising the user.
        Ordinary image requests do not require this call.
        :param workflow: Optional workflow filter, e.g. h3_image_generation or h3_image_editing.
        :return: Registered LoRA names, filenames, compatibility, strengths, and guidance. Tool Valves control automatic defaults.
        """
        try:
            helpers = run_path(r"C:\HavenExample\Haven-v2\build\helpers\haven_lora.py")
            entries, _ = helpers["read_registry"]()
            return {
                "loras": [
                    entry
                    for entry in entries
                    if not workflow or workflow in entry["workflows"]
                ],
                "message": "These are manually registered entries, not a guarantee of weight compatibility. Automatic defaults are configured in each image tool.",
            }
        except Exception as error:
            return {"error": str(error)}
