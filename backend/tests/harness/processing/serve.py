"""A cluster for a browser: `uv run python -m tests.harness.processing.serve`.

It starts the harness with a fake Azure, prints what the web app and the browser test
(`frontend/e2e/report-processing.spec.ts`) need, and runs until Ctrl+C. The first PDF
sent to OCR is refused, every later one is read.

WARNING: for short tests only. The password and the signing secret are fixed and public, and
the fake Azure listens on every interface of this machine.
"""

import asyncio
import json
import sys

from tests.harness.processing.cluster import Cluster
from tests.harness.processing.fake_azure import FakeAzure, Reply
from tests.integration.conftest import INVITEE_PASSWORD

WEB_APP = "http://localhost:3100"


async def serve() -> None:
    async with (
        FakeAzure() as azure,
        Cluster(azure, env={"FDI_CORS_ORIGINS": json.dumps([WEB_APP])}) as cluster,
    ):
        azure.script("ocr", Reply(status=400))
        # The browser sends the login cookie to `localhost` only, whatever the port.
        port = cluster.api_port
        print(f"The web app:      NEXT_PUBLIC_API_URL=http://localhost:{port}\n"
              f"The browser test: E2E_BASE_URL={WEB_APP} E2E_EMAIL={cluster.email} "
              f"E2E_PASSWORD={INVITEE_PASSWORD}\nCtrl+C ends it.", flush=True)
        try:
            await asyncio.Event().wait()
        finally:
            azure.clear_script()  # unused if nobody uploaded anything


if __name__ == "__main__":
    try:
        asyncio.run(serve())
    except KeyboardInterrupt:
        sys.exit(0)
