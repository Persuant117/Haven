# Dependencies and Licensing

## External Technologies

Haven integrates existing inference engines, application frameworks, and media processing tools.

| Dependency | Purpose |
| --- | --- |
| Open WebUI | Conversation interface and tool hosting |
| llama-swap | Backend routing and lifecycle management |
| llama.cpp | Local language-model inference |
| ComfyUI | Image and video generation workflows |
| FFmpeg / ffprobe | Media processing and inspection |
| Caddy | Reverse proxy and mobile access |
| aiohttp | Asynchronous HTTP communication |
| Pydantic | Structured configuration and input validation |
| Pillow | Image processing and inspection |
| psutil | Optional system resource telemetry |

Haven v2 references Open WebUI 0.14.0, with tool manifests specifying a minimum version of 0.13.5. These version references describe the development environment rather than a guaranteed compatibility matrix.

## Third-Party Components

External dependencies, custom nodes, REST extensions, and model weights are obtained separately and remain subject to their respective licenses and terms.

This repository does not distribute upstream Open WebUI source or branding assets, modified ComfyUI REST route implementations, model weights, custom-node packages, or original workflow exports.

## Repository Licensing

No additional open-source license has been granted for Haven's original implementation. Third-party components remain subject to their respective licensing terms.
