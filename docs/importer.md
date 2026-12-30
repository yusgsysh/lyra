# Importers: Bruno and Postman → native YAML

Importers are one-way converters. Their output is the same native `version: "1"` YAML project the
engine executes; no Bruno/Postman structures are used at runtime. Importers do not import the engine.

```bash
uv run apitest import bruno ./bruno-project -o ./api-project
uv run apitest import postman collection.json -o ./api-project
uv run apitest import postman collection.json -o ./api-project -e staging.postman_environment.json
uv run apitest validate ./api-project
```

Output rules (both importers):

- `-o/--output` must be a new directory or an existing **empty** directory. Non-empty targets are
  rejected before any file is written; existing data is never overwritten.
- Generated layout: `project.yaml`, `collections/*.yaml`, `requests/*.yaml`, `environments/*.yaml`
  (when environments exist), `migration/scripts/*`, `migration/migration.json`,
  `migration/MIGRATION.md`.
- The project uses default `timeout: 30` and `retry: {attempts: 1, delay: 0}`.
- The import command exits `0` once files are written, even when manual migration is required;
  review the migration summary/report. Use `apitest validate` to confirm the generated project.
- Nothing is silently dropped: every skipped/inactive/unconvertible item has a migration entry.

## JavaScript policy

**JavaScript is never executed and never automatically translated to Python.**

- `script:pre-request` / `script:post-response` / `tests` blocks (Bruno) and `prerequest` / `test` /
  `post-response` events (Postman) are copied verbatim to `migration/scripts/` with a filename that
  identifies scope, request and target hook (e.g. `auth-login.pre_request.js`,
  `users-list-users.test.js`, `collection.pre_request.js`, `folder-admin.test.js`).
- Each is recorded with status `manual`, category `javascript`, source location and artifact path.
- Request YAML files are generated **without** `scripts:` entries; extracted JS is never wired into
  execution. Rewrite needed logic in Python (`pre_request(ctx)`, `post_response(ctx)`, `test(ctx)`)
  and reference the file under `scripts:`.
- No Node.js, Bun, Deno or QuickJS is invoked at any point.

## Migration report

`migration/migration.json` and `migration/MIGRATION.md` classify every finding:

| Status | Meaning |
|---|---|
| `converted` | Fully converted (项目、请求、环境、集合摘要等) |
| `partial` | Converted with a caveat: a disabled entry was skipped, invalid JSON body kept as raw text, an unresolved path-variable placeholder was created, GraphQL variables could not be parsed, missing mapping output, etc. |
| `unsupported` | No native equivalent / unsupported type; original content extracted where meaningful and reported |
| `manual` | Requires a manual rewrite or configuration step (every JavaScript block, secret values, Bruno post-response variable blocks) |

The Markdown report includes the JavaScript policy, summary counts and a table of all items with
status, category, request ID, source (`file#item/path` for Postman), message and artifact. The JSON
report contains `schema_version`, `source` (`format`, `name`), `generated_at`, `summary` counts and
the full `items` array. `migration/scripts/` contains extracted original artifacts referenced by the
items.

## Bruno importer

Recognises a directory containing `bruno.json` (`name`; optional `ignore` names are skipped;
`environments/` is handled separately). `.bru` files are parsed with a brace/bracket-aware scanner
that respects strings and comments, so nested JSON/JavaScript bodies containing `}` do not terminate
blocks early.

### Mapping

| Bruno | Native YAML |
|---|---|
| `bruno.json` `name` | project `name` (override with `--name`) |
| Folders (`folder.bru` meta `name`, nested folders) | Collection per **top-level folder** (named from the top folder's `meta.name` or directory); requests keep their folder path in IDs. Root-level requests go to a `Root` collection. |
| Request file path | Task/request ID = slugified relative path (`Auth/Login.bru` → `auth-login`); collisions get numeric suffixes |
| `meta.name`, `meta.tags`, `meta.seq`, `docs` | Request `name`, `tags` (lowercased), ordering, `description` |
| HTTP method block (`get`, `post`, `put`, `patch`, `delete`, `head`, `options`) | `request.method`; method block `url` → `request.url` |
| `params:query` | `request.params` (duplicate keys become lists; `~` disabled entries skipped + `partial`) |
| `headers` | `request.headers` (case-insensitive override of inherited headers; `~` disabled skipped + `partial`) |
| Collection/folder `headers` | Inherited defaults for requests in that folder tree |
| `body:json` | `request.body.json` (parsed JSON). Invalid JSON is preserved as `body.raw` with `content_type: application/json` + `partial`. |
| `body:text` / `body:xml` | `body.raw` with `content_type` `text/plain` / `application/xml` |
| `body:form-urlencoded` | `body.form` mapping (duplicates → lists; disabled fields skipped + `partial`) |
| `body:multipart-form` | `body.multipart`; `@file(path)` values become `{file: path}`; other values stay strings |
| `body:graphql` (+ `body:graphql:vars`) | `body.json: {query, variables}`; invalid variables JSON → empty variables + `partial` |
| `body:sparql` | No native equivalent; extracted to migration artifact + `unsupported`, body omitted |
| `auth:basic` / `auth:bearer` / `auth:apikey` | `request.auth` `basic` / `bearer` / `api_key` (`placement`/`in` → `header` or `query`) |
| `auth:digest`, `oauth2`, `awsv4`, `ntlm`, etc. | `unsupported` report entry, auth omitted |
| Method block `auth: none` | Explicitly no auth (overrides inherited collection/folder auth) |
| No method auth and no auth block | Inherits most-derived collection/folder auth if defined |
| `auth:bearer` etc. at collection/folder level | Inherited default auth for requests without explicit auth |
| `vars:pre-request` (static `key: value` pairs) at collection/folder/request level | Variables in the corresponding request `variables` (request overrides inherited) |
| `vars:post-response` | Extracted to `migration/scripts/<id>.post_response_vars.txt` + `manual` (dynamic logic cannot be translated) |
| `assert` block | Converted to declarative assertions where possible (see below); unsupported lines reported individually |
| `script:pre-request`, `script:post-response`, `tests` (and other `script:*`) | Extracted JS files + `manual` items; never attached to the request |
| `meta.dependsOn` / `meta.depends_on` list, or a `depends_on` block | Resolved to collection entry `depends_on: [ids]` where a target can be found; unresolved/self references reported (`partial`/`unsupported`) |
| Unknown blocks (`examples`, etc.) | `unsupported` report entry with block name |
| File without a recognised HTTP method block or without URL | Not imported; `unsupported` entry names the file/reason (not silent) |

### Bruno environments

`environments/*.bru` (sorted) become `environments/<slug>.yaml` (`slug = slugify(file stem)`), with
the environment's YAML `name` set to that slug. `project.environments.default` is `development` if
present, otherwise the first sorted environment; if no environments exist, no default is set.

- `vars { key: value }` → `variables`.
- `vars:secret [ name ... ]` (or `{ name: ... }`) → `secrets: {name: {source: environment, key: name}}`.
  Secret **values are never copied**. A `manual` report entry explains how to set the environment
  variable or switch the source to `encrypted`.

### Bruno assertion conversion

Lines are `target: operator argument`.

| Bruno target | Native assertion |
|---|---|
| `res.status` with `eq N` | `status: N` |
| `res.body`, `res.body.path`, `res.body[0]...` | `json: {path: ...}` (root `res.body` → path `$`) |
| `res.headers.name` / `res.headers["Name"]` | `header: {name: ...}` |
| `res.responseTime` | `response_time` |

| Bruno operator | Native operator |
|---|---|
| `eq` | `equals` |
| `neq` | `not_equals` |
| `gt`, `gte`, `lt`, `lte` | same (numeric only; for `res.responseTime`: `lt`/`lte` → `less_than`, `gt`/`gte` → `greater_than`) |
| `contains` | `contains` |
| `matches` | `matches` |
| `startsWith` / `endsWith` | `matches` with anchored escaped regex |
| `in` | `in` (list) |
| `isDefined` / `isUndefined` | `exists: true` / `exists: false` |
| `isNull` / `isNotNull` | `equals: null` / `not_equals: null` |
| `isNumber` / `isString` / `isBoolean` / `isArray` / `isObject` | `type: number/string/boolean/array/object` |

Unsupported operators (e.g. `length`), invalid combinations, and assertions that fail native
schema validation are reported with the original line as `unsupported` and omitted.

### Bruno dependencies

Bruno has no standard request-dependency field. `apitest` converts an explicit `dependsOn` /
`depends_on` list in `meta` or a `depends_on { ... }` block when present. References may use the
generated task ID, the relative `.bru` path (with or without extension), or a unique file stem.
Sibling/ordering semantics implied by folders or `seq` are not treated as dependencies.

## Postman importer

Accepts **Postman Collection v2.1** JSON (`info.schema` containing `v2.1`). Other declared schema
versions are rejected with a clear error; a missing schema is accepted with a `partial` notice
assuming v2.1. Environments are separate Postman environment JSON files passed with `-e/--environment`
(repeatable).

### Mapping

| Postman | Native YAML |
|---|---|
| `info.name`, `info.description` | Project `name` (override `--name`), project `description` |
| `variable[]` | Project-level `variables` (shared by all imported requests). `disabled: true` skipped + `partial`. `type: "secret"` value is **not copied**; reported `manual` for secret provisioning. |
| `item[]` folders (nested) | Requests grouped into one collection per top-level folder (or `Root`); IDs from the full folder/item path (`users-list-users`) |
| `request.method`, `url` (string or object `raw`/host/path/query/variable) | `request.method`, `request.url` + `request.params` |
| `url.query[]` | `params`; enabled entries preserved (duplicate keys → lists); disabled skipped + `partial`; when the structured list exists the raw query is removed from `url` (if the list is empty but raw has a query, raw query is preserved as params) |
| `url.variable[]` (`:id` path variables) | Enabled values substituted into the URL; remaining `:name` path segments become `{{name}}` placeholders with a `partial` notice; disabled entries skipped + `partial` |
| `header[]` | `headers`; disabled skipped + `partial`; duplicate names (case-insensitive) keep the last value + `partial` |
| `body.mode: raw` | `json` when language/Content-Type indicates JSON and parsing succeeds; otherwise `raw` with inferred or header Content-Type. Invalid JSON raw is kept as raw + `partial`. |
| `body.mode: urlencoded` | `body.form`; duplicates → lists; disabled skipped + `partial` |
| `body.mode: formdata` | `body.multipart`; text fields as strings; file fields as `{file: src, content_type?, filename?}` (a `src` array produces repeated parts); disabled/missing src reported |
| `body.mode: graphql` | `body.json: {query, variables}`; variables parsed from JSON text (or mapping); invalid variables → `{}` + `partial` |
| `body.mode: file` | `body.file: src` (+ `content_type` from Content-Type header); missing src reported `unsupported` |
| `body.mode: none` / absent | No body |
| Other body modes | `unsupported`, body omitted |
| Request `auth` (bearer/basic/apikey/noauth) | `request.auth`. `noauth` explicitly clears inherited auth. Unsupported types (oauth2, digest, awsv4, ...) reported `unsupported`, auth omitted. |
| Missing request `auth` | Inherits folder auth, else collection auth |
| Collection/folder `event[]` scripts | Extracted to `migration/scripts/` with `collection.*` / `folder-<path>.*` prefixes and `manual` entries (scope-level, no request ID); scope JS is not attached to requests |
| Request `event[]` scripts (`prerequest`, `test`, `postresponse`) | Extracted as `<request-id>.<hook>[-N].js` + `manual` entries, never attached |
| Item `description` / request description | `description` |
| `response[]` saved examples | `unsupported` report entry (count included) |
| `protocolProfileBehavior` | `unsupported` report entry, not converted |
| Unsupported HTTP method (e.g. `TRACE`) | Request skipped with `unsupported` entry |
| Malformed items/fields | Reported individually; never silently ignored |

Generated request files contain only `request` configuration and descriptions; there are no
declarative assertions inferred from Postman test scripts (they are JavaScript and extracted for
manual rewrite).

### Postman environments

`-e/--environment` JSON files need a `values` array. Each becomes `environments/<slug>.yaml` with
`name` = slug of the Postman environment name (`Staging` → `staging`):

- enabled non-secret values → `variables`
- `type: "secret"` → `secrets: {key: {source: environment, key: key}}` with a `manual` notice; the
  secret **value is never written** to YAML
- disabled entries (`enabled: false`) → skipped + `partial`
- invalid secret identifiers or malformed entries → `unsupported`

`project.environments.default` is `development` if present, otherwise the first environment in
argument order; with no environment files, no default environment is written. Environment files may
also be added later by hand.

### Limitations

- Postman JavaScript (including test assertions, dynamic variables, `pm.*` scripts, pre-request
  signing) is never executed or translated.
- Postman dynamic variables (`{{$randomInt}}`, `{{$guid}}`, etc.), OAuth2 flows, AWS signature and
  other script-driven auth are not resolved; they need manual implementation in Python hooks.
- Saved response examples, cookies, certificates and protocol profile behaviors are not converted
  and are reported.
- Collection variables become project-level variables; secret collection variables are omitted and
  reported for manual provisioning.
