"""Tests for Git mirror management."""

import asyncio
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import git
import pytest

from prism.core.git_mirror import (
    ChangedFile,
    GitMirror,
    _trim_patch_bundle,
    detect_language,
    compute_content_hash,
)


class TestDetectLanguage:
    def test_python(self):
        assert detect_language("src/app.py") == "python"

    def test_no_language(self):
        assert detect_language("README") is None


class TestComputeContentHash:
    def test_string_hash(self):
        h = compute_content_hash("hello")
        assert len(h) == 64

    def test_bytes_hash(self):
        h = compute_content_hash(b"hello")
        assert len(h) == 64

    def test_consistent_hash(self):
        assert compute_content_hash("hello") == compute_content_hash("hello")

    def test_different_inputs_different_hash(self):
        assert compute_content_hash("hello") != compute_content_hash("world")


def test_patch_bundle_prioritizes_source_and_reports_real_paths():
    raw = (
        "diff --git a/data/contacts.json b/data/contacts.json\n"
        "--- a/data/contacts.json\n+++ b/data/contacts.json\n"
        + "".join(f'+  "contact-{index}": {{"region": "eu"}}\n' for index in range(80))
        + "diff --git a/src/registry.py b/src/registry.py\n"
        "--- a/src/registry.py\n+++ b/src/registry.py\n"
        "@@ -1,2 +1,3 @@\n def load_contacts():\n+    return read_contacts()\n"
        + "diff --git a/tests/test_registry.py b/tests/test_registry.py\n"
        "--- a/tests/test_registry.py\n+++ b/tests/test_registry.py\n"
        "@@ -1 +1,2 @@\n+def test_loads_contacts(): pass\n"
    )

    bundle = _trim_patch_bundle(
        raw,
        max_files=3,
        max_chars_per_file=1000,
        max_chars=1500,
    )

    assert "diff --git a/src/registry.py b/src/registry.py" in bundle.text
    assert "diff --git a/tests/test_registry.py b/tests/test_registry.py" in bundle.text
    assert "diff --git a/data/contacts.json b/data/contacts.json" in bundle.text
    assert bundle.truncated_files == ["data/contacts.json"]
    assert bundle.omitted_files == []
    assert bundle.total_chars <= 1500


class TestGitMirror:
    """Test Git mirror operations with a local test repository."""

    def test_mirror_path_property(self, mock_git_repo):
        mirror = GitMirror(
            "test-repo-id", mock_git_repo, Path(mock_git_repo) / "mirror", allow_local=True
        )
        assert mirror.mirror_path == Path(mock_git_repo) / "mirror"

    def test_exists_false_for_nonexistent(self, tmp_path):
        mirror = GitMirror("nonexistent", str(tmp_path / "fake"), tmp_path / "fake-mirror")
        assert not mirror.exists

    @pytest.mark.asyncio
    async def test_cleanup_closes_repository_before_removing_mirror(
        self, mock_git_repo, tmp_path
    ):
        mirror = GitMirror(
            "cleanup-test", mock_git_repo, tmp_path / "mirror", allow_local=True
        )
        await mirror.get_head_sha()

        mirror.cleanup()

        assert not mirror.mirror_dir.exists()

    @pytest.mark.asyncio
    async def test_blocking_operations_run_off_loop_and_serialize(self, tmp_path):
        mirror = GitMirror("threaded", "unused", tmp_path / "mirror")
        loop_thread = threading.get_ident()
        worker_threads: list[int] = []
        active = 0
        max_active = 0
        guard = threading.Lock()

        def operation() -> int:
            nonlocal active, max_active
            with guard:
                active += 1
                max_active = max(max_active, active)
                worker_threads.append(threading.get_ident())
            time.sleep(0.05)
            with guard:
                active -= 1
            return 42

        results = await asyncio.gather(
            mirror._run_blocking(operation),
            mirror._run_blocking(operation),
        )

        assert results == [42, 42]
        assert all(thread != loop_thread for thread in worker_threads)
        assert max_active == 1

    @pytest.mark.asyncio
    async def test_clone_and_get_head_sha(self, mock_git_repo):
        """Test cloning a repository and getting the HEAD SHA."""
        mirror_dir = mock_git_repo + "-mirror"
        mirror = GitMirror("test-clone", mock_git_repo, Path(mirror_dir), allow_local=True)

        # Clone happens on first access
        sha = await mirror.get_head_sha()
        assert len(sha) == 40  # Full SHA-1 hex

        assert mirror.exists

    @pytest.mark.asyncio
    async def test_source_snapshot_size_uses_git_blobs_at_the_commit(
        self, mock_git_repo, tmp_path
    ):
        source = git.Repo(mock_git_repo)
        head = source.head.commit.hexsha
        expected_bytes = len(source.head.commit.tree["app.py"].data_stream.read())
        mirror = GitMirror(
            "test-source-size", mock_git_repo, tmp_path / "mirror", allow_local=True
        )
        await mirror.fetch()

        (Path(mock_git_repo) / "app.py").write_text("uncommitted data" * 1000)
        measured = await mirror.measure_source_snapshot(head)

        assert measured.byte_count == expected_bytes
        assert measured.file_count == 1

    @pytest.mark.asyncio
    async def test_mirror_storage_includes_persistent_git_history(
        self, mock_git_repo, tmp_path
    ):
        mirror = GitMirror(
            "test-mirror-size", mock_git_repo, tmp_path / "mirror", allow_local=True
        )
        head = await mirror.get_head_sha()
        source_size = await mirror.measure_source_snapshot(head)

        mirror_size = await mirror.measure_mirror_storage()

        assert mirror_size.byte_count > source_size.byte_count
        assert any(path.name in {"HEAD", "config"} for path in (tmp_path / "mirror" / ".git").iterdir())

    @pytest.mark.asyncio
    async def test_source_snapshot_size_rejects_non_commit_identifiers(self, tmp_path):
        mirror = GitMirror("test-size-validation", "unused", tmp_path / "mirror")

        with pytest.raises(ValueError, match="Invalid commit SHA"):
            await mirror.measure_source_snapshot("HEAD")

    @pytest.mark.asyncio
    async def test_get_commit_info(self, mock_git_repo):
        """Test getting commit metadata."""
        mirror_dir = mock_git_repo + "-mirror"
        mirror = GitMirror("test-commit", mock_git_repo, Path(mirror_dir), allow_local=True)

        sha = await mirror.get_head_sha()
        info = await mirror.get_commit_info(sha)

        assert info["sha"] == sha
        assert info["message"] == "Initial commit"
        assert info["author_name"] == "Test User"
        assert info["stats_additions"] >= 1

    @pytest.mark.asyncio
    async def test_analyze_structure(self, mock_git_repo):
        """Test repository structure analysis."""
        mirror_dir = mock_git_repo + "-mirror"
        mirror = GitMirror("test-structure", mock_git_repo, Path(mirror_dir), allow_local=True)

        sha = await mirror.get_head_sha()
        structure = await mirror.analyze_structure(sha)

        assert structure.commit_sha == sha
        assert "app.py" in structure.file_paths
        assert "python" in structure.languages
        assert structure.languages["python"] >= 1

    @pytest.mark.asyncio
    async def test_get_file_content(self, mock_git_repo):
        """Test reading file content at a commit."""
        mirror_dir = mock_git_repo + "-mirror"
        mirror = GitMirror("test-content", mock_git_repo, Path(mirror_dir), allow_local=True)

        sha = await mirror.get_head_sha()
        content = await mirror.get_file_content("app.py", sha)
        assert content is not None
        assert "hello" in content.lower()

    @pytest.mark.asyncio
    async def test_get_file_content_nonexistent(self, mock_git_repo):
        """Test reading a non-existent file returns None."""
        mirror_dir = mock_git_repo + "-mirror"
        mirror = GitMirror("test-missing", mock_git_repo, Path(mirror_dir), allow_local=True)

        content = await mirror.get_file_content("nonexistent.py", "HEAD")
        assert content is None

    @pytest.mark.asyncio
    async def test_get_recent_commits(self, mock_git_repo):
        """Test getting recent commit history."""
        mirror_dir = mock_git_repo + "-mirror"
        mirror = GitMirror("test-history", mock_git_repo, Path(mirror_dir), allow_local=True)

        commits = await mirror.get_recent_commits(limit=10)
        assert len(commits) >= 1
        assert commits[0]["message"] == "Initial commit"

    @pytest.mark.asyncio
    async def test_get_file_content_lines(self, mock_git_repo):
        """Test reading specific line ranges."""
        mirror_dir = mock_git_repo + "-mirror"
        mirror = GitMirror("test-lines", mock_git_repo, Path(mirror_dir), allow_local=True)

        lines = await mirror.get_file_content_lines("app.py", 1, 3, "HEAD")
        assert len(lines) <= 3

    @pytest.mark.asyncio
    async def test_get_default_branch(self, mock_git_repo):
        """Test detecting the default branch."""
        mirror_dir = mock_git_repo + "-mirror"
        mirror = GitMirror("test-branch", mock_git_repo, Path(mirror_dir), allow_local=True)

        branch = await mirror.get_default_branch()
        assert branch in ("master", "main")

    @pytest.mark.asyncio
    async def test_fetch_uses_validated_local_remote_for_incremental_updates(self, mock_git_repo):
        """The direct-URL fetch path must retain existing local mirror workflows."""
        import git

        mirror_dir = mock_git_repo + "-fetch-mirror"
        mirror = GitMirror("test-fetch", mock_git_repo, Path(mirror_dir), allow_local=True)
        await mirror.get_head_sha()

        source = git.Repo(mock_git_repo)
        (Path(mock_git_repo) / "app.py").write_text("print('updated')\n")
        source.index.add(["app.py"])
        source.index.commit("Second commit")
        expected_sha = source.head.commit.hexsha

        await mirror.fetch()
        assert await mirror.get_head_sha(source.active_branch.name) == expected_sha

    @pytest.mark.asyncio
    async def test_default_branch_refresh_tracks_remote_head_change(self, mock_git_repo, tmp_path):
        source = git.Repo(mock_git_repo)
        mirror = GitMirror(
            "test-default-refresh", mock_git_repo, tmp_path / "mirror", allow_local=True
        )
        original = await mirror.get_default_branch()
        assert original == source.active_branch.name

        source.git.checkout("-b", "trunk")
        await mirror.fetch()

        assert await mirror.get_default_branch() == "trunk"
        assert mirror._repo.git.symbolic_ref("refs/remotes/origin/HEAD") == (
            "refs/remotes/origin/trunk"
        )

    @pytest.mark.asyncio
    async def test_default_branch_does_not_publish_an_unfetched_target(
        self, mock_git_repo, tmp_path
    ):
        mirror = GitMirror(
            "test-default-missing", mock_git_repo, tmp_path / "mirror", allow_local=True
        )
        await mirror.get_head_sha()
        real_repo = mirror._repo
        git_command = SimpleNamespace(
            ls_remote=Mock(return_value=f"ref: refs/heads/missing\tHEAD\n{'a' * 40}\tHEAD\n"),
            symbolic_ref=Mock(),
        )
        mirror._repo = SimpleNamespace(
            git=git_command,
            commit=real_repo.commit,
            remotes=real_repo.remotes,
        )

        assert await mirror.get_default_branch() is None
        assert all(len(call.args) == 1 for call in git_command.symbolic_ref.call_args_list)

    @pytest.mark.asyncio
    async def test_branch_discovery_survives_default_head_probe_failure(
        self, mock_git_repo, tmp_path
    ):
        mirror = GitMirror(
            "test-default-failure", mock_git_repo, tmp_path / "mirror", allow_local=True
        )
        await mirror.get_head_sha()
        real_repo = mirror._repo
        git_command = SimpleNamespace(
            ls_remote=Mock(side_effect=git.GitCommandError("ls-remote", 1)),
            symbolic_ref=Mock(),
            for_each_ref=Mock(return_value="refs/heads/master\n"),
            rev_list=Mock(return_value="1"),
        )
        mirror._repo = SimpleNamespace(
            git=git_command,
            commit=real_repo.commit,
            remotes=real_repo.remotes,
        )

        discovery = await mirror.discover_branches()

        assert discovery.default_branch == "master"
        assert discovery.branches
        assert discovery.errors == []
        assert all(len(call.args) == 1 for call in git_command.symbolic_ref.call_args_list)

    @pytest.mark.asyncio
    async def test_branch_discovery_reuses_counts_for_unchanged_heads(
        self, mock_git_repo, tmp_path
    ):
        mirror = GitMirror(
            "test-count-cache", mock_git_repo, tmp_path / "mirror", allow_local=True
        )
        head = await mirror.get_head_sha()
        real_repo = mirror._repo
        git_command = Mock()
        git_command.for_each_ref.return_value = "refs/heads/master\n"
        mirror._repo = SimpleNamespace(
            git=git_command,
            commit=real_repo.commit,
            remotes=real_repo.remotes,
        )
        mirror._read_default_branch = lambda repo: None

        discovery = await mirror.discover_branches({"master": (head, 7)})
        branch = next(item for item in discovery.branches if item.name == "master")

        assert branch.commit_count == 7
        git_command.rev_list.assert_not_called()

    @pytest.mark.asyncio
    async def test_get_branch_ref_reads_one_remote_branch(self, mock_git_repo, tmp_path):
        mirror = GitMirror(
            "test-one-branch", mock_git_repo, tmp_path / "mirror", allow_local=True
        )
        head = await mirror.get_head_sha()

        branch = await mirror.get_branch_ref("master")

        assert branch.name == "master"
        assert branch.head_sha == head
        assert branch.commit_count == 1

    @pytest.mark.asyncio
    async def test_clone_keeps_history_without_checking_out_a_worktree(
        self, mock_git_repo, tmp_path
    ):
        mirror = GitMirror(
            "test-no-checkout", mock_git_repo, tmp_path / "mirror", allow_local=True
        )

        head = await mirror.get_head_sha()

        assert not (mirror.mirror_path / "app.py").exists()
        assert "hello" in (await mirror.get_file_content("app.py", head)).lower()
        assert len(await mirror.get_recent_commits(limit=10)) == 1

    @pytest.mark.asyncio
    async def test_branch_scoped_fetch_does_not_refresh_other_remote_refs(
        self, mock_git_repo, tmp_path
    ):
        source = git.Repo(mock_git_repo)
        mirror = GitMirror(
            "test-scoped-fetch", mock_git_repo, tmp_path / "mirror", allow_local=True
        )
        await mirror.get_head_sha()

        source.git.checkout("-b", "other")
        Path(source.working_tree_dir, "other.py").write_text("OTHER = 1\n", encoding="utf-8")
        source.index.add(["other.py"])
        source.index.commit("Other branch")
        source.git.checkout("-b", "target")
        Path(source.working_tree_dir, "target.py").write_text("TARGET = 1\n", encoding="utf-8")
        source.index.add(["target.py"])
        source.index.commit("Target branch")
        expected_sha = source.head.commit.hexsha

        await mirror.fetch(branches=["target"])

        assert await mirror.get_head_sha("target") == expected_sha
        with pytest.raises(git.GitCommandError):
            mirror._repo.git.show_ref("--verify", "refs/remotes/origin/other")

    @pytest.mark.asyncio
    async def test_changed_paths_and_bounded_hashes_skip_unchanged_files(
        self, mock_git_repo, tmp_path
    ):
        source = git.Repo(mock_git_repo)
        source_path = Path(source.working_tree_dir)
        (source_path / "stable.py").write_text("STABLE = 1\n", encoding="utf-8")
        (source_path / "changed.py").write_text("VALUE = 1\n", encoding="utf-8")
        source.index.add(["stable.py", "changed.py"])
        source.index.commit("Add stable and changed files")
        mirror = GitMirror(
            "test-changed-paths", mock_git_repo, tmp_path / "mirror", allow_local=True
        )
        base_sha = await mirror.get_head_sha()

        (source_path / "changed.py").write_text("VALUE = 2\n", encoding="utf-8")
        (source_path / "new file.py").write_text("NEW = 1\n", encoding="utf-8")
        source.index.add(["changed.py", "new file.py"])
        source.index.commit("Change one file and add another")
        head_sha = source.head.commit.hexsha
        await mirror.fetch(branches=[source.active_branch.name])

        changed = await mirror.get_changed_paths(base_sha, head_sha)
        hashes = await mirror.get_file_hashes(head_sha, ["changed.py"])

        assert set(changed) == {"changed.py", "new file.py"}
        assert set(hashes) == {"changed.py"}
        expected = source.head.commit.tree["changed.py"].data_stream.read()
        assert hashes["changed.py"] == compute_content_hash(expected)

    @pytest.mark.asyncio
    async def test_separate_mirror_instances_share_the_same_path_lock(self, tmp_path):
        mirror_path = tmp_path / "shared-mirror"
        first = GitMirror("first", "unused", mirror_path)
        second = GitMirror("second", "unused", mirror_path)
        loop_thread = threading.get_ident()
        worker_threads: list[int] = []
        active = 0
        max_active = 0
        guard = threading.Lock()

        def operation() -> int:
            nonlocal active, max_active
            with guard:
                active += 1
                max_active = max(max_active, active)
                worker_threads.append(threading.get_ident())
            time.sleep(0.05)
            with guard:
                active -= 1
            return 7

        results = await asyncio.gather(
            first._run_blocking(operation),
            second._run_blocking(operation),
        )

        assert results == [7, 7]
        assert all(thread != loop_thread for thread in worker_threads)
        assert max_active == 1
