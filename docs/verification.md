# Testing and Verification

## Development Status

Image generation, video generation, and mobile access were successfully tested during Haven v2 development.

Native progress integration and persistent KV cache restoration remain experimental. Further validation is required for inference-progress reliability and network isolation.

## Verification Results

The following checks were performed against the published source snapshot.

| Check | Result |
| --- | --- |
| Python syntax validation | 19/19 files passed |
| JSON configuration validation | 2/2 files passed |
| JavaScript syntax validation | Passed |
| Offline KV regression tests | 13 passed, 0 failed |
| Integration module loading with mocked host APIs | 14/14 modules loaded |
| FFmpeg video trimming | Passed |
| FFmpeg stream-copy concatenation | Passed |
| FFmpeg mixed-resolution concatenation with re-encoding | Passed |
| LoRA configuration and graph validation | Passed |
| Mocked generation submission and observer cleanup | Passed |

The offline KV regression suite was executed successfully under Python 3.13.5 and independently reproduced under Python 3.12.16 on Linux.

## Regression Test Coverage

The offline KV test suite covers:

- Idle-slot handling.
- Synthetic checkpoint creation and invalidation.
- Same-size cache corruption detection.
- Configuration fingerprint mismatches.
- Partial writes and byte-count mismatches.
- Disabled caching and save failures.
- Explicit shutdown and parent process termination.
- Gateway termination and process wait errors.

Run the suite from the repository root:

```sh
python -m unittest discover -s experiments/kv_persistence -p test_offline.py -v
```

No GPU, model server, or external service is required.

## Additional Integration Testing

Independent verification exercised FFmpeg media operations using synthetic video files, including trimming, compatible-stream concatenation, and re-encoding for incompatible streams.

Workflow validation checks rejected non-finite adapter strengths, incompatible workflow selections, and unexpected graph connections.

Mocked generation tests verified that the progress observer was cleaned up after successful and failed requests without duplicate generation submissions.

## Known Limitations

- Offline cache tests use mocks and synthetic files rather than live inference state.
- Host API compatibility, Windows process ownership, and live GPU execution require environment-specific validation.
- PowerShell deployment scripts have not been independently executed against the published snapshot.
- Attachment reporting requires further refinement to distinguish successful media creation from confirmed conversation attachment persistence.
- Experimental and diagnostic integrations are not necessarily enabled in the active installation.

These results establish selected component behavior and offline regression coverage rather than complete end-to-end system qualification.
