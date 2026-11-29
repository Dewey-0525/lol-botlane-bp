"""Copy the actual candidate into a NEW isolated runtime without rewriting it."""
import difflib
from pathlib import Path
import shutil

from scripts.probe_kr_build_source import REPO_ROOT


def patched_sources(root=REPO_ROOT):
    """Use the actual candidate code; validation must not repair it in memory."""
    return {name: (root / name).read_text()
            for name in ("app.py", "bp_engine.py", "templates/index.html")}


def prepare_runtime(destination, root=REPO_ROOT):
    destination = Path(destination).resolve()
    if destination == REPO_ROOT or REPO_ROOT in destination.parents:
        raise ValueError("runtime copy must be outside the repository")
    destination.mkdir(parents=True, exist_ok=False)
    # An allowlist prevents accidentally copying credentials, git metadata,
    # production data or active cloud/deployment workflows into the trial.
    for name in ("champion_aliases.py", "champion_tags.py", "test_api.py", "wsgi.py", "requirements.txt", "update_data.py", "pre_fetch.py"):
        shutil.copyfile(root / name, destination / name)
    for name in ("scripts", "scraper", "templates", "tests"):
        shutil.copytree(root / name, destination / name, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    # Copy assets so new official portraits can be added inside the trial
    # without any write path back to production static files.
    shutil.copytree(root / "static", destination / "static")
    (destination / "data").mkdir()
    patch = []
    for name, source in patched_sources(root).items():
        (destination / name).write_text(source)
        patch.extend(difflib.unified_diff((root / name).read_text().splitlines(True), source.splitlines(True),
                                        fromfile="a/" + name, tofile="b/" + name))
    (destination / "runtime.patch").write_text("".join(patch))
    return destination
