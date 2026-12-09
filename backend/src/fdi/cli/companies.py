"""`fdi-companies` console-script root: the command lives in companies's CLI
(`fdi.modules.companies.cli`, Task 19, R19.1)."""

from fdi.modules.companies import cli


def main(argv: list[str] | None = None) -> None:
    cli.main(argv)


if __name__ == "__main__":
    main()
