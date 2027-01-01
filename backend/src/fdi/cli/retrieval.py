"""`fdi-retrieval` console-script root: the command lives in retrieval's CLI
(`fdi.modules.retrieval.cli.main_retrieval`, R19.1). This root supplies the one
thing a module may not import: the worker's `fdi.run_step` task."""

from typing import Any

from fdi.modules.retrieval import cli


def _step_task() -> Any:
    # Imported here: importing the task module builds the Celery app.
    from fdi.workers.tasks import run_step_task

    return run_step_task


def main(argv: list[str] | None = None) -> None:
    cli.main_retrieval(argv, step_task=_step_task)


if __name__ == "__main__":
    main()
