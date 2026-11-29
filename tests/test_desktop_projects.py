import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from session_migrate.desktop_projects import (
    NEW_PROJECT,
    default_project,
    desktop_projects,
    ensure_project,
    matching_project,
    source_folders,
)
from session_migrate.errors import SessionMigrateError


def put(config, key, *uris, **extra):
    config.mkdir(exist_ok=True)
    values = {
        "id": key,
        "name": f"Project {key}",
        "projectResources": {"resources": [{"folderUri": uri} for uri in uris]},
    }
    (config / f"{key}.json").write_text(json.dumps({**values, **extra}))


def test_default_matches_real_path_and_longest_registered_folder(tmp_path):
    config = tmp_path / "registry"
    outer, other = tmp_path / "Projects", tmp_path / "Research 脚本"
    inner = outer / "nested"
    inner.mkdir(parents=True)
    other.mkdir()
    link = tmp_path / "symlink"
    link.symlink_to(other, target_is_directory=True)
    put(config, "outer", outer.as_uri(), other.as_uri(), other.as_uri())
    put(config, "inner", inner.as_uri())
    put(config, "no-folder")
    projects = desktop_projects(config)
    assert set(projects) == {"inner", "outer", "no-folder"}
    assert projects["outer"].workspace_uris == (outer.as_uri(), other.as_uri())
    assert default_project(projects, link / "child") == "outer"
    assert default_project(projects, inner / "child") == "inner"
    assert default_project(projects, outer) == "outer"
    assert default_project(projects, tmp_path / "Projects-elsewhere") == ""
    assert default_project(projects, None) == default_project(projects, Path("relative")) == ""
    put(config, "alias", inner.as_uri())
    assert default_project(desktop_projects(config), inner / "child") == ""


@pytest.mark.parametrize(
    "uri",
    [
        "ssh://example/root",
        "file://server/share",
        "file:relative",
        "file:////server/share",
        "file:///root/../other",
        "file:///aa%00bb",
        "file:///dir?q=1",
        "file:///bad%X",
        "file:///bad\tname",
    ],
)
def test_ineligible_config_does_not_expose_mixed_project(tmp_path, uri):
    put(tmp_path, "mixed", tmp_path.as_uri(), uri)
    put(tmp_path, "safe", tmp_path.as_uri())
    assert set(desktop_projects(tmp_path)) == {"safe"}


def test_skip_remote_untrusted_and_malformed_files(tmp_path):
    config = tmp_path / "registry"
    put(config, "safe", tmp_path.as_uri())
    put(config, "cloud", tmp_path.as_uri(), sidecar={"sidecarId": "synthetic"})
    put(config, "mismatch", tmp_path.as_uri(), id="another")
    put(config, "outside-of-project", tmp_path.as_uri())
    put(config, "unsupported", projectResources={"resources": [{"remoteRepository": {}}]})
    put(config, "nonlist", projectResources={"resources": "invalid"})
    (config / "broken.json").write_text("{")
    (config / "link.json").symlink_to(config / "safe.json")
    (config / "huge.json").write_text(" " * (1024 * 1024 + 1))
    linked = tmp_path / "linked"
    linked.symlink_to(config, target_is_directory=True)
    assert desktop_projects(linked) == desktop_projects(tmp_path / "missing") == {}
    assert list(desktop_projects(config)) == ["safe"]


def test_project_import_exact_roots_and_ambiguity(tmp_path):
    config = tmp_path / "registry"
    outer, inner = tmp_path / "p", tmp_path / "p/nested"
    inner.mkdir(parents=True)
    put(config, "parent", outer.as_uri())
    assert matching_project(desktop_projects(config), "c", (str(inner),)) == NEW_PROJECT
    put(config, "multi", inner.as_uri(), outer.as_uri())
    roots = (str(outer), str(inner))
    assert ensure_project(config, "c", "original", roots).project_id == "multi"
    put(config, "another", outer.as_uri(), inner.as_uri())
    assert matching_project(desktop_projects(config), "c", roots) == NEW_PROJECT
    with ThreadPoolExecutor(4) as workers:
        results = list(
            workers.map(lambda _: ensure_project(config, "c", "嵌套项目", roots), range(4))
        )
    assert len(set(results)) == 1
    project = results[0]
    assert project.name == "嵌套项目"
    assert project.workspace_uris == (outer.as_uri(), inner.as_uri())
    path = config / (project.project_id + ".json")
    data = json.loads(path.read_text())
    data.update(name="Native rename", settings={"userPreference": "custom"})
    path.write_text(json.dumps(data))
    assert ensure_project(config, "c", "another name", roots).name == "Native rename"
    assert json.loads(path.read_text()) == data


def test_unavailable_directories_and_projects_without_roots(tmp_path):
    config, missing = tmp_path / "registry", tmp_path / "missing"
    invalid = ("ssh://example/folder", str(missing))
    assert source_folders(invalid) == ((), 2)
    put(config, "exists", tmp_path.as_uri())
    roots = (str(tmp_path), *invalid)
    assert matching_project(desktop_projects(config), "one", roots) == NEW_PROJECT
    partial = ensure_project(config, "one", "Shared name", roots)
    folderless = ensure_project(config, "two", "Shared name", ())
    assert partial.project_id != folderless.project_id
    assert partial.workspace_uris == (tmp_path.as_uri(),)
    assert folderless.workspace_uris == ()
    assert not missing.exists()
    path = config / (partial.project_id + ".json")
    path.write_bytes(b"invalid user data")
    with pytest.raises(SessionMigrateError):
        ensure_project(config, "one", "Shared name", roots)
    assert path.read_bytes() == b"invalid user data"
