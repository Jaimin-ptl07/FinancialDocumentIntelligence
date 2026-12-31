"""The deploy steps of docker/compose.yml's `migrate`, and the cluster's Invitee.

Each step is the command's own entry point. One process runs them all: started
one by one, each would spend most of its time importing the product again.
"""

import sys

from alembic.config import main as alembic

from fdi.cli.admin import main as fdi_admin
from fdi.cli.agent import main as fdi_agent


def main(email: str, password: str) -> None:
    for name, command, *arguments in (
        ("alembic", alembic, "upgrade", "head"),
        ("fdi-agent", fdi_agent, "setup-checkpoints"),
        ("fdi-agent", fdi_agent, "seed-registry"),
        ("fdi-admin", fdi_admin, "create-user", "--email", email, "--password", password),
    ):
        sys.argv = [name, *arguments]
        try:
            command()
        except SystemExit as done:
            if done.code:
                raise


if __name__ == "__main__":
    main(*sys.argv[1:])
