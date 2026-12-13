# scrutiny-agent developer's guide

This guide is for anyone working on the agent itself: adding a language
server, improving support for one that is already there, or adding a
method. It describes the code in this tree (agent 0.2.0, protocol 1)
and names the functions involved, so it reads best with the source open
alongside.

| If you would like to | A good place to start |
| --- | --- |
| Understand how the agent works | Part I, sections 1 to 6 |
| Work on git | [7. Git and libgit2](#7-git-and-libgit2) |
| Understand how language servers are run | [8. Language servers](#8-language-servers), [9. Server by server](#9-server-by-server) |
| Add a language server | [10. Adding a language server](#10-adding-a-language-server) |
| Improve an existing one | [11. Improving an existing server](#11-improving-an-existing-server) |
| Add a method | [12. Adding a method or a feature](#12-adding-a-method-or-a-feature) |
| Build, test, debug | [13. Build and test](#13-build-and-test), [14. Debugging](#14-debugging) |

A few neighbouring documents:

- [protocol.md](protocol.md) is the wire API and the authority on it.
  Where this guide and that file differ about the wire, that file is
  right and this guide has a mistake worth reporting.
- [user-manual.md](user-manual.md) covers configuration from the
  operator's side.
- `handoff/HANDOFF.md` holds the measurements and the open work list
  for the Emacs performance rework.

The agent is written in C++, and its tooling in Python, shell and Emacs
Lisp; the project stays within those. Its working habit, when something
looks wrong, is to write a test that shows it before changing the code,
and most of what this guide describes has a test of that kind behind
it.

---

# Part I: How the agent works

## 1. Architecture

### Components

| Directory | What it is |
| --- | --- |
| `agent/main.cpp` | The executable, a single translation unit of about 6,250 lines: framing, dispatch, lanes, the writer, path authorisation, the `git.exec` policy, tunnels, the credential broker and startup. |
| `core/` | GitReviewCore, a C++ library with a C API (`core/include/GitReviewCore.h`, prefix `grc_`): the LSP client, workspace preparation, the text-search fallback, the indexer, the SQLite caches, fs helpers and the HEAD watcher. Scrutiny's Mac app links the same library in-process. |
| `core/src/GitManipBridge.cpp` | A C API (prefix `gm_`) over gitmanip, used by the typed git methods. |
| `gitmanip/` | A C++23 wrapper over libgit2. |
| `emacs/` | The Emacs client. `scrutiny-agent.el` is the wire client, and the other files build on it. |
| `tests/` | `conformance/conformance.py` (the wire contract), `test_*.py` (the pytest behaviour suite) and `scrutiny/` (a stdlib-only Python client that both use). |
| `docker/`, `scripts/` | Release and host builds. |

The agent reaches the rest of the code through the two C APIs only.
Nothing in `agent/main.cpp` includes a C++ header from `core/` or
`gitmanip/`. That boundary is what lets the Mac app and the agent share
one core, so new work is best routed through the C APIs as well.

### Finding your way around `agent/main.cpp`

The file is arranged in sections, each introduced by a
`// ---- name ----` banner. In order:

| Section banner | What lives there |
| --- | --- |
| Diagnostics logger | `logWrite`, `logOn`, redaction |
| Priority lanes | `Lane`, `defaultLaneFor` |
| Frame size / cap, Base64 | `g_frameCap`, encoding helpers |
| Cancellation registry | `CancelRegistry`, `g_cancel` |
| Reading framed input | `readFrame` |
| Writer thread | `Writer` |
| Compression, Response path | `respondEnvelope`, `Responder` |
| git serialization | `GitGuard` |
| Methods | `handleHello`, the typed git handlers |
| Raw git utilities | `runProc`, `runGit`, `runGitEnv` |
| git.exec policy | `gitExecPermitted` and its tables, `handleGitExec` |
| Filesystem sandbox | `resolveRoot`, `resolveAndAuthorize`, the `fs.*` reads |
| Directory watches | `DirWatcher`, `fsBarrier` |
| fs metadata and writes | the rest of `fs.*` |
| LSP session manager | `lspSessionFor`, the `lsp.*` query handlers |
| LSP tunnel | `Tunnel`, `handleTunnelOpen`, `tunnelSend` |
| Workspace indexer, HEAD watch | `index.*`, `watch.*` |
| Credential broker | `CredBroker`, `runGitBrokered`, askpass mode |
| git.spawn | `handleGitSpawn`, `git.signal` |
| Agent-side DiffCache | `diffcache.*` |
| Paths a request names | `kPathParams`, `dispatch` |
| Work queue + worker pool | `WorkQueue`, `workerLoop` |
| Reader | `handleIncoming` |
| Startup options | `applyOption`, `prepareWorkspaceMain`, `main` |

### One process, one connection

```
            client (Scrutiny, Emacs)
                    |
     transport: ssh / tsh ssh host sh / kubectl exec / sh
                    |  stdin                      stdout ^
 +------------------v------------------------------------|---------+
 |  reader thread (main)                          writer thread    |
 |    readFrame -> handleIncoming                  3 lane queues,  |
 |      |  notifications: handled here             highest first   |
 |      |  requests: Job -> WorkQueue                    ^         |
 |      v                                                |         |
 |  WorkQueue: interactive | normal (8) | bulk (2)       |         |
 |      |                                                |         |
 |      v                                                |         |
 |  16 worker threads -- dispatch(method) -- Responder --+         |
 |      |          |            |                                  |
 |   gm_* (libgit2)  git subprocess   grc_lsp_* (LSPClient)        |
 |                                         |                       |
 |  per tunnel: stdin thread, stdout thread --(lsp.tunnelRecv)-----+
 |  DirWatcher thread (inotify) --------------(fs.changed)---------+
 |  HEAD watcher threads ---------------------(watch.headChanged)--+
 |  credential broker thread per brokered op -(cred.request)-------+
 +-----------------------------------------------------------------+
        |                 |                      |
      git             language servers        cmake (compile db)
```

The agent lives exactly as long as its connection. EOF on stdin is what
ends it. Between connections nothing carries over apart from files on
disk: the log, the caches and any generated compile databases.

### Properties the code relies on

A handful of properties hold throughout the agent, and a good deal of
the code leans on them. They are useful to keep in mind when adding
something new.

- stdout carries the protocol, and the writer thread is its only
  writer. Libraries and child processes are kept away from it, and a
  child's stdin is a pipe or `/dev/null` rather than the agent's own.
  This is why the core swaps out spdlog's default logger, which writes
  to stdout, as it loads (`LogInitializer` in `GitReviewCore.cpp`).
- Policy is in place before any thread starts. `g_allowedRoots`,
  `g_allowWrite`, `g_gitExecAllowed` and their companions are written
  in `main()` before the pool exists and read without locks from then
  on. A method that changed them at run time would need that
  arrangement rethought.
- Every path a client names is compared with the roots, either in the
  handler (`fs.*`, `git.exec`) or by the `kPathParams` table that
  `dispatch()` applies for everything else. Section 6 describes both.
- `capabilities` is complete. A method the process will not serve is
  left out of `meta.hello`, and clients route on that list.
- Reasons are passed along. Errors carry their cause and, where one
  exists, a suggestion (`lspInstallHint`). An answer of lesser quality
  says so (`source: "text"` together with a `note`).

### The life of one request

Following `git.headSha` from the wire and back gives a feel for how the
pieces meet:

1. The reader's `readFrame()` returns one JSON body.
2. `handleIncoming()` sees an `id` and a `method`, picks a lane
   (`defaultLaneFor`, or the request's own `lane`) and pushes a `Job`
   on `g_queue`.
3. A worker in `workerLoop()` takes the job, confirms it was not
   cancelled while it waited, and calls `dispatch()`.
4. `dispatch()` finds `git.headSha` in `kPathParams`, resolves and
   authorises `path`, and calls `dispatchAuthorized()` with the
   canonical path.
5. `handleHeadSha()` opens the repository through `gm_*`, reads HEAD
   and calls `rsp.result(...)`.
6. `respondEnvelope()` serialises the result, compresses and chunks it
   if needed, and queues frames on the writer under the request's lane.
7. The writer thread writes them to stdout.

## 2. Wire protocol

[protocol.md](protocol.md) has the full contract. This section shows
where each part of it lives in the code.

### Bootstrap

Before any frame is exchanged, the client places a binary and a config
on the host through the transport's shell, in six marker-terminated
steps (`__SCRA_PROBE__`, `__SCRA_ST__`, `__SCRA_INST__`,
`__SCRA_VERIFY__`, `__SCRA_CFG__`, `__SCRA_EXEC__`). That logic belongs
to the client (`scrutiny-agent.el`; a search for `__SCRA_` finds it).
The agent's part is `--version`, which prints `<version> proto <n>` and
is what the verify step looks at.

### Framing

Frames are `Content-Length: N\r\n\r\n` followed by N bytes of UTF-8
JSON, as in LSP.

| Direction | Code | Behaviour |
| --- | --- | --- |
| Reading | `readFrame()`, on the reader thread | The header name is matched case-insensitively. A header block without `Content-Length` is `FrameStatus::Malformed`; the reader answers with a null-id `INVALID_REQUEST` and continues. EOF alone ends the session, so that a stray login banner on a shell pipe is not mistaken for a closed transport. |
| Writing | `Writer::loop()` | Adds the header, and flushes after every frame. |

The frame cap is negotiated in `meta.hello`, kept between 64 and
256 KiB, with a default of 128 KiB (`g_frameCap`).

### Handshake

`handleHello()` checks the protocol version, records the frame cap and
whether the client accepts `deflate`, and builds the reply:

| Field | Source | Content |
| --- | --- | --- |
| `capabilities` | the list in `handleHello` | The methods served. `git.exec`, `git.spawn` and `git.signal` appear when the allowlist is non-empty, and the six `fs.*` write methods with `--allow-write`. |
| `features` | `kFeatures` | Behaviours inside methods, which a method list has no way to express. `fs.watch` and `fs.changed.ordered` are compiled in on Linux. |
| `fileSystemAccess`, `config` | `addHelloFacts` | Facts a client would otherwise spend a second round trip asking for. |

The hello reply itself is sent plain (`t_plainReply`). Compression is
switched on before the reply is queued, so a client that pipelines its
first request behind the hello receives a predictable encoding.

### Large and compressed responses

Every response leaves through `respondEnvelope()`:

- one that fits within the cap and is not compressed goes as a single
  frame;
- anything else goes as base64 `rpc.chunk` notifications (each holding
  at most `cap - 4096` bytes of base64), followed by a final
  `{ streamed: true, bytes }`, with `encoding: "deflate"` when the
  payload is a zlib stream.

With `deflate` negotiated, a response of 1024 bytes or more is
compressed (zlib level 4) and therefore chunked, even when it would
have fitted in one frame. Compression is skipped when it would save
less than about an eighth. Tunnel output is compressed per notification
from 512 bytes (`z: true`). Each compressed unit is a complete zlib
stream, so nothing depends on earlier state.

`dumpSafe()` serialises with invalid UTF-8 replaced by U+FFFD, which
means emitting a response does not throw on binary content. Methods
that carry exact bytes use base64 fields.

### Errors

The codes are `enum RpcError`, 1000 to 1007.

| Code | When it fits |
| --- | --- |
| `PERMISSION_DENIED` (1005) | Policy: outside the roots, a declined `git.exec` argument, writes disabled. Clients offer "allow this" when they see it, so it is best kept for policy alone. |
| `NOT_FOUND` (1001) | A path or id that does not exist; an unknown method. |
| `INVALID_REQUEST` (1002) | A missing or mistyped parameter; a malformed frame. |
| `GIT_FAILED` (1003), `LSP_FAILED` (1004) | The subsystem ran and reported a failure. |
| `CANCELLED` (1007) | The request was cancelled. |
| `INTERNAL` (1000) | Anything else, including an uncaught C++ exception in a handler, which `workerLoop` turns into `agent exception: <what>`. |

A non-zero git exit in `git.exec` comes back as a *result* rather than
an error, since the command did run.

## 3. Messaging model

Three kinds of message travel the connection, in both directions.

### Requests

A request has an `id`, a `method`, optional `params` and an optional
top-level `lane`. The `id` may be a number or a string; inside the
agent it is keyed by its JSON dump (`idKey`). The reader turns each
request into a `Job` and pushes it on the work queue, leaving the work
itself to the pool.

A client is free to send any number of requests without waiting.
Replies return in completion order and are matched by `id`. There is no
batch method, because a burst of frames already serves as one.

### Notifications the agent receives

These have no `id` and receive no reply. They are handled on the reader
thread, in arrival order, and that placement is deliberate: their order
is the order on the wire.

| Notification | Handler | Why it runs on the reader |
| --- | --- | --- |
| `$/cancelRequest` | `g_cancel.cancel` | so it can overtake queued work |
| `lsp.tunnelSend` | `tunnelSend()` | arrival order is the byte order |
| `index.cancel` | sets the indexer's flag | so it does not queue behind the run it cancels |
| `watch.stop` | `stopWatch()` | it is cheap |

Other notifications are ignored. Since anything handled here holds up
the whole connection while it runs, a new handler in this spot is best
kept brief. `tunnelSend` is the one that does wait, on purpose: when a
tunnel's 8 MiB input queue is full it pauses the reader, which slows a
client that is outrunning the server.

### Notifications the agent sends

These are queued on the interactive lane, so they do not sit behind a
bulk response. `rpc.chunk` is the exception and travels on its
request's lane.

| Notification | Sent from | Meaning |
| --- | --- | --- |
| `rpc.chunk` | the responding worker | a piece of a large or compressed response |
| `lsp.tunnelRecv` | the tunnel's stdout thread | bytes from a language server or a `git.spawn` command |
| `lsp.tunnelClosed` | the tunnel's stdout thread, or `tunnelSend` for an unknown id | the process ended |
| `fs.changed` | the DirWatcher thread | a watched directory changed |
| `cred.request` | a credential broker thread | git is asking for a secret |
| `watch.headChanged` | a HEAD watcher thread | `.git/HEAD` was rewritten |
| `index.progress` | the worker running `index.run` | indexing progress |

### What is ordered

- Tunnel bytes keep their order in both directions. One reader thread
  enqueues sends, one stdin thread per tunnel drains them, one stdout
  thread per tunnel produces receives, and a single writer serialises
  frames.
- `fs.changed` arrives before the reply that caused it. A handler that
  changes the filesystem calls `fsBarrier()` before `rsp.result(...)`.
  The barrier has the watcher drain inotify and queue its
  notifications, on the interactive lane, ahead of the reply. This
  covers `fs.*` writes, `git.exec` and the close of a `git.spawn`. It
  is available on Linux, and the barrier stops waiting after 500 ms
  without saying so.
- Beyond those two, order is not defined. Two requests may run and
  reply in either order, so a client that needs B to follow A waits for
  A first.

### The credential round trip

This is the one place where the agent asks the client a question.

```
client                       agent                    git / ssh
  | git.fetch {authOpId}      |                          |
  |-------------------------->| start CredBroker (unix   |
  |                           | socket in $TMPDIR)       |
  |                           | run git with GIT_ASKPASS |
  |                           | = this binary ---------->|
  |                           |                          | needs a password:
  |                           |<-- exec agent "<prompt>" |
  |                           |    connects to socket    |
  | cred.request {credId,     |                          |
  |   prompt, authOpId}       |                          |
  |<--------------------------|                          |
  | cred.provide {credId,     |                          |
  |   value}                  |                          |
  |-------------------------->| value -> askpass child   |
  |                           |   -> stdout ------------>|
  | result                    |<------------ git exits --|
  |<--------------------------|                          |
```

- `cred.provide` defaults to the interactive lane, since a worker is
  waiting on it.
- The broker waits 120 seconds for an answer.
- The same binary serves as the askpass helper. `main()` looks for
  `SCRUTINY_CRED_SOCK` with exactly one argument before it parses
  anything else.

## 4. Execution model

### Threads

| Thread | Count | What it does |
| --- | --- | --- |
| reader | 1 (the main thread) | `readFrame`, `handleIncoming` |
| workers | 16 (`kPoolSize`) | `workerLoop` -> `dispatch` |
| writer | 1 | the only writer of stdout |
| tunnel stdin, tunnel stdout | 2 per open tunnel | pipe a child process |
| DirWatcher | 0 or 1 | inotify, started with the first watch |
| HEAD watcher | 1 per `watch.head` | in `core/src/fs/HeadWatcher.cpp` |
| credential broker | 1 per brokered git operation | accepts the askpass child |
| LSPClient reader | 1 per query-path server | in `core/src/lsp/Process.cpp` |

### Lanes

`WorkQueue` holds three FIFO queues. A worker takes the first runnable
job from the highest-priority lane that has a free slot
(`takeRunnableLocked`).

| Lane | Slots | Default for |
| --- | --- | --- |
| interactive | 16 (the pool) | everything not listed below |
| normal | 8 | `git.exec`, `lsp.tunnelOpen`, `meta.debug`, `cred.selftest` |
| bulk | 2 | `index.run`, `git.clone`, `git.fetch`, `git.ensureRepository` |

`defaultLaneFor()` assigns the default, and a request's top-level
`lane` overrides it.

One more limit cuts across the lanes: up to `kLspSlots` (6) language
queries run at once. They stay on the interactive lane, and a query
that finds no slot free is stepped over, so the requests queued behind
it still run. Without that limit, a run of slow queries could occupy
every worker.

The writer has the same three lanes and sends the highest-priority
ready frame at each frame boundary. Chunks are separate frames, which
lets an interactive reply pass between the chunks of a bulk one.

### Handlers are synchronous

A worker stays with a request for the whole call. `git.exec` keeps a
thread until git exits. A language query keeps one until the server
answers, which with warm-up retries can be as long as three minutes.
When adding something that waits, it is worth choosing its lane or
limit with that in mind.

Every handler receives a `Responder` (the id, its key and the lane),
and the convention is to call exactly one of `rsp.result(json)` or
`rsp.error(code, msg)` on each path. Nothing checks this for you, and a
path that returns without either leaves the client waiting, so it is a
good thing to look for when reviewing a handler.

### Cancellation

`$/cancelRequest` records the id in `g_cancel`. What follows depends on
where the request has got to:

| State | Effect |
| --- | --- |
| Still queued | `workerLoop` drops it and answers `CANCELLED`. |
| Running `git.exec` | `runProc` holds the request's key, ends git, and the handler answers `CANCELLED`. |
| Running `meta.debug` | It polls, and stops. |
| Running anything else | No effect; a language query or a typed git read runs to completion. |

`index.run` has a notification of its own, `index.cancel`.

A handler becomes cancellable by polling
`g_cancel.isCancelled(rsp.idKey)` at points where stopping is safe, and
answering `kCancelled`.

### Child processes

The agent starts children in four ways, and it helps to know which one
a change touches.

| Path | Function | Used for | stdin | stdout and stderr |
| --- | --- | --- | --- | --- |
| Run to completion | `runProc` | `git.exec`, typed git subprocesses, brokered git | `/dev/null`, or the given bytes | captured separately |
| Tunnel | `handleTunnelOpen`, `handleGitSpawn` | language servers for LSP clients, `git.spawn` | a pipe fed by `lsp.tunnelSend` | a pipe to `lsp.tunnelRecv`; a server's stderr is inherited, and git's is merged into stdout |
| LSP session | `Process` (Boost.Process) | query-path language servers | a pipe | stdout is parsed; stderr goes to the core log |
| Bounded helper | `runBounded` | `cmake` | `/dev/null` | `/dev/null`; ended at the timeout |

The spawn code follows a few practices, each of which traces back to a
hang that had to be chased down:

- Pipes are created with `cloexecPipe()`. Requests fork concurrently,
  and a pipe inherited by another thread's long-lived child, such as a
  language server, would stay open long after its own command ended.
- A child does not inherit the agent's stdin or stdout.
- Feeding and draining happen together. `runProc` writes stdin and
  reads both outputs in one `poll` loop, so a child that writes before
  it has finished reading does not stall.
- A command is finished when it exits, rather than when the last holder
  of its pipes lets go. `runProc` polls `waitpid` as well as the pipes,
  so a background process left by a hook does not keep a request open.
  A `git.spawn` child leads its own process group and is noticed the
  same way.
- `runProc` has no timeout of its own. It can be cancelled when given
  the request's key.

### Shutdown

On EOF the agent winds down in this order:

1. the queue stops and the workers are joined, letting in-flight jobs
   finish;
2. HEAD watches stop;
3. `shutdownTunnels()` sends SIGKILL to each child (or to its group,
   for git) and joins the tunnel threads with `g_tunMu` released;
4. the DirWatcher stops;
5. the writer stops.

The order is chosen because watcher and tunnel threads enqueue final
frames, which the writer needs to be around for. `SIGPIPE` is ignored,
so a transport that has gone away shows up as a short write in the
writer.

## 5. Startup and modes

`main()` begins by working out which of its roles it has been asked to
play:

| Invocation | Mode |
| --- | --- |
| `SCRUTINY_CRED_SOCK` set and exactly one argument | askpass helper for git (`askpassMain`) |
| `--prepare-workspace` anywhere in the arguments | run workspace preparation and exit (`prepareWorkspaceMain`) |
| `--version`, `--help` | print and exit |
| otherwise | serve one client on stdin and stdout |

In the serving mode, flags and config-file lines both pass through
`applyOption(key, value, opts, err)`. That shared table is the reason
every setting is available both ways, and it is the natural home for a
new option. An option the agent cannot use becomes a warning on stderr
rather than a failure, so that one stale line does not keep an agent
from starting.

Then, before the worker pool exists, the roots are canonicalised into
`g_allowedRoots`, the `git.exec` tables are filled, the log is opened,
and `gm_global_init()` initialises libgit2 on the main thread
(section 7.1 says why).

## 6. Path authorisation

The allowed roots are the agent's promise about what a client can
reach. Each path parameter goes through one of two functions:

- `resolveAndAuthorize(path, code, err)` anchors a relative path under
  `$HOME` (`resolveRoot`), runs `realpath`, then applies `isUnderRoot`.
  It returns the canonical path.
- `resolveAndAuthorizeForCreate(...)` does the same for a path that may
  not exist yet.

Where the check takes place:

| Methods | Checked in | What the handler receives |
| --- | --- | --- |
| `fs.*` | the handler | it uses the canonical path itself |
| `git.exec`, `git.spawn` | the handler: `repoPath`, `GIT_INDEX_FILE`, and remotes named by path (`gitRemotePathsPermitted`) | the canonical `repoPath` |
| typed `git.*`, `watch.head` | `dispatch()`, rule `Canonical` | the canonical path |
| `git.clone`, `git.ensureRepository` | `dispatch()`, rule `Create` | the client's spelling |
| `lsp.*`, `lsp.tunnelOpen`, `index.create` | `dispatch()`, rule `Check`; `lspCommon` also checks `filePath` | the client's spelling |

`kPathParams` has three rules:

- `Canonical` authorises the path and hands the handler the canonical
  form, so the kernel sees exactly what was checked.
- `Check` authorises the path and leaves its spelling as the client
  wrote it. LSP file URIs are written the client's way, and a server is
  happiest seeing one spelling of its workspace.
- `Create` behaves like `Check`, for a directory that may not exist
  yet. It lets a clone's reply name the checkout the way the client
  named its parent.

Two parameters are intentionally left unchecked: `cacheDBPath`
(`index.create`) and `cacheDir` (`diffcache.*`). They name the agent's
own storage, which clients keep under `$HOME` and apart from any source
root.

When a new method takes a path, a line in `kPathParams` (or a call of
its own to `resolveAndAuthorize`) brings it under the roots. A path
parameter that appears in neither place would be reachable outside
them, so this is worth a moment during review.
`tests/test_hardening.py` holds the matrix of methods, and adding the
new one there keeps it covered.

---

# Part II: Subsystems

## 7. Git and libgit2

Three separate mechanisms serve `git.*`. They differ in how they are
threaded and in how they report failure.

| Mechanism | Methods | Runs |
| --- | --- | --- |
| Typed reads through libgit2 | `git.headSha`, `git.repoMetadata`, `git.remotes`, `git.branches`, `git.commits`, `git.aheadBehind`, `git.diffForCommit`, `git.workingTreeDiff`, `git.stagedDiff`, `git.checkoutBranch` | in-process |
| Fixed git subprocesses | `git.showFile`, `git.diff`, `git.isAncestor`, `git.clone`, `git.fetch`, `git.ensureRepository` | `git` with an argv the agent builds |
| Policy-checked subprocesses | `git.exec`, `git.spawn`, `git.signal` | `git` with the client's argv |

### 7.1 Typed reads through libgit2

The call chain runs from a handler in `agent/main.cpp`, to `gm_*` in
`core/src/GitManipBridge.cpp`, to `gitmanip::Repository` and its
companions, and on to libgit2.

The handlers share a shape:

```cpp
GitGuard gl;                                    // no-op when libgit2 is threadsafe
GMRepository* repo = gm_repository_open(path.c_str());
if (repo == nullptr) { rsp.error(kNotFound, ... gm_get_last_error() ...); return; }
...                                             // gm_* accessors, copy into json
gm_repository_free(repo);
rsp.result(...);
```

Some background that helps when reading or writing one:

- Each request has a repository handle of its own. It is opened, used
  and freed on one worker thread, and is neither shared nor cached,
  which is what allows git reads to run in parallel without locks.
- Initialisation happens early. gitmanip initialises libgit2 through a
  function-local static in `Repository::open`, and `main()` calls
  `gm_global_init()` on the main thread before the pool starts, so that
  static is constructed while there is still one thread.
- Thread safety is measured. `main()` asks `gm_libgit2_threadsafe()`
  (`GIT_FEATURE_THREADS`). If libgit2 was built without threads,
  `g_serializeGit` is set and `GitGuard` takes a global mutex around
  each `gm_*` sequence. The startup line
  `libgit2 threads=yes; git lane=parallel` tells you which mode is in
  effect, as does `meta.stat.gitParallel`.
- Errors are thread-local. `gm_get_last_error()` returns the most
  recent error on the calling thread, so it is read before any further
  `gm_*` call.
- Returned strings belong to the handle. They are cached inside
  `GMRepository` and the info arrays, so handlers copy them into
  `std::string` or JSON before freeing.
- Array results come as an opaque array with a count, per-index
  accessors and a single `*_free(infos, count)`.
- `git.checkoutBranch` is a libgit2 SAFE checkout. When libgit2
  declines, the reply is `INTERNAL` with libgit2's reason.
- The path has already been authorised and made canonical by the time
  the handler runs (section 6).

Adding a typed read usually goes like this:

1. Add the operation to gitmanip, with a GTest in `gitmanip/tests/`.
2. Expose it in `core/include/GitManipBridge.h` and
   `core/src/GitManipBridge.cpp`.
3. Write the handler, and add the method to `kPathParams`.
4. Continue with [section 12](#12-adding-a-method-or-a-feature).

libgit2 is reached through the bridge rather than directly from
`agent/main.cpp`, in keeping with the boundary described in section 1.

### 7.2 Fixed git subprocesses

| Method | Command |
| --- | --- |
| `git.showFile` | `git show <sha>:<file>` |
| `git.diff` | `git diff -U3 <from>..<to> -- <file>` |
| `git.isAncestor` | `git merge-base --is-ancestor <a> <b>` |
| `git.clone`, `git.fetch`, `git.ensureRepository` | clone and fetch, through `runGitBrokered` |

These run the `git` found on `PATH` through `runProc`. No shell is
involved and the client supplies values rather than options, which
leaves nothing to inject into. They have no need of `GitGuard`, since
separate processes do not share state. The three network methods wrap
the run in a credential broker (section 3).

### 7.3 `git.exec` and `git.spawn`

These run subcommands of the client's choosing under a policy. More of
the agent's safety rests on this code than on any other part, and
changes to it reward some extra care.

The flow of `handleGitExec` is below; `handleGitSpawn` shares it as far
as step 5.

1. `gitExecPermitted(args, subcommand, err)`. When it declines, the
   reply is `PERMISSION_DENIED` and no process is started.
2. `resolveAndAuthorize(repoPath)`: the working directory lies inside
   the roots.
3. `gitRemotePathsPermitted`: for a network subcommand, an argument
   that names an existing local path (a remote given as a directory or
   a `file://` URL) lies inside the roots.
4. `gitEnvFromParams`: each `env` name is one of the allowed ones, and
   a `GIT_INDEX_FILE` value is itself authorised.
5. `GIT_PAGER=cat` and `GIT_TERMINAL_PROMPT=0` are appended last, and
   `--no-pager` is prepended.
6. The command runs, through `runGitEnv`, or through `runGitBrokered`
   when the subcommand can reach the network and the request carries an
   `authOpId`.
7. `fsBarrier()`, and then the reply (or `CANCELLED`).

The policy itself, `gitExecPermitted`, works through the arguments in
order:

| Stage | Rule | Reasoning |
| --- | --- | --- |
| Before the subcommand | Options accepted by `isAllowedGlobalGitArg`, and `-c key=value` where `isAllowedGitConfig(key)` holds. Anything else is declined. | This is an allowlist by design, so that a spelling nobody anticipated is declined as well. |
| The subcommand | It appears in `g_gitExecAllowed`; or, when a preset has set `g_gitExecReadForms`, it is a reading form according to `isReadOnlyInvocation`. | |
| After the subcommand | `isForbiddenFor(subcommand, arg)` covers per-subcommand escapes, and `isForbiddenGitArg` covers options that run a program, write a file or move the repository. `-c` and `-C` are accepted here. | After the subcommand they are that subcommand's own options. |

Long options are matched with `spellsLongOption`, which treats an
argument as the denied option when its name is a *prefix* of that
option. git accepts any unambiguous abbreviation, so comparing strings
for equality would miss some spellings.

Where each kind of change is made:

| Change | Where | What to look at afterwards |
| --- | --- | --- |
| A subcommand in a preset | `kGitExecReadOnly` or `kGitExecMagit` | whether it has an option that escapes; if so, an entry in `isForbiddenFor` |
| A `-c` key | `kGitExecConfigDefaults` | that it affects formatting or local behaviour |
| An environment variable | `isAllowedGitEnv` | that it leaves alone what git *runs* and where git looks for the repository |
| A declined option | `isForbiddenGitArg` (any subcommand) or `isForbiddenFor` | a regression test that fails without it |
| A subcommand that both reads and writes | `isReadOnlyInvocation` | its reading options, allowed one at a time |

Two considerations accompany any change to the policy:

- Tightening has a cost in ordinary use. A declined command does not
  show the user an error; the Emacs client quietly falls back to TRAMP
  and gets slower. `tests/test_git_exec.py`, especially
  `test_ordinary_options_are_not_caught_with_them`, and the magit ERT
  suite are a good way to see whether everyday commands still pass.
- Loosening deserves a written reason. The existing entries each have a
  comment beside them saying why they are safe, and new ones are most
  helpful when they follow suit. The preset lists in the user manual
  and `scrutiny-agent.conf(5)` are kept in step by hand.

`git.spawn` goes its own way after step 5. It forks git with stdin and
a merged stdout and stderr on pipes, makes it a process-group leader,
attaches a credential broker (and `SSH_ASKPASS`) for network
subcommands, and registers a `Tunnel` with `isGit = true`. From there
on it behaves as a tunnel (section 8.3). `git.signal` delivers a signal
to a pid when that pid's process group is led by a live `git.spawn`
child.

## 8. Language servers

### 8.1 Two paths

The agent has two independent implementations for language servers.
They share the list of languages and the server table (the binary and
its base arguments), and are otherwise separate.

| | Query path | Tunnel |
| --- | --- | --- |
| Methods | `lsp.gotoDefinition`, `lsp.findReferences`, `lsp.hover`, `lsp.documentSymbols`, `lsp.workspaceSymbols`, `lsp.foldingRange`, `lsp.workspaceInfo` | `lsp.tunnelOpen`, `lsp.tunnelSend`, `lsp.tunnelClose` |
| Who speaks LSP to the server | the agent (`core/src/lsp/LSPClient.cpp`) | the client (eglot) |
| Server binary and base arguments | `LSPClient::getServerConfig` | the same, through `grc_language_server_path` and `grc_language_server_args_json` |
| Project-specific arguments | `prepareWorkspace` | none |
| Process management | `Process` (Boost.Process) | `fork` and `execv` in `agent/main.cpp` |
| Keyed by | `(workspacePath, language)` | one process per `tunnelOpen` |
| Monitoring | process exit, warm-up tracking | process exit |
| Restart | by the next query | left to the client, which reopens |

### 8.2 The language table and server lookup

A language is an integer shared by the protocol, the C API
(`GRCLanguage`), the core (`gitreview::lsp::Language`), the tests and
the Emacs client: 1 rust, 2 python, 3 javascript, 4 typescript, 5 go,
6 cpp, 7 c, 8 swift. `toLanguage()` in `GitReviewCore.cpp` converts
between the two enums.

The server for each language is defined in a single place,
`LSPClient::getServerConfig`, which gives the executable and its base
arguments. The tunnel and `meta.capabilities` read the same table
through the C API.

`findExecutable` (in `LSPClient.cpp`) searches, in order:

1. each directory on `PATH`;
2. `/usr/local/bin`, `/usr/bin`, `/opt/homebrew/bin`;
3. `~/.cargo/bin`, `~/.local/bin`, `~/go/bin`.

`PATH` comes first because it is how a host expresses which copy of a
tool it prefers. The fixed directories are there for the short `PATH`
of a non-interactive shell. When nothing is found the result is the
bare name: the tunnel reads a result without a `/` as "not installed",
and the query path lets `Process::start` report the failure.

### 8.3 The tunnel

**Invocation.** `handleTunnelOpen`:

1. resolves the server path, and answers `LSP_FAILED` if it is not an
   executable absolute path;
2. makes two close-on-exec pipes, forks, and in the child `dup2`s them
   onto stdin and stdout, changes directory to the workspace, and
   `execv`s with the base arguments. stderr is inherited, so the
   server's diagnostics reach the transport's stderr;
3. creates a `Tunnel`, starts its two threads, registers it in
   `g_tunnels`, and returns `{ tunnelId, serverPath }`.

From then on the agent carries the bytes without looking at them.

**Data flow.**

| Direction | Path | Back-pressure |
| --- | --- | --- |
| Client to server | `tunnelSend` (reader thread) base64-decodes and appends to `outq`; `tunnelStdinLoop` writes it to the pipe. `eof: true` closes the child's stdin once the queue has drained. | `outq` holds up to 8 MiB (`kTunnelOutqMax`); beyond that the reader waits. |
| Server to client | `tunnelStdoutLoop` reads up to 32 KiB (`kTunnelChunk`), optionally deflates, and queues an `lsp.tunnelRecv`. | It pauses reading while the writer holds more than 4 MiB (`kTunnelWriterHighWater`), which backs up into the server's pipe. |

Memory is therefore bounded in both directions.

**Monitoring.** The tunnel has no health check. The server's exit shows
up as EOF on its stdout; the thread then reaps it and sends
`lsp.tunnelClosed { exitCode, reason }` (`exit`, or `signal N` with
exit code 128+N). `meta.stat.lspTunnels` counts open tunnels. Whether
to start a tunnelled server again is the client's decision.

**Close.** `lsp.tunnelClose` moves the tunnel to a graveyard, sets
`closing` and sends SIGTERM. The threads are joined later by
`reapTunnelGraveyardLocked()`, once both have flagged that they are
done.

**Configuration** is in the client's hands. The agent passes no
project-specific arguments, and whatever the LSP client sends in
`initialize` and `workspace/didChangeConfiguration` reaches the server
unchanged.

`git.spawn` reuses all of this with `isGit = true`, which adds
`waitpid` polling, the process group, the fs barrier before
`tunnelClosed`, and self-removal on exit.

### 8.4 The query path

#### Sessions

`lspSessionFor(workspace, lang, lk, err)`:

1. Under the table mutex `g_lspMu`, it finds or creates the
   `LspSession` for `workspace + "\x1f" + lang`, then releases the
   table mutex.
2. It takes the session's own mutex into `lk`.
3. If the session has a client whose server has exited
   (`grc_lsp_client_is_ready` is false), it destroys the client,
   forgets which documents were open, and carries on as though the
   session were new.
4. If there is no client, it creates and starts one
   (`grc_lsp_client_create`, `grc_lsp_client_start`). A failure
   produces an `LSP_FAILED` message that includes the server path and
   `lspInstallHint(lang)`.

A few things follow from this design:

- Each server has one request in flight at a time, because the session
  mutex is held for the whole query. Different sessions run in
  parallel.
- A slow start delays one workspace only. The server is started under
  the session mutex alone, so a cmake run of a minute leaves other
  workspaces unaffected.
- Session objects last for the life of the process, though their server
  may come and go. `meta.stat.lspSessions` counts the sessions that
  currently have a server.

#### Invocation

`LSPClient::start()`:

1. `getServerConfig(language)` gives the executable and base arguments.
2. `prepareWorkspace(workspacePath, language)` returns a
   `WorkspaceInfo`, whose `serverArguments` are appended to the command
   line.
3. The `Process` starts, with the workspace as its working directory.
4. `initialize` is sent with `rootUri`, `rootPath`, a fixed capability
   set (definition with `linkSupport`, references, hover as markdown or
   plaintext, hierarchical document symbols, line folding, workspace
   symbols, `window.workDoneProgress`), and
   `WorkspaceInfo::initializationOptions` when that is an object.
5. `initialized` is sent.

#### Documents and requests

- **Documents.** Every file-scoped query carries `fileContent`.
  `lspSyncDoc` sends `didOpen` the first time a URI is seen in a
  session, and `didChange` with an incremented version after that.
- **URIs.** `lspCommon` joins a relative `filePath` onto the workspace.
  A `file://relative` URI would lie outside every workspace, and
  servers answer such a file from single-file defaults. The file is
  expected to be inside the roots, though it need not exist.
- **Language id.** This comes from `grc_language_id_for_file`: one per
  language, with `.tsx` and `.jsx` receiving the React ids.
- **Requests to the server.** `LSPClient::sendRequest` writes the
  framed request and waits on a promise for up to 30 seconds, checking
  every 100 ms that the server is still running.
- **Requests from the server.** `handleServerRequest` answers:

  | Server request | Answer |
  | --- | --- |
  | `window/workDoneProgress/create`, `client/registerCapability`, `client/unregisterCapability`, `window/showMessageRequest` | null |
  | `workspace/configuration` | one null per requested item ("no client configuration") |
  | `workspace/workspaceFolders` | the workspace |
  | anything else | error `-32601` |

  These answers matter more than they might appear to: left without
  one, some servers do not begin reporting progress, and warm-up
  detection then has nothing to go on.
- **Results.** `parseLocation` accepts both `Location` and
  `LocationLink`.

#### Monitoring

The client keeps an eye on two things.

**Liveness.** `Process` runs a read loop on the server's stdout. When
the server exits without having been asked to, the loop sets an
`exited` flag. That flag makes `isReady()` false, so the next query
starts the server again, and it lets a pending `sendRequest` fail
within 100 ms instead of waiting out its timeout.

**Warm-up.** A server that has only recently started tends to answer
empty while it indexes. The client tracks three pieces of state:

| State | Updated by |
| --- | --- |
| `activeProgressTokens_` | `$/progress` begin and end |
| `lastIndexingActivityMs_` | a progress create, or a `window/logMessage` or `window/showMessage` that looks like build or index output |
| `startedAtMs_` | `start()` |

A log message counts as activity when its `logName` contains
`Indexing`, when its text contains one of the `kActivity` strings
(`ndexing`, `Preparing `, `Compiling `, `Building `, `Linking `,
`Fetching `, `Resolving `, `Updating `, `Computing `, `Planning `,
`Emitting `, `Write `), or when it has a step counter in the style of
`[3/19]`.

`isWarmingUp()` is true while a token is active, when there has been
activity in the last 10 seconds, or within 5 seconds of start when
nothing has been heard at all.

`withWarmupRetry` wraps every query. On an empty answer during
warm-up, it sleeps 750 ms and tries again, until 20 seconds have passed
for a quiet server (`kWarmupRetryBudgetMs`) or 180 seconds for one that
is still reporting activity (`kBusyWarmupRetryBudgetMs`). If it stops
while the server is still busy it sets `gaveUpWarming_`, which the
agent turns into the "still preparing its index" note. For references
with `includeDeclaration`, a result of one location (the declaration by
itself) is treated as empty.

**Stderr.** `Process` logs each stderr line from the server at warn
level, so it appears on the agent's stderr.

#### Text fallback

`handleLspLocations` turns to `grc_lsp_text_definitions` or
`grc_lsp_text_references` (`core/src/lsp/DeclarationSearch.cpp`) when
there is no server, when the answer is empty, or when the client
stopped waiting for warm-up.

1. It finds the identifier under the cursor (`identifierAt`).
2. It walks the workspace's files of that language
   (`extensionsForSearch`), passing over hidden directories and
   `node_modules`, `DerivedData`, `Pods`, `build`, `Build`, `_build`
   and `target`.
3. For definitions, it ranks declaration-shaped lines
   (`declarationRank`: 3 for a type, 2 for a function, 1 for a
   variable), and then by closeness to the requesting file.

Its limits are 20,000 files, 1 MiB per file and 500 results. The reply
carries `source: "text"` and a `note`. Hover, symbols and folding have
no fallback.

### 8.5 Workspace preparation

`prepareWorkspace` (`core/src/lsp/LSPWorkspace.cpp`) is where
per-server configuration lives on the query path. It consists of
filesystem logic and bounded `cmake` runs. It does not throw; whatever
it could not do becomes a note. It returns a `WorkspaceInfo`:

| Field | Meaning |
| --- | --- |
| `serverArguments` | appended to the server's command line |
| `initializationOptions` | sent in `initialize` |
| `compileCommandsDir`, `indexStorePath` | what was found, for display |
| `source` | `found`, `generated`, `package`, `server`, `none` |
| `crossFileCapable` | whether cross-file answers can be expected |
| `notes` | what is missing and a suggestion for supplying it, written for the user |

There are three ways to reach it:

- `LSPClient::start()`, on the first query for a workspace;
- `lsp.workspaceInfo`, which returns the structure for a session,
  starting the server if needed;
- `scrutiny-agent --prepare-workspace [dir] [--language <name>]
  [--json]` (`prepareWorkspaceMain`, through
  `grc_prepare_workspace_json`), which needs neither a server nor a
  connection. When you are working on one of the branches, this is
  usually the quickest way to try a change.

Section 9 describes what each language's branch does.

### 8.6 The indexer

`index.create` and `index.run` (`core/src/indexer/Indexer.cpp`) start
an `LSPClient` of their own for the workspace, wait for indexing
(`waitForIndexing(30)`), and ask for document symbols file by file,
storing them in SQLite. The indexer uses the same server table and the
same preparation as the query path, so a change to either reaches it
too. It keeps extension tables of its own, which section 10 lists.

## 9. Server by server

For each server, this section gathers how it is invoked, how it is
monitored and how it is configured.

- The "query path" arguments are in addition to the base arguments. The
  tunnel receives the base arguments alone.
- Liveness and the general warm-up tracking of section 8.4 apply to all
  of them. The "warm-up signal" rows note which part of that tracking
  each server is expected to exercise. None of it is per-server code,
  and these rows reflect how the servers usually behave rather than
  something the tests establish.
- "Text fallback" lists the extensions searched when the server has no
  answer.

### rust-analyzer (1)

| | |
| --- | --- |
| Invocation | `rust-analyzer`, no arguments, on both paths |
| Preparation | none: `source: "server"`, `crossFileCapable: true` |
| Initialization options | none |
| Warm-up signal | `$/progress` tokens, which depend on `window/workDoneProgress/create` being answered |
| Language id | `rust` |
| Configured by | `Cargo.toml` or `rust-project.json`, and `rust-analyzer.toml`; through the tunnel, the client's settings as well |
| Text fallback | `.rs` |

### pylsp (2)

| | |
| --- | --- |
| Invocation | `pylsp`, no arguments, on both paths |
| Preparation | none: `source: "server"`, `crossFileCapable: true` |
| Initialization options | none |
| Warm-up signal | little or none, so the quiet 20-second budget applies |
| Language id | `python` |
| Configured by | the interpreter environment it runs in; `setup.cfg`, `tox.ini`, `pyproject.toml` |
| Text fallback | `.py`, `.pyi` |
| Note | it has no `workspace/symbol`, so `lsp.workspaceSymbols` answers `LSP_FAILED` |

pylsp is the server the test suites use, since it installs with `pip`.

### typescript-language-server (3 JavaScript, 4 TypeScript)

| | |
| --- | --- |
| Invocation | `typescript-language-server --stdio`, on both paths |
| Preparation | none: `source: "server"`, `crossFileCapable: true` |
| Initialization options | none |
| Warm-up signal | the general tracking |
| Language id | `javascript` or `typescript`; `javascriptreact` for `.jsx`, `typescriptreact` for `.tsx` (`grc_language_id_for_file`) |
| Configured by | `tsconfig.json` or `jsconfig.json`; the project's `node_modules/typescript` |
| Text fallback | `.js`, `.jsx`, `.mjs`, `.cjs`, `.ts`, `.tsx`, `.mts`, `.cts`, for either language |
| Note | one program serves two languages, and a JavaScript session and a TypeScript session for the same workspace are separate processes |

### gopls (5)

| | |
| --- | --- |
| Invocation | `gopls`, no arguments, on both paths |
| Preparation | none: `source: "server"`, `crossFileCapable: true` |
| Initialization options | none |
| Warm-up signal | `$/progress` tokens |
| Language id | `go` |
| Configured by | `go.mod` or `go.work`; the `go` on `PATH` |
| Text fallback | `.go` |

### clangd (6 C++, 7 C)

| | |
| --- | --- |
| Invocation, base | `clangd`, no arguments |
| Invocation, query path | adds `--background-index --header-insertion=never --log=error`, and with a compile database `--compile-commands-dir=<dir> --query-driver=<compilers>` |
| Initialization options | none |
| Warm-up signal | background-index `$/progress` tokens |
| Language id | `cpp` or `c` |
| Configured by | the compile database; `.clangd`; `~/.config/clangd/config.yaml` |
| Text fallback | `.c`, `.h`, `.cc`, `.cpp`, `.cxx`, `.hpp`, `.hh`, `.hxx`, `.m`, `.mm`, `.inl`, `.ipp`, for either language |
| Note | C and C++ are separate sessions, so a mixed project runs two clangd processes |

Preparation, in `prepareWorkspace`:

1. `findCompileCommandsDir` looks in the root, then one level down
   among non-hidden directories, preferring `build`, `out`,
   `cmake-build-debug` and `cmake-build-release`, and otherwise taking
   the first by name. A hit gives `source: "found"`.
2. Failing that, `findConfiguredCMakeBuildDirs` looks for a
   `CMakeCache.txt` without a database, and runs
   `cmake -DCMAKE_EXPORT_COMPILE_COMMANDS=ON <dir>` there.
3. Failing that, with a `CMakeLists.txt` at the root, it runs
   `cmake -S <ws> -B <generatedCompileDbDir>
   -DCMAKE_EXPORT_COMPILE_COMMANDS=ON`, into
   `.git/lsp-cache/compile-db` or `.scrutiny-lsp/compile-db`. Steps 2
   and 3 give `source: "generated"`.
4. `queryDriversFromCompileDb` gathers the compilers the database names
   by absolute path, for `--query-driver`.

Each cmake run goes through `runBounded` with a 60-second limit and its
output discarded. Without a database the result is `source: "none"`,
`crossFileCapable: false`, and a note describing how to produce one.

### sourcekit-lsp (8)

| | |
| --- | --- |
| Invocation | `sourcekit-lsp`, no arguments, on both paths. `getServerConfig` falls back to Xcode's toolchain and the Command Line Tools when the usual search finds nothing. |
| Initialization options, query path | for an Xcode project with a built index: `{ index: { indexStorePath, indexDatabasePath } }` |
| Warm-up signal | package builds reported through `window/logMessage` rather than `$/progress`, which is what the `kActivity` strings and the `[n/m]` counter are there for |
| Language id | `swift` |
| Configured by | `Package.swift`, or Xcode's index |
| Text fallback | `.swift` |

Preparation, in `prepareWorkspace`:

1. It looks for an Xcode container at the root, preferring
   `.xcworkspace` over `.xcodeproj`.
2. With one, `findXcodeIndexStore` scans
   `~/Library/Developer/Xcode/DerivedData` for the entry whose
   `info.plist` `WorkspacePath` matches, and takes its
   `Index.noindex/DataStore` (or `Index/DataStore`), newest first. A
   hit gives `source: "found"`, with the index database kept in
   `.git/lsp-cache/sourcekit-index-db`.
3. Otherwise, with a `Package.swift`, the result is
   `source: "package"`.
4. Otherwise it is `source: "none"`, with a note.

When both exist, the Xcode index is preferred.

---

# Part III: Changing the agent

## 10. Adding a language server

Suppose you are adding language 9. The places to touch are listed here
in a workable order. Going through all of them is worthwhile, because
the build and the tests will not point out most of the ones that are
missed.

**Core**

1. `core/include/GitReviewCore.h`: add `GRC_LANG_<X> = 9` to
   `GRCLanguage`.
2. `core/include/lsp/LSPClient.hpp`: add the enumerator to `Language`,
   in the same position.
3. `core/src/GitReviewCore.cpp`: extend `toLanguage` and
   `grc_language_id` (the LSP `languageId`), and
   `grc_language_id_for_file` if the server tells dialects apart by id.
4. `core/src/lsp/LSPClient.cpp`: extend `getServerConfig` (the
   executable and base arguments; the tunnel reads the same entry) and
   `getLanguageId`.
5. `core/src/lsp/LSPWorkspace.cpp`: add a `case` to `prepareWorkspace`.
   A server that configures itself from project files can join the
   `source = "server"` group. Without a case, every workspace is
   reported as not cross-file capable.
6. `core/src/lsp/DeclarationSearch.cpp`: add the file extensions to
   `extensionsForSearch` and declaration patterns to `declarationRank`,
   so the text fallback has something useful to search.
7. `core/src/indexer/Indexer.cpp`: add the extensions to the include
   patterns and to the extension-to-language map near the bottom.

**Agent**

8. `agent/main.cpp`, `lspInstallHint`: describe how to install the
   server. Users see this text as written.
9. `agent/main.cpp`, `handleMetaCapabilities`: the loop bound names
   `GRC_LANG_SWIFT`, so it wants moving to the new last enumerator.
10. `agent/main.cpp`, `prepareWorkspaceMain`: add the name to `kLangs`.

**Clients and documentation**

11. `emacs/scrutiny-agent-eglot.el`: `scrutiny-agent-eglot-languages`
    (major modes).
12. `emacs/scrutiny-agent-ops.el`: `scrutiny-agent-ops-languages`.
13. `emacs/scrutiny-agent-ui.el`: the fallback alist in
    `scrutiny-agent-ui--buffer-language`.
14. `docs/protocol.md` (the language enum), `docs/user-manual.md` (the
    table, and a section on configuring the server),
    `man/scrutiny-agent.1`, and section 9 of this guide.

**Tests**

15. `tests/conftest.py`: `LANGUAGE_SERVERS`, and the preference order
    in `language_server`.
16. `core/tests/`: a fixture project under `fixtures/`, cases in
    `lsp_workspace_tests.cpp` for the new `prepareWorkspace` branch,
    and in `declaration_search_tests.cpp` for the patterns.
17. `.github/workflows/ci.yml`: install the server in "Provision test
    environment". Without it the new tests are skipped in CI, and a
    green run says little about them.

The protocol version stays as it is. An old client does not send the
new number, and an old agent answers a new number with `LSP_FAILED`.

Before considering the work finished, it is worth trying these on a
host that has the server installed:

- [ ] `scrutiny-agent --prepare-workspace <project> --language <name>`
      reports what you expect for a prepared and an unprepared project,
      and its notes would help a user take the next step.
- [ ] `lsp.tunnelOpen` returns a `serverPath`, and an `initialize` sent
      through the tunnel receives a response.
- [ ] `lsp.gotoDefinition` across two files answers
      `source: "server"`.
- [ ] With the server hidden from `PATH`, the same query answers
      `source: "text"` with a sensible hit.
- [ ] A cold start: query a large project right after the server
      starts, and watch the core log for the warm-up retry. If the
      server signals readiness in a way the client does not recognise,
      section 11.3 has suggestions.
- [ ] End the server process and query again; the answer should come
      from a fresh server.

## 11. Improving an existing server

### 11.1 Passing the server better arguments or options

The place for this is the server's branch of `prepareWorkspace`.

- Flags go in `info.serverArguments`, and LSP initialization options in
  `info.initializationOptions`.
- `source` records what was found, `crossFileCapable` is most useful
  when it is candid, and a note for each case where the user has
  something to do saves them a search.
- The existing discovery code is kept in small free functions with
  tests in `core/tests/lsp_workspace_tests.cpp`, and new discovery sits
  comfortably beside it.
- `--prepare-workspace` lets you see the result by hand.

This reaches the query path. Giving the tunnel the same flags would be
a separate change in `handleTunnelOpen`, and one to make consciously,
since so far the tunnel leaves configuration to the client.

Anything run from here executes on behalf of a query, on code the user
may not have chosen to trust. The existing code bounds such runs with
`runBounded`, sends their output to `/dev/null`, and mentions them in
the user manual; a new helper would do well to follow the same lines.

### 11.2 Giving the server client configuration

At present `workspace/configuration` is answered with nulls. Supplying
settings would involve:

1. building them in `prepareWorkspace`, in a new `WorkspaceInfo` field;
2. answering from them in `LSPClient::handleServerRequest`;
3. sending `workspace/didChangeConfiguration` after `initialized`, for
   servers that expect a push.

### 11.3 When a server runs but returns nothing

It usually pays to find out which of these it is before changing any
code.

| Cause | How to tell | Where to look |
| --- | --- | --- |
| The server lacks project configuration | `--prepare-workspace` or `lsp.workspaceInfo` says so. If neither does, that omission is itself the thing to fix. | `prepareWorkspace` and its notes. |
| The server is still indexing and the client stopped waiting | The core log has `still empty after N warm-up tries (... server still busy)`. | If the server reports progress in a form the client misses, `handleNotification` (the `kActivity` strings) or `handleServerRequest` can learn it. Raising `kBusyWarmupRetryBudgetMs` slows every empty answer, so recognising the signal is usually the better route. |
| The server sent a request the client did not answer | The core log has `method not supported by client`. | `handleServerRequest`. |
| The URI is off | The server expects an absolute `file://` URI inside its workspace. | `lspCommon`, and what the client passes as the workspace. |
| The response has a shape the parser does not handle | The server answered, and the agent returned nothing. | `parseLocation`, `parseHover`, `parseDocumentSymbols`. |
| The workspace directory is not the project root | There is one server per subdirectory, and project files at the root go unseen. | This one lies with the client, which chooses the workspace. |

### 11.4 Improving the text fallback

`declarationRank` holds the per-language patterns. Starting with a case
in `core/tests/declaration_search_tests.cpp` is a good idea, since a
change to the ranking for one language can shift results for another in
ways that are easy to overlook.

### 11.5 Adding a query

A new `lsp.*` query is made of:

1. a method on `LSPClient`, with its `...Once` body wrapped in
   `withWarmupRetry` if an empty answer during warm-up is plausible;
2. a `grc_lsp_client_*` function and result struct, with a matching
   `grc_free_*`;
3. a handler in `agent/main.cpp` built on `lspCommon`, `lspPos` and
   `lspSyncDoc`;
4. a line in `kPathParams` for `workspacePath`;
5. the steps in section 12.

## 12. Adding a method or a feature

A new method generally involves these steps:

1. Write `handle<Name>(const Responder&, const json&)`. `reqStr`
   validates params, with `INVALID_REQUEST` for one that is missing or
   mistyped. Each path through the handler ends in an answer.
2. If it takes a filesystem path, add a line to `kPathParams`, or call
   `resolveAndAuthorize` in the handler and use the path it *returns*
   (section 6).
3. If it changes the filesystem, call `fsBarrier()` before replying.
4. Add it to `dispatchAuthorized()`.
5. Add it to `capabilities` in `handleHello`, conditionally if it is
   opt-in.
6. Give it a lane in `defaultLaneFor` if interactive is not the right
   fit.
7. If it carries file bodies or secrets, add its content-bearing params
   to `redactParams`.
8. Add a `@conformance("<method>")` check to
   `tests/conformance/conformance.py`. The suite reports an advertised
   capability that has no check, and a check that targets a capability
   which is not advertised.
9. Document it in `docs/protocol.md` and `man/scrutiny-agent.1`.
10. On the Emacs side, add a typed wrapper in `scrutiny-agent-ops.el`
    and a case in `scrutiny-agent-verify.el`. An ERT test notices when
    verify does not drive every advertised capability.

New behaviour inside an existing method, such as an optional parameter
or a new notification, is lighter:

1. Add a name to `kFeatures`.
2. Document it in the features table of `protocol.md`.
3. Have the client test for it (`scrutiny-agent-feature-p`) and
   continue to work against an agent that lacks it.

Additive changes leave the protocol version alone. That number is kept
for breaking changes, and a mismatch causes clients to re-bootstrap.

A new startup option goes in `applyOption`, and is then described in
`--help`, the man pages and the user manual's option table.

## 13. Build and test

Building:

```sh
scripts/bootstrap-linux.sh     # Linux: checks the toolchain, fetches Conan, builds
scripts/build-host.sh Release  # when Conan 2 is already set up (macOS too)
cmake --build build -j8        # after the first build
```

Testing, from quickest to slowest:

```sh
python3 tests/conformance/conformance.py build/agent/scrutiny-agent
ctest --test-dir build --output-on-failure      # gitmanip + core unit tests
tests/run-tests.sh                              # pytest; own venv, with pylsp
tests/run-tests.sh -k lsp                       # one area
```

| Suite | Covers | Where |
| --- | --- | --- |
| Conformance | every advertised capability, against the wire contract | `tests/conformance/conformance.py` |
| ctest | gitmanip; core: workspace preparation, text fallback, indexer | `gitmanip/tests/`, `core/tests/` |
| pytest | behaviour: framing, lanes, sandbox, git, the `git.exec` policy, LSP, tunnels, watches, credentials, the command line | `tests/test_*.py` |
| Regressions for issues found by reading the code | sandbox scope, logging, hangs, servers that exit | `tests/test_hardening.py` |
| ERT | the Emacs client, against a real agent | `emacs/*-tests.el` |

A few things that are handy to know beforehand:

- A language server that is not installed leads to a skipped test
  rather than a failed one. The core LSP tests and the indexer tests
  drive real servers, and CI installs clangd, pylsp and rust-analyzer.
  A glance at the skip list tells you how much a green run covered.
- `tests/run-tests.sh` puts its venv's `bin` on the `PATH` of the
  agents it starts, which is how they find a venv-installed pylsp.
- The `fs.watch` tests run on Linux.
- Test agents need roots that cover their fixtures. The shared `agent`
  fixture allows `$HOME` and the pytest temp tree, and an agent started
  for a particular test is given roots of its own.
- The Emacs suites use `SCRUTINY_AGENT_BIN` and skip most tests without
  it. Their flags are described in `emacs/README.md` and
  `handoff/HANDOFF.md`. Batch Emacs behaves best with `</dev/null`, and
  the fs suite takes about twelve minutes.
- `scripts/lint-elisp.sh` runs as a pre-commit hook for changes to
  `emacs/*.el` (`git config core.hooksPath .githooks` enables it).

## 14. Debugging

| To see | Try |
| --- | --- |
| Every request: id, lane, method, duration, response size | starting the agent with `--log <path> --log-level debug` |
| Full request parameters | `--log-level trace` |
| The LSP client: server start, requests, warm-up retries, message previews | `GITREVIEWCORE_LOG=<path>` in the agent's environment |
| What preparation finds for a project | `scrutiny-agent --prepare-workspace <dir>` |
| A language server's own stderr | the agent's stderr (the transport's stderr) |
| Load and counts | `meta.stat`: lanes, `lspSessions`, `lspTunnels`, `gitParallel` |
| The effective policy | the startup lines on stderr; `meta.capabilities` |

Talking to an agent by hand can be illuminating too:

```sh
printf 'Content-Length: %d\r\n\r\n%s' 95 \
  '{"jsonrpc":"2.0","id":1,"method":"meta.hello","params":{"supportedProtocolVersions":[1]}}' \
  | ./build/agent/scrutiny-agent --rpc-stdio
```

`tests/scrutiny/client.py` is a small client that is pleasant to script
against.

## 15. Known gaps

These are the open items we know of. In keeping with the project's
habit, each would ideally be pinned down with a test before it is
changed.

- The tunnel does no workspace preparation. clangd through eglot
  receives no `--query-driver`, and a client has no way to add server
  arguments. This has been a choice so far, with the tunnel leaving
  configuration to the LSP client.
- A database generated by preparation is not visible to the tunnel. It
  is placed under `.git/lsp-cache/`, where clangd does not look unless
  told to.
- The roots bound what a client names, and not what a child reads. A
  language server follows its project's configuration wherever that
  leads, and preparation runs `cmake` on the project.
- `git.exec clone` to a destination outside the roots is not checked.
  `clone` is in neither preset.
- Cancellation does not reach a running language query or typed git
  read.
- `runProc` has no timeout, the fs barrier gives up without a message,
  and `DirWatcher` emits with its mutex held (`handoff/HANDOFF.md`,
  6.8).
- `kLspSlots` is a constant, neither configured nor negotiated.
- `workspace/configuration` is answered with nulls on the query path,
  so servers run with their defaults there.
