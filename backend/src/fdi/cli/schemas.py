"""`fdi-schemas` console-script root: the command lives in extraction's CLI
(`fdi.modules.extraction.cli`, Task 19, R19.1)."""

from fdi.modules.extraction import cli


def main(argv: list[str] | None = None) -> None:
    cli.main(argv)


if __name__ == "__main__":
    main()
