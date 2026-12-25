# Leap Python SDK (`leap-ai`)

Official Python SDK (synchronous and asynchronous) for the [Leap API](https://www.tryleap.ai/developers?utm_source=github&utm_medium=referral&utm_campaign=leap_python&utm_content=readme_hero). Generated from Leap's public [OpenAPI 3.1 specification](https://www.tryleap.ai/docs/openapi.json) with automated wire-level drift checks covering all 35 endpoints.

- **Sync and Async:** Full parity between `Leap` and `AsyncLeap` on top of `httpx` (only one runtime dependency).
- **Safe by default:** Refuses redirects on authenticated requests (`follow_redirects=False`) so `x-api-key` never leaks cross-origin; never sends keys on storage `PUT` uploads or output downloads; automatic UUID `idempotency-key` headers; deadline-aware long polling.
- **OpenAPI drift checked:** `python3 scripts/check_drift.py` verifies all 35 endpoints on the wire for both `Leap` and `AsyncLeap` and fails CI when the API specification drifts.

## Install

Requires Python 3.10 or later.

```sh
pip install leap-ai
```

## Quickstart

### 1. Discover flagship models without an API key (free)

```python
from leap_ai import Leap

with Leap(api_key=None) as leap:
    model = leap.public_models.retrieve("google/nano-banana-3")
    print(model["pricing"], model["input_schema"])
```

### 2. Quote first, then generate with flagship models

Create an API key at [app.tryleap.ai/go/api](https://app.tryleap.ai/go/api?utm_source=github&utm_medium=referral&utm_campaign=leap_python&utm_content=readme_key) and export `LEAP_API_KEY`.

```python
from pathlib import Path
from leap_ai import Leap

with Leap() as leap:
    # 1. Check the exact price first (free)
    quote = leap.quotes.create(
        model="google/nano-banana-3",
        input={
            "prompt": "A calm Swiss alpine lake with a wooden boathouse at dawn",
            "aspect_ratio": "16:9",
        },
    )
    print(f"Quoted price: ${quote['cost_usd']} USD")

    # 2. Run and wait for completion (failed runs cost $0)
    generation = leap.generations.run(
        model="google/nano-banana-3",
        input={
            "prompt": "A calm Swiss alpine lake with a wooden boathouse at dawn",
            "aspect_ratio": "16:9",
        },
    )

    # 3. Download output bytes without sending API credentials
    image_bytes = leap.generations.download_output(generation["output"][0])
    Path("lake.png").write_bytes(image_bytes)
```

### 3. Async video generation (`kling/kling-4.0`)

```python
import asyncio
from pathlib import Path
from leap_ai import AsyncLeap

async def main() -> None:
    async with AsyncLeap() as leap:
        generation = await leap.generations.run(
            model="kling/kling-4.0",
            input={
                "prompt": "Slow aerial pan over misty coastal cliffs at golden hour",
                "duration": 5,
                "aspect_ratio": "16:9",
            },
            timeout=300.0,
        )
        video_bytes = await leap.generations.download_output(generation["output"][0])
        Path("cliffs.mp4").write_bytes(video_bytes)

asyncio.run(main())
```

### 4. Upload local video or audio (3-step signed upload)

```python
from pathlib import Path
from leap_ai import Leap

with Leap() as leap:
    uploaded = leap.uploads.upload_media(
        Path("clip.mp4").read_bytes(),
        content_type="video/mp4",
        filename="clip.mp4",
    )
    print(uploaded["id"])  # file_...
```

### 5. Verify Standard Webhooks signatures

```python
import os
from leap_ai import verify_webhook_signature

verify_webhook_signature(
    payload=raw_request_body_bytes,
    headers=request.headers,
    secrets=os.environ["LEAP_WEBHOOK_SECRET"],
)
```

## Development and drift checks

```sh
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
python3 scripts/check_drift.py
pytest
```

To verify against the live OpenAPI specification:

```sh
python3 scripts/check_drift.py --live
```

## Related Leap repositories

- Packages: [PyPI `leap-ai`](https://pypi.org/project/leap-ai/) · [npm `@leap-ai/sdk`](https://www.npmjs.com/package/@leap-ai/sdk) · [npm `@leap-ai/cli`](https://www.npmjs.com/package/@leap-ai/cli)
- [Leap TypeScript SDK (`@leap-ai/sdk`)](https://github.com/leap-ai/leap-js)
- [Leap CLI (`@leap-ai/cli`)](https://github.com/leap-ai/cli) · [Homebrew tap](https://github.com/leap-ai/homebrew-tap)
- [Leap Agent Skills (Claude Code, Codex, Cursor)](https://github.com/leap-ai/skills)
- [App Templates (Next.js studio starter)](https://github.com/leap-ai/app-templates) · [Wallpapers AI](https://github.com/leap-ai/wallpapers-ai) · [Ambience (Chrome MV3)](https://github.com/leap-ai/ambience)
- [All Leap GitHub examples](https://www.tryleap.ai/docs/examples/github?utm_source=github&utm_medium=referral&utm_campaign=leap_python&utm_content=readme_examples)
- [Leap (tryleap.ai)](https://www.tryleap.ai?utm_source=github&utm_medium=referral&utm_campaign=leap_python&utm_content=readme_home) · [Leap SDK docs](https://www.tryleap.ai/docs/sdks?utm_source=github&utm_medium=referral&utm_campaign=leap_python&utm_content=readme_docs) · [Leap CLI docs](https://www.tryleap.ai/docs/cli?utm_source=github&utm_medium=referral&utm_campaign=leap_python&utm_content=readme_docs) · [Security policy](SECURITY.md) · [MIT License](LICENSE)
