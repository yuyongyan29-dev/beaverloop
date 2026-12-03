"""Use the same externally committed source at a benchmark checkpoint."""

from pathlib import Path

from self_improve.engine import Engine, editable
from self_improve.project import git
from self_improve.updates import refresh_trial


def fetch_revision(repo: Path, source: Path, revision: str) -> None:
    git(repo, "fetch", "-q", "--no-tags", "--no-recurse-submodules", "--", str(source), revision)


def revision_paths(source: Path, prior: str, revision: str) -> list[str]:
    parent = git(source, "merge-base", prior, revision).strip()
    if prior == revision or parent != prior:
        raise ValueError(f"Benchmark revision must advance the configured history: {revision}")
    paths = git(source, "diff", "--no-ext-diff", "--no-renames", "--name-only", "-z",
                prior, revision)
    return list(filter(None, paths.split("\0")))


def prepare_revisions(source, base, initial, schedule, settings, *, custom_project):
    prior = initial
    for event in schedule:
        if event is None or "revision" not in event:
            continue
        if not custom_project:
            raise ValueError("A revision event requires a custom --repo and frozen checks.")
        revision = event["revision"]
        for path in revision_paths(source, prior, revision):
            if not any(editable(path, settings, check, root=base) for check in settings["checks"]):
                raise ValueError(f"Benchmark revision changes a frozen or unapproved path: {path}")
        fetch_revision(base, source, revision)
        prior = revision


def handoff(engine: Engine, folder: Path, base: Path, revision: str) -> Engine:
    # At this controlled boundary every arm leaves its previous trial changes behind.
    # Resolve review state so the full arm can use the normal controller handoff.
    state = engine.load()
    for row in state["rounds"]:
        if row["status"] == "pending":
            engine.review(row["number"], None)
    fetch_revision(Path(state["repo"]), base, revision)
    return refresh_trial(engine, folder, revision)
