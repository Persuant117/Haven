# Haven

**Self-hosted multimodal AI orchestration platform**

Haven is a personal Windows-based project that integrates local language-model inference, image and video generation, and media processing into a unified assistant interface. It focuses on orchestrating existing engines rather than training new models: routing requests, coordinating backend lifecycles, validating tool inputs, and managing runtime data.

This repository showcases the core integrations, deployment architecture, and experimental inference-state management developed for Haven v2.

## Architecture

```mermaid
flowchart LR
    U[Desktop / mobile client] --> W[Open WebUI]
    W --> S[llama-swap gateway]
    S --> L[Local LLM / llama.cpp]
    W --> T[Haven tool adapters]
    T --> S
    S --> C[ComfyUI REST backend]
    T --> F[FFmpeg / media tools]
    T --> H[Shared validation and progress helpers]
    C -. optional native progress .-> H
    H -. status events .-> W
    K[Experimental KV lifecycle wrapper] -. pilot .-> L
```

The gateway manages backend selection and lifecycle, while the assistant interacts with a predefined set of application tools. Generation adapters translate structured parameters into workflow requests. The reference-video integration uses an asynchronous progress observer that monitors execution independently of generation submission, avoiding duplicate requests.

## Engineering Highlights

| Area | Implementation |
| --- | --- |
| Tool integration | Python adapters for image generation and editing, video generation, upscaling, local media inspection, and FFmpeg operations. |
| Workflow validation | Registered LoRA selection, finite numeric validation, path containment, and guarded graph rewiring. |
| Resource coordination | Gateway configuration and backend lifecycle management for models and generation workloads sharing GPU resources. |
| Observability | Asynchronous progress reporting, elapsed time, GPU/VRAM and RAM telemetry, and optional native progress events within the reference-video integration. |
| Deployment | PowerShell configuration generation, provisioning integrity checks, and AST-based compatibility validation for REST extensions. |
| Security boundaries | Administrator-installed tools, bounded media directories, and ownership checks for conversation attachments. |
| Experimental systems work | Windows Job Objects, retained parent handles, session-specific cache storage, hash validation, and fail-closed invalidation in a persistent KV cache pilot. |

## Selected Implementation Details

- [Media processing](integrations/tools/haven_media_processing.py) — FFmpeg-based media operations with stream compatibility checks and conditional re-encoding.
- [Workflow validation](integrations/tools/haven_pony_image_generation.py) — validation of registered LoRA configurations and workflow graph modifications before submission.
- [Asynchronous progress monitoring](integrations/shared/haven_progress.py) — independent execution monitoring, resource telemetry, and observer lifecycle management.
- [Inference-state management](experiments/kv_persistence/) — experimental process ownership, cache integrity validation, and lifecycle management.

## Security Model

Haven is designed for a trusted single-user environment. Conversation attachments are validated against their associated user and conversation, while local media tools operate within configured input and output directories shared across conversations.

Tool access is controlled by the host application. Provisioning scripts include integrity and compatibility checks for selected components.

These controls reduce unintended access and execution but do not constitute a fully isolated security sandbox or multi-user isolation system.

## Browse the Source

| Directory | Contents |
| --- | --- |
| [`integrations/tools/`](integrations/tools/) | Open WebUI tool implementations. |
| [`integrations/filters/`](integrations/filters/) | Native video input and visual canvas integration. |
| [`integrations/shared/`](integrations/shared/) | LoRA registry, graph validation, and asynchronous progress helpers. |
| [`integrations/frontend/`](integrations/frontend/) | Video playback behavior integration. |
| [`deployment/reference/`](deployment/reference/) | Provisioning and compatibility-check scripts. |
| [`experiments/kv_persistence/`](experiments/kv_persistence/) | Experimental cache lifecycle implementation and regression tests. |
| [`examples/`](examples/) | Example configuration files. |
| [`docs/`](docs/) | Architecture, verification, and dependency documentation. |

## Project Status

Image generation, video generation, and mobile access were successfully tested during Haven v2 development.

Ongoing development areas include inference-progress reliability, native progress integration, and further validation of network isolation.

**Persistent KV caching remains experimental.** The pilot has passed 13 offline regression tests covering synthetic cache behavior, integrity validation, invalidation, and process lifecycle decisions. Live cache restoration and end-to-end Windows lifecycle integration require further verification.

See [verification results](docs/verification.md) for the testing scope and results.

## Running the Offline Tests

The offline cache regression tests require Python 3.10 or later. No GPU, model downloads, or external services are required.

From the repository root:

```sh
python -m unittest discover -s experiments/kv_persistence -p test_offline.py -v
```

This repository is a selected source-code showcase rather than a standalone distribution. The integration modules depend on Open WebUI host APIs, and the deployment scripts require compatible Windows installations, workflow graphs, and environment-specific configuration.

## Technologies

Python · PowerShell · JavaScript · HTTP/JSON · asyncio · Windows process APIs · Open WebUI · llama-swap · llama.cpp · ComfyUI · FFmpeg · Caddy

## Project Ownership

Haven is an independently directed personal project developed with AI coding assistance. My contributions include architectural design, component selection, security and lifecycle requirements, workflow integration, behavioral refinement, and system validation.

The underlying inference engines, models, user interface, and generation frameworks are third-party technologies.

See [dependency and licensing notes](docs/third-party.md).
