"""`fdi-admin` console-script root: the command lives in identity's CLI
(`fdi.modules.identity.cli`, Task 19, R19.1)."""

from fdi.modules.identity import cli


def main(argv: list[str] | None = None) -> None:
    cli.main(argv)


if __name__ == "__main__":
    main()
