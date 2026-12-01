"""Standalone repository: configuration, MeSH file discovery, dispatcher and main.py."""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from site_intelligence import ENGINE_VERSION
from site_intelligence.cli import main as dispatch
from site_intelligence.config import load_settings
from site_intelligence.normalization.terminology import MeshIndex
from site_intelligence.normalization.terminology.cli import discover_mesh_files
from site_intelligence.storage.database import resolve_db_path

REPO = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    """Run in an empty directory with no config file and no SITE_INTEL_* variables."""
    for var in ("SITE_INTEL_CONFIG", "SITE_INTEL_DB", "SITE_INTEL_DATA_DIR", "SITE_INTEL_MESH_DIR",
                "SITE_INTEL_MESH_SOURCE", "SITE_INTEL_TRANSPORT"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(tmp_path)
    return tmp_path


@pytest.fixture
def configured(isolated, monkeypatch):
    """A config file elsewhere, with relative paths — they must resolve from the file's directory."""
    project = isolated / "project"
    (project / "store" / "mesh" / "src").mkdir(parents=True)
    config = project / "custom.toml"
    config.write_text('[paths]\ndatabase = "store/si.sqlite3"\nmesh_index_dir = "store/mesh"\n'
                      'mesh_source_dir = "store/mesh/src"\n[ingestion]\ntransport = "curl"\nbatch_size = 50\n')
    monkeypatch.setenv("SITE_INTEL_CONFIG", str(config))
    return project


class TestConfig:
    def test_defaults_without_a_file(self, isolated):
        s = load_settings()
        assert s.config_file is None and s.transport == "auto"
        assert s.db_path == isolated / "data" / "site_intelligence.sqlite3"
        assert s.mesh_source_dir == isolated / "data" / "terminology" / "source"

    def test_file_paths_resolve_from_the_file(self, configured):
        s = load_settings()
        assert s.db_path == configured / "store" / "si.sqlite3"
        assert s.mesh_index_dir == configured / "store" / "mesh"
        assert (s.transport, s.batch_size) == ("curl", 50)
        assert resolve_db_path() == configured / "store" / "si.sqlite3"

    def test_environment_overrides_the_file(self, configured, monkeypatch, tmp_path):
        monkeypatch.setenv("SITE_INTEL_DB", str(tmp_path / "env.sqlite3"))
        monkeypatch.setenv("SITE_INTEL_TRANSPORT", "urllib")
        assert resolve_db_path() == tmp_path / "env.sqlite3"
        assert load_settings().transport == "urllib"

    def test_missing_config_file_is_an_error(self, isolated, monkeypatch):
        monkeypatch.setenv("SITE_INTEL_CONFIG", str(isolated / "nope.toml"))
        with pytest.raises(FileNotFoundError):
            load_settings()

    def test_repository_config_is_valid(self, isolated, monkeypatch):
        if not (REPO / "site_intelligence.toml").is_file():
            pytest.skip("no site_intelligence.toml in this checkout")
        monkeypatch.setenv("SITE_INTEL_CONFIG", str(REPO / "site_intelligence.toml"))
        s = load_settings()
        assert s.db_path == REPO / "data" / "site_intelligence.sqlite3"


class TestMeshDiscovery:
    def test_newest_descriptor_and_matching_supplement(self, tmp_path):
        for name in ("desc2025.xml", "desc2026.xml", "supp2025.xml.gz", "supp2026.xml", "readme.txt"):
            (tmp_path / name).write_text("x")
        desc, supp = discover_mesh_files(tmp_path)
        assert (desc.name, supp.name) == ("desc2026.xml", "supp2026.xml")
        assert discover_mesh_files(tmp_path / "empty") == (None, None)

    def test_build_without_arguments_uses_configured_folders(self, configured, capsys):
        source = configured / "store" / "mesh" / "src"
        shutil.copy(FIXTURES / "desc_sample.xml", source / "desc2026.xml")
        shutil.copy(FIXTURES / "supp_sample.xml", source / "supp2026.xml")
        assert dispatch(["mesh", "build"]) == 0
        index = MeshIndex.load(configured / "store" / "mesh" / "mesh_index_2026.json.gz")
        assert (index.mesh_version, index.meta["supplementary_count"]) == ("2026", 4)
        assert dispatch(["mesh", "build", "--no-supp"]) == 0
        index = MeshIndex.load(configured / "store" / "mesh" / "mesh_index_2026.json.gz")
        assert index.meta["supplementary_count"] == 0
        assert dispatch(["mesh", "match", "Ovarian cancer"]) == 0
        assert "D010051" in capsys.readouterr().out

    def test_build_with_nothing_downloaded_explains(self, configured, capsys):
        assert dispatch(["mesh", "build"]) == 2
        assert "desc" in capsys.readouterr().err


class TestEntryPoints:
    def test_dispatcher(self, isolated, capsys):
        assert dispatch([]) == 0 and "Groups" in capsys.readouterr().out
        assert dispatch(["--version"]) == 0 and ENGINE_VERSION in capsys.readouterr().out
        assert dispatch(["nonsense"]) == 2 and "unknown group" in capsys.readouterr().err
        assert dispatch(["config"]) == 0 and "built-in defaults" in capsys.readouterr().out
        assert dispatch(["db", "init"]) == 0
        assert (isolated / "data" / "site_intelligence.sqlite3").is_file()

    def test_main_py_runs(self, isolated):
        result = subprocess.run([sys.executable, str(REPO / "main.py"), "--version"],
                                capture_output=True, text=True, check=False)
        assert result.returncode == 0 and result.stdout.strip() == ENGINE_VERSION
