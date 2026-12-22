# Architecture and Design Decisions

## Separation of Engines and Orchestration

Haven integrates existing local inference and media engines through a common interface. Open WebUI provides the conversation and tool host, llama-swap manages backend routing and lifecycle, ComfyUI executes workflow graphs, and FFmpeg performs deterministic media operations. A local Caddy reverse proxy provides mobile access.

This architecture avoids reimplementing inference engines and allows compatible backend changes without redesigning individual tool integrations.

## Tool and Security Boundaries

Haven is designed for a trusted single-user environment in which the assistant interacts with administrator-installed tools.

Conversation attachments are subject to user and conversation ownership checks. Local media tools operate within configured directories that are shared across conversations. Path containment checks restrict supported file operations to their intended media directories.

The original installation was configured to disable arbitrary code execution, programmatic tool calling, autonomous tool creation, and other execution capabilities outside the intended tool interface.

The included provisioning scripts perform integrity checks against reviewed host components. Additional startup restrictions depend on the original launcher and host configuration, which are outside the scope of this repository.

These controls reduce unintended access and execution but do not constitute an operating-system sandbox or a multi-user isolation system.

## Managed Generation and Progress

`integrations/shared/haven_progress.py` separates generation submission from progress observation. A single managed POST owns the generation request, avoiding automatic duplicate submissions.

The reference-video integration uses this helper to provide asynchronous progress reporting and hardware telemetry. An optional observation path uses a per-request identifier and rendezvous file to subscribe to a transient backend's WebSocket events.

Status reporting and telemetry run as separate asynchronous tasks and are cancelled when the owning request finishes.

Native progress events require a compatible REST extension. The corresponding backend writer is external to this repository.

## Adapter Registration and Graph Validation

`integrations/shared/haven_lora.py` reads a registry, checks workflow compatibility and local file containment, resolves explicit and default adapter selections, and validates the expected model-to-sampler connection before inserting adapter nodes.

This prevents graph modifications from being applied blindly when the expected workflow structure changes.

The included registry demonstrates the configuration format; model weights and workflow graphs are managed separately.

## Deployment and Lifecycle Management

The preparation scripts generate runtime files from a staging tree rather than modifying the original installation in place.

Private provisioning validates expected host components before creating the frontend. The ComfyUI provisioner includes a plan-only mode, checks extension contracts through static parsing, and separates application code from existing models and runtime data.

The deployment reference scripts illustrate this architecture and require environment-specific configuration and compatible upstream installations.

## Experimental KV Persistence

`experiments/kv_persistence/ownership.py` uses an unnamed Windows Job Object configured to terminate descendant processes when its retained handle closes. A parent process handle is used for gateway monitoring instead of repeated PID lookups.

`haven_kv.py` generates session-specific configuration, gates backend readiness, saves inference state into temporary storage, validates file size and SHA-256 integrity, and commits metadata before accepting a checkpoint.

The configuration fingerprint incorporates command and file metadata rather than hashing every model weight. Checkpoints are designed for single-use restoration, with mismatches triggering invalidation.

Persistent cache contents may contain recoverable conversation state. Cache files are unencrypted, and session directories can retain runtime configuration and diagnostic logs. Abnormal shutdown may also leave cache data on disk.

The implementation has passed offline regression tests covering synthetic cache behavior, integrity checks, invalidation, and lifecycle decisions. Live inference-state restoration and Windows lifecycle integration remain experimental.
