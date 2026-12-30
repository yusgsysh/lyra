# DAG scheduler

A collection lists requests with optional `depends_on` edges. `lyra` builds and validates the
graph before running anything, then executes ready tasks with a bounded thread pool.

```yaml
# collections/integration.yaml
version: "1"
name: Integration Tests
requests:
  - id: login
    file: requests/login.yaml

  - id: get_user
    file: requests/get_user.yaml
    depends_on:
      - login                 # inherit runtime values and cookies

  - id: update_user
    file: requests/update_user.yaml
    depends_on:
      - id: get_user          # map one extracted output
        outputs:
          token: access_token

  - id: health_check
    file: requests/health.yaml
```

## Output references and inferred dependencies

Every enabled task's `extract` keys are its declared outputs. Other requests reference them with the
qualified namespace `{{tasks.<task_id>.<output>}}`, similar to Terraform resource attributes:

```yaml
# requests/profile.yaml
request:
  headers:
    Authorization: "Bearer {{tasks.login.access_token}}"
```

References are validated at load time: an unknown task or an undeclared output fails project
validation (`exit 1`). References are traced recursively through request, collection, environment
and global variable values, so a derived variable such as `auth_header: "Bearer
{{tasks.login.access_token}}"` still creates the edge. Plain `{{variable}}` references are ordinary
variables and never infer dependencies.

When `project.yaml` keeps `infer_dependencies: true` (the default), each referenced producer becomes
an edge `depends_on: {id: producer, outputs: {}}` unless already declared explicitly. The edge
exposes the dependency's outputs under `tasks.<id>.<output>` without copying its other runtime
variables; cookies still flow. Explicit `depends_on` entries always win. Because references are
namespaced, two tasks extracting the same output name stay unambiguous.

```yaml
# project.yaml
infer_dependencies: true
```

Set `infer_dependencies: false` to require explicit `depends_on`; a qualified reference to a task
not listed directly in `depends_on` is rejected at load time. Variables referenced only from Python
hooks, dynamic script writes, CLI `--var`/`--secret` values and cookie-only dependencies (for example
`session_start` -> `session_check`) still need explicit `depends_on`. Inferred edges participate in
validation, `list`, tag/mode dependency closure and execution exactly like declared edges.

## Validation

`DependencyGraph` rejects the project before any request runs (exit `1`):

- unknown dependency, e.g. `Request 'get_user' depends on unknown request 'login'`;
- duplicate dependency edge;
- self-dependency, reported as a cycle (`self -> self`);
- cycles, with the path, e.g. `Circular dependency detected: a -> b -> a`;
- duplicate task IDs across collections.

Disabled entries are removed before validation, so depending on one is an unknown dependency.
`validate`, `list` and `run` use the same graph checks.

## Task states

| State | Meaning |
|---|---|
| `PENDING` | Waiting for dependencies or a worker slot |
| `RUNNING` | Executing in a worker |
| `PASSED` | Request finished with no errors and all assertions passing |
| `FAILED` | Ran, or failed building its inputs, with an error or failed assertion |
| `SKIPPED` | A dependency didn't end `PASSED` |
| `CANCELLED` | Still pending when timeout or fail-fast stopped dispatch |

A task passes only when its error list is empty, every assertion passed (including `test(ctx)`),
and at least one assertion was evaluated. Requests with no declarative assertions and no `test` hook
fail with `NoAssertionsError` unless `allow_no_assertions: true` is set.

## Execution rules

1. Tasks with no unmet dependencies are ready and submitted in deterministic configuration and
   topological order.
2. Up to `--workers` or `settings.workers` (default 4) tasks run at once. Each worker runs the whole
   lifecycle for its task.
3. A task starts only after all dependencies finish.
4. If any dependency isn't `PASSED`, the task becomes `SKIPPED` with a reason like
   `Skipped because dependency 'login' FAILED`. Skips propagate down the chain.
5. A failure doesn't stop unrelated work.
6. Filtering by mode or include tags pulls in dependencies automatically; if a dependency matches
   an exclude tag, the dependent task is dropped from selection instead of bypassing the exclusion.
7. A dependency can fail while building inputs (missing mapped output). That records `FAILED` with
   category `dependency` and zero HTTP attempts; descendants are skipped.
8. Results are listed in configuration order, not completion order.

`--fail-fast` cancels pending tasks after the first `FAILED`. Tasks already running finish with
their real result. `RunResult.fail_fast_triggered` records it.

`--timeout SECONDS` is a **soft** monotonic deadline checked by the scheduler and every HTTP
attempt. When it expires, pending tasks are `CANCELLED` (`Run timeout exceeded`), and in-flight
requests have their per-phase timeouts capped to the remaining budget and skip further retries. A
request that times out is `FAILED` with category `timeout`. Synchronous Python hooks run in worker
threads and cannot be interrupted mid-function, so a blocking hook can make total wall time exceed
`--timeout`; use an outer process/container timeout (for example a CI job timeout) when a hard
upper bound is required. `RunResult.timed_out` is set and the run exits `1`, even if every task that
managed to finish passed.

## Isolation

Each task gets fresh runtime state:

| Resource | Per-task behavior |
|---|---|
| Variables | New `VariableManager`; config layers copied, runtime built from dependencies |
| Request / response | New mutable request and a response bound only to this task |
| Cookies | New HTTPX client and jar seeded from dependency snapshots, empty for root tasks |
| `ctx.data` | Fresh dict shared by this task's hooks only |
| Hook modules | Loaded/cached per task scope; concurrent tasks do not share hook module globals |
| `ctx.vars.set` | Changes only this task; only the runtime layer is offered to dependents |
| Logger / redactor | Shared thread-safe registry; output is redacted, including declared `sensitive_fields` |
| Secrets | Shared read-only `SecretManager` |

As a result, sibling branches can't see each other's runtime variables or cookies, an unrelated
task sees neither, and a child's jar contains its ancestors' cookies plus its own. Reports don't
dump runtime variables or cookie snapshots.

## Passing data to dependents

### Qualified outputs

Every dependency edge exposes the dependency's extracted outputs in the child's runtime scope as
`tasks.<id>.<output>`, with origin `dep:<id>:output:<output>`. This works for automatic
inheritance, explicit `outputs` mappings and inferred edges, so templates and hooks can use
`{{tasks.login.access_token}}` or `ctx.vars.get("tasks.login.access_token")`. Sensitivity is
preserved from the extracted output name.

### Automatic inheritance

`depends_on: [login]` also deep-copies all runtime entries from `login` into the child's runtime
layer with origin `dep:<id>`. Extracted values are runtime entries, so they come along
automatically under their plain names too. The child's cookie jar starts from the dependency's
cookies.

### Explicit mapping

```yaml
depends_on:
  - id: login
    outputs:
      token: access_token
```

With `outputs`, only the listed values are copied: child variable `token` gets the value `login`
extracted as `access_token`. Other runtime values from `login` are not inherited, though its
cookies still are. The source must be an extracted output, not an arbitrary runtime variable set
by a hook. A missing source raises `DependencyOutputError`; the task is `FAILED` with category
`dependency` before any HTTP call, and its dependents are skipped. Sensitivity carries over.

### Merge order and conflicts

Dependencies merge in the order written in `depends_on`, never in completion order:

1. Start with the task's CLI `--var` entries, marked protected.
2. For each dependency in declared order, merge automatic runtime entries or apply mapped outputs,
   and expose extracted outputs under `tasks.<id>.<output>`. Later entries overwrite earlier ones;
   protected CLI names are skipped.
3. Merge cookies into a fresh jar in declared order. For the same domain, path and name, the later
   dependency wins.
4. During execution, request variables outrank runtime values. Extraction and `ctx.vars.set` write
   runtime and can overwrite inherited or CLI values for the rest of that task and for descendants
   that inherit automatically.

| `depends_on` | Values | Result |
|---|---|---|
| `[a, b]` | `a.x=1`, `b.x=2` | `x=2` |
| `[b, a]` | `b.x=2`, `a.x=1` | `x=1` |
| `[a(auto), b(outputs: {y: out})]` | `a.x`, `b.out` | `x` from A, `y` from B |
| `--var x=cli`, `[a, b]` | inherited `x` | `x=cli` |
| `[a(outputs: {x: y})]` | runtime has `z`, extracts `y` | child has `x`, not `z` |

## Errors

| Category | Meaning |
|---|---|
| `script` | Hook load/import failure or exception; `phase` names the hook |
| `http` | Request build, connection, protocol, redirect, TLS or proxy error |
| `timeout` | HTTP timeout or run deadline |
| `extract` | Missing or non-JSON extraction target |
| `dependency` | Missing mapped dependency output |
| `variable` | Undefined variable, cycle or depth error while rendering |
| `config` | Runtime config/path error, e.g. missing CA bundle |
| `internal` | Unexpected framework error |

Assertion failures, including failed `test(ctx)` assertions, are assertion results with
`passed=false`, not errors. A task with either is `FAILED`.

## Concurrency

Graph state lives on the main thread. A `ThreadPoolExecutor(max_workers=N)` runs `TaskWorker.run`;
workers get finished dependency results and copy what they need. When a worker finishes, the main
thread updates the graph, propagates skips and submits newly ready tasks, so no extra locking is
needed. HTTP calls are synchronous HTTPX calls per task; `ScriptLoader` synchronizes module
loading, caches per task scope and releases that scope when the task finishes. Topological order
uses a min-heap keyed by configuration position, keeping large DAG ordering O((V+E) log V).
