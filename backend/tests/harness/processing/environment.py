"""The environment of the product's containers: no real service is in reach."""

from collections.abc import Mapping

from tests.conftest import TEST_SIGNING_SECRET

# Where the working tree is mounted. `src` comes first on PYTHONPATH, so it wins
# over the copy of `fdi` installed in the image.
WORK = "/work/backend"

# The shortest the product allows; its default is 120.
STEP_LEASE_SECONDS = 30


def product_env(azure_url: str, extra: Mapping[str, str]) -> dict[str, str]:
    """The whole environment of a product container. No .env file is read, and every
    outside service is either the fake or off. `extra` may change any other setting."""
    services = {
        "FDI_AZURE_DI_ENDPOINT": azure_url, "FDI_AZURE_DI_KEY": "fake",
        "FDI_GPT_ENDPOINT": azure_url, "FDI_GPT_KEY": "fake",
        "HARNESS_VECTORS_URL": f"{azure_url}/vectors",
        # Empty is off (fdi.core.config).
        "FDI_LANGFUSE_HOST": "", "FDI_LANGFUSE_PUBLIC_KEY": "", "FDI_LANGFUSE_SECRET_KEY": "",
        "FDI_SENTRY_DSN": "", "FDI_ATLAS_ENDPOINT": "", "FDI_ATLAS_API_KEY": "",
        "FDI_MILVUS_URI": "",
        # Importing pymilvus loads the nearest .env.
        "PYTHON_DOTENV_DISABLED": "1",
        "FDI_DATABASE_URL": "postgresql+asyncpg://fdi:fdi@postgres:5432/fdi",
        "FDI_BROKER_URL": "amqp://fdi:fdi@rabbitmq:5672/%2F",
        "FDI_RESULT_BACKEND": "redis://redis:6379/0",
        "FDI_S3_ENDPOINT": "minio:9000", "FDI_S3_PUBLIC_ENDPOINT": "minio:9000",
        "FDI_S3_ACCESS_KEY": "minioadmin", "FDI_S3_SECRET_KEY": "minioadmin",
    }
    if fixed := sorted(services.keys() & extra.keys()):
        raise ValueError(f"a scenario cannot change {fixed}: no test may reach a real service")
    return {
        "PYTHONPATH": f"{WORK}/src:{WORK}",
        "FDI_AUTH_SECRET": TEST_SIGNING_SECRET,
        # The default schema names no concepts, so nothing would be mapped and
        # the mapping step would never call the model.
        "FDI_EXTRACTION_SCHEMA_PATH": "/app/docs/architecture/field-extraction-schema.v4_3.json",
        "FDI_AGENT_LEASE_SECONDS": "10",
        "FDI_STEP_LEASE_SECONDS": str(STEP_LEASE_SECONDS),
        **extra, **services,
    }
