"""Run from <new>/backend: uv run --no-sync python C:/rehearse232/rehearse.py <command>."""
import asyncio, json, sys, time
from contextlib import closing
from pathlib import Path

import httpx

sys.path.insert(0, str(Path.cwd()))
from tests.harness.processing.fake_azure import FakeAzure
from tests.harness.processing.report import REPORT_CIN, REPORT_PDF

HERE = Path(__file__).parent
API, EMAIL, PASSWORD = "http://127.0.0.1:19514", "admin@example.test", "correct-horse-battery-staple"


async def azure() -> None:
    async with FakeAzure() as fake:
        fake.delay("chat", 3)  # slow enough to stop a worker in the middle of `semantic`
        fake.delay("ocr", 5)
        env = (HERE / "base.env").read_text(encoding="utf-8")
        (HERE / "rehearsal.env").write_text(
            env + f"FDI_AZURE_DI_ENDPOINT={fake.url}\nFDI_GPT_ENDPOINT={fake.url}\n",
            encoding="utf-8")
        while True:
            print(f"{time.strftime('%H:%M:%S')} {fake.url} PDFs sent {fake.ocr_submits}, "
                  f"questions answered {len(fake.chat_calls)}, of these different "
                  f"{len(set(fake.chat_calls))}", flush=True)
            await asyncio.sleep(30)


def client() -> httpx.Client:
    api = httpx.Client(base_url=API, timeout=60)
    login = api.post("/auth/login", json={"email": EMAIL, "password": PASSWORD})
    login.raise_for_status()
    api.headers["Authorization"] = f"Bearer {login.json()['access_token']}"
    return api


def company(api: httpx.Client) -> str:
    saved = HERE / "company.txt"
    if not saved.exists():
        made = api.post("/api/v1/companies", json={
            "name": "Meridian Harness Components Limited", "cin": REPORT_CIN})
        made.raise_for_status()
        saved.write_text(made.json()["id"], encoding="utf-8")
    return saved.read_text(encoding="utf-8")


def upload(n: int, **form: str) -> None:
    """Report number n: every number is another PDF and another Fiscal year."""
    with closing(client()) as api:
        r = api.post(f"/api/v1/companies/{company(api)}/reports",
                     data={"fiscal_year": f"FY{1900 + 2 * n}-{1901 + 2 * n}", **form},
                     files={"file": ("report.pdf", REPORT_PDF + b"%% copy %d\n" % n,
                                     "application/pdf")})
        r.raise_for_status()
        print(r.json()["report"]["doc_id"])


def call(method: str, path: str, body: str = "null") -> None:
    with closing(client()) as api:
        r = api.request(method, path, json=json.loads(body))
        print(r.status_code, r.text[:2000])


if __name__ == "__main__":
    command, *args = sys.argv[1:]
    if command == "azure":
        asyncio.run(azure())
    elif command == "upload":
        upload(int(args[0]), **dict(a.split("=", 1) for a in args[1:]))
    elif command == "call":
        call(*args)
    else:
        raise SystemExit("azure | upload <n> [batch_id=...] | call <method> <path> [json]")
