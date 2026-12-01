"""Surprises that were found by reading the code, each pinned by a test.

Every test here failed against the agent as it was before the fix it
names. They are grouped by the promise that was being broken:

  * stdout carries the protocol and nothing else;
  * the allowed roots cover every path a client names;
  * a request ends when its command does, and can be cancelled;
  * a language server that died is replaced, and the server that runs
    is the one PATH names.
"""
import os
import signal
import stat
import subprocess
import time

import pytest

from scrutiny import AgentError, CANCELLED, PERMISSION_DENIED
from scrutiny.fixtures import GitRepo

PYTHON = 2


def _children(pid):
    out = subprocess.run(["pgrep", "-P", str(pid)], stdout=subprocess.PIPE)
    return [int(x) for x in out.stdout.split()]


def _stderr_has(instance, text, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if text in instance.stderr_text():
            return True
        time.sleep(0.05)
    return False


def _hover(instance, workspace, relpath="main.py", timeout=120):
    path = workspace.join(relpath)
    return instance.call("lsp.hover", {
        "workspacePath": workspace.path, "language": PYTHON,
        "filePath": path,
        "fileContent": workspace.read(relpath).decode(),
        "line": 2, "character": 7}, timeout=timeout)


# ---------------------------------------------------------------------
# stdout is the protocol
# ---------------------------------------------------------------------
def test_core_log_never_reaches_stdout(agent_factory, tmp_path,
                                       python_workspace, language_server):
    """An unusable core log must not turn into output on the RPC stream.

    The core library used to log to one fixed file in /tmp and, when it
    could not open it, to spdlog's default logger: stdout.
    """
    language_server(PYTHON)
    unusable = tmp_path / "a-directory"
    unusable.mkdir()
    instance = agent_factory(["--allow-root", str(tmp_path)],
                             env={"GITREVIEWCORE_LOG": str(unusable)})
    _hover(instance, python_workspace)
    assert instance.transport_error is None
    assert instance.alive()
    assert instance.call("meta.debug", {"padBytes": 2})["pad"] == "xx"
    assert _stderr_has(instance, "GITREVIEWCORE_LOG not usable")


def test_core_log_is_opt_in(agent_factory, tmp_path, python_workspace,
                            language_server):
    """Language-server traffic is logged only where the operator said."""
    language_server(PYTHON)
    fixed = "/tmp/gitreviewcore.log"
    before = os.stat(fixed).st_mtime_ns if os.path.exists(fixed) else None
    log = tmp_path / "core.log"
    instance = agent_factory(["--allow-root", str(tmp_path)],
                             env={"GITREVIEWCORE_LOG": str(log)})
    _hover(instance, python_workspace)
    assert log.stat().st_size > 0
    plain = agent_factory(["--allow-root", str(tmp_path)])
    _hover(plain, python_workspace)
    after = os.stat(fixed).st_mtime_ns if os.path.exists(fixed) else None
    assert after == before


def test_unknown_log_level_is_reported(agent_factory, tmp_path):
    instance = agent_factory(["--log", str(tmp_path / "a.log"),
                              "--log-level", "debgu"])
    assert instance.alive()
    assert _stderr_has(instance, "unknown log-level 'debgu'")


# ---------------------------------------------------------------------
# The roots cover every path
# ---------------------------------------------------------------------
@pytest.fixture
def fenced(agent_factory, tmp_path):
    """An agent allowed into `allowed/`, with repositories on both sides."""
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    (tmp_path / "outside").mkdir()
    inside = GitRepo(parent=str(allowed))
    inside.head_sha, _ = inside.build_default()
    outside = GitRepo(parent=str(tmp_path / "outside"))
    outside.head_sha, _ = outside.build_default()
    instance = agent_factory(["--allow-root", str(allowed),
                              "--git-exec-preset", "magit"])
    return instance, inside, outside


TYPED_GIT = ["git.headSha", "git.repoMetadata", "git.remotes",
             "git.branches", "git.commits", "git.aheadBehind",
             "git.checkoutBranch", "git.diffForCommit",
             "git.workingTreeDiff", "git.stagedDiff", "git.showFile",
             "git.diff", "git.isAncestor", "watch.head"]


@pytest.mark.parametrize("method", TYPED_GIT)
def test_repository_outside_the_roots_is_denied(fenced, method):
    instance, _, outside = fenced
    error = instance.call_expect_error(method, {"path": outside.path})
    assert error.code == PERMISSION_DENIED


def test_repository_inside_the_roots_still_works(fenced):
    instance, inside, _ = fenced
    assert instance.call("git.headSha",
                         {"path": inside.path})["headSha"] == inside.head_sha


def test_fetch_and_clone_outside_the_roots_are_denied(fenced, tmp_path):
    instance, inside, outside = fenced
    assert instance.call_expect_error(
        "git.fetch", {"repoPath": outside.path}).code == PERMISSION_DENIED
    for method in ("git.clone", "git.ensureRepository"):
        error = instance.call_expect_error(method, {
            "installDir": str(tmp_path / "outside" / "new"),
            "url": inside.path, "cloneURL": inside.path,
            "owner": "o", "repo": "r"})
        assert error.code == PERMISSION_DENIED, method
    assert not (tmp_path / "outside" / "new").exists()


LSP_METHODS = ["lsp.gotoDefinition", "lsp.findReferences", "lsp.hover",
               "lsp.documentSymbols", "lsp.workspaceSymbols",
               "lsp.foldingRange", "lsp.workspaceInfo", "lsp.tunnelOpen",
               "index.create"]


@pytest.mark.parametrize("method", LSP_METHODS)
def test_workspace_outside_the_roots_is_denied(fenced, method):
    instance, _, outside = fenced
    error = instance.call_expect_error(method, {
        "workspacePath": outside.path, "language": PYTHON,
        "filePath": outside.join("file.txt"), "fileContent": "x\n",
        "line": 0, "character": 0, "query": "x",
        "cacheDBPath": outside.join("idx.db")})
    assert error.code == PERMISSION_DENIED


def test_lsp_file_outside_the_roots_is_denied(fenced):
    instance, inside, outside = fenced
    error = instance.call_expect_error("lsp.gotoDefinition", {
        "workspacePath": inside.path, "language": PYTHON,
        "filePath": outside.join("file.txt"), "fileContent": "x\n",
        "line": 0, "character": 0})
    assert error.code == PERMISSION_DENIED


def test_remote_named_by_path_must_be_inside_the_roots(fenced):
    """`git ls-remote /elsewhere` reads the repository at /elsewhere."""
    instance, inside, outside = fenced
    for spelling in (outside.path, "file://" + outside.path,
                     os.path.relpath(outside.path, inside.path)):
        error = instance.call_expect_error(
            "git.exec", {"repoPath": inside.path,
                         "args": ["ls-remote", spelling]})
        assert error.code == PERMISSION_DENIED, spelling
    ok = instance.call("git.exec", {"repoPath": inside.path,
                                    "args": ["ls-remote", inside.path]})
    assert ok["exitCode"] == 0
    assert inside.head_sha in ok["stdout"]
    # A remote NAME is not a path, and a missing one is git's to report.
    named = instance.call("git.exec", {"repoPath": inside.path,
                                       "args": ["ls-remote", "origin"]})
    assert named["exitCode"] != 0


# ---------------------------------------------------------------------
# A request ends when its command does
# ---------------------------------------------------------------------
def _hook(repo, name, body):
    path = repo.join(".git/hooks/" + name)
    with open(path, "w") as handle:
        handle.write("#!/bin/sh\n" + body + "\n")
    os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR)


def test_background_process_does_not_hold_git_exec_open(fenced):
    """A hook that leaves something running must not delay the reply.

    The leftover inherits git's stdout; waiting for end-of-file on that
    pipe meant waiting for the leftover.
    """
    instance, inside, _ = fenced
    _hook(inside, "post-commit", "sleep 15 &")
    started = time.monotonic()
    result = instance.call("git.exec", {
        "repoPath": inside.path,
        "args": ["commit", "--allow-empty", "-m", "third"]}, timeout=30)
    assert result["exitCode"] == 0, result
    assert time.monotonic() - started < 8


def test_running_git_exec_can_be_cancelled(fenced):
    instance, inside, _ = fenced
    _hook(inside, "pre-commit", "sleep 15")
    request_id, wait = instance.call_async("git.exec", {
        "repoPath": inside.path,
        "args": ["commit", "--allow-empty", "-m", "never"]})
    time.sleep(1.0)
    started = time.monotonic()
    instance.cancel(request_id)
    with pytest.raises(AgentError) as caught:
        wait(10)
    assert caught.value.code == CANCELLED
    assert time.monotonic() - started < 5
    # And the agent is still serving.
    assert instance.call("git.headSha",
                         {"path": inside.path})["headSha"] == inside.head_sha


# ---------------------------------------------------------------------
# Language servers
# ---------------------------------------------------------------------
def test_dead_language_server_is_replaced(fresh_agent, python_workspace,
                                          language_server):
    """A crashed server used to make its session fail until reconnect."""
    language_server(PYTHON)
    assert _hover(fresh_agent, python_workspace) is not None
    servers = _children(fresh_agent.proc.pid)
    assert servers, "expected a language server child"
    assert fresh_agent.call("meta.stat")["lspSessions"] == 1
    for pid in servers:
        os.kill(pid, signal.SIGKILL)
    time.sleep(0.5)
    started = time.monotonic()
    result = _hover(fresh_agent, python_workspace)
    assert time.monotonic() - started < 60
    assert "add" in str(result)
    replacement = _children(fresh_agent.proc.pid)
    assert replacement and not set(replacement) & set(servers)
    assert fresh_agent.call("meta.stat")["lspSessions"] == 1


def test_server_on_path_wins_over_fixed_directories(agent_factory, tmp_path):
    """PATH says which copy of a tool to run; /usr/bin is the fallback."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake = bindir / "pylsp"
    fake.write_text("#!/bin/sh\nexec cat\n")
    fake.chmod(0o755)
    instance = agent_factory(
        ["--allow-root", str(tmp_path)],
        env={"PATH": str(bindir) + os.pathsep + os.environ.get("PATH", "")})
    tunnel = instance.tunnel_open(str(tmp_path), PYTHON)
    assert os.path.realpath(tunnel.server_path) == os.path.realpath(str(fake))
    tunnel.close()


def test_slow_language_queries_leave_workers_free(agent_factory, tmp_path):
    """Language queries wait on a server; they may not take every thread."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake = bindir / "pylsp"           # never answers `initialize`
    fake.write_text("#!/bin/sh\nexec sleep 40\n")
    fake.chmod(0o755)
    instance = agent_factory(
        ["--allow-root", str(tmp_path)],
        env={"PATH": str(bindir) + os.pathsep + os.environ.get("PATH", "")})
    waits = []
    for n in range(20):               # more than the pool has threads
        ws = tmp_path / ("ws%d" % n)
        ws.mkdir()
        waits.append(instance.call_async("lsp.hover", {
            "workspacePath": str(ws), "language": PYTHON,
            "filePath": str(ws / "a.py"), "fileContent": "x = 1\n",
            "line": 0, "character": 0})[1])
    time.sleep(1.0)
    started = time.monotonic()
    assert instance.call("meta.debug", {"padBytes": 2},
                         timeout=10)["pad"] == "xx"
    assert time.monotonic() - started < 5
