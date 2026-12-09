"""`fdi-audit` console-script root: the command lives in audit's CLI
(`fdi.modules.audit.cli`, Task 19, R19.1)."""

from fdi.modules.audit import cli


def main(argv: list[str] | None = None) -> None:
    cli.main(argv)


if __name__ == "__main__":
    main()
