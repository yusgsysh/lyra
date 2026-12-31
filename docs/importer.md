# Importers

The Bruno and Postman importers are one-way converters. They write a normal native `version: "1"`
project; the runtime never reads Bruno or Postman files.

```bash
uv run lyra import bruno ./bruno-project -o ./api-project
lyra import opencollection ./open-collection -o ./api-project   # or: lyra import bruno ./open-collection
uv run lyra import postman collection.json -o ./api-project
uv run lyra import postman collection.json -o ./api-project -e staging.postman_environment.json
uv run lyra validate ./api-project
```

Output rules for both:

- `-o/--output` must be new or an existing empty directory. Existing content is never overwritten.
- Generated files: `project.yaml`, `collections/*.yaml`, `requests/*.yaml`, `environments/*.yaml`
  when environments exist, `migration/scripts/*`, `migration/migration.json`,
  `migration/MIGRATION.md`.
- Default settings are `timeout: 30` and `retry: {attempts: 1, delay: 0}`.
- The import command exits `0` after writing files even if manual work remains. Check the migration
  report, then run `lyra validate`.
- Nothing is dropped silently. Skipped, inactive and unconvertible items each get a migration entry.
- Symbolic links inside the source tree are not followed; they are reported as `unsupported`.

## JavaScript

JavaScript is copied out for manual porting. It is never executed or translated to Python.

- Bruno `script:pre-request`, `script:post-response`, `tests` blocks and Postman `prerequest`,
  `test`, `post-response` events are saved under `migration/scripts/` with names that identify the
  scope and hook, such as `auth-login.pre_request.js`, `users-list-users.test.js` or
  `collection.pre_request.js`.
- Each file gets a `manual` migration item with category `javascript` and the artifact path.
- Generated request files have no `scripts:` entries. Rewrite what you need as Python hooks and add
  them under `scripts:` yourself.

## Migration report

`migration/migration.json` and `migration/MIGRATION.md` list every item:

| Status | Meaning |
|---|---|
| `converted` | Converted without caveats |
| `partial` | Converted with a caveat, e.g. a disabled entry skipped, invalid JSON kept as raw text, or an unresolved path variable left as a placeholder |
| `unsupported` | No native equivalent; original content is saved where practical |
| `manual` | Needs manual work, such as JavaScript, secret values or Bruno post-response variable blocks |

The JSON report has `schema_version`, `source` (`format`, `name`), `generated_at`, `summary` and
`items`. Each item records status, category, request ID, source location, message and artifact. The
Markdown report has the summary and a table of the same items.

## Bruno

Source is a directory containing `bruno.json`. Names listed in `ignore` are skipped. `.bru` files
are parsed with a scanner that respects braces, brackets, strings and comments, so JSON or JS
bodies containing `}` don't end a block early.

| Bruno | Native YAML |
|---|---|
| `bruno.json` `name` | Project `name` (`--name` overrides) |
| Top-level folders | One collection per folder, named from folder `meta.name` or the directory; root-level requests go in `Root` |
| Request path | Task/request ID from the slugified relative path (`Auth/Login.bru` -> `auth-login`); clashes get numeric suffixes |
| `meta.name`, `meta.tags`, `meta.seq`, `docs` | Request `name`, `tags`, order, `description` |
| Method block URL | `request.method` and `request.url` |
| `params:query` | `request.params`; duplicates become lists; disabled `~` entries skipped with `partial` |
| Request/collection/folder `headers` | `request.headers`; folder and collection headers are inherited, request values override case-insensitively; disabled entries skipped with `partial` |
| `body:json` | `request.body.json`; invalid JSON stays as `raw` with `content_type: application/json` and `partial` |
| `body:text`, `body:xml` | `body.raw` with `text/plain` / `application/xml` |
| `body:form-urlencoded` | `body.form`; duplicates become lists; disabled fields skipped with `partial` |
| `body:multipart-form` | `body.multipart`; `@file(path)` becomes `{file: path}` |
| `body:graphql` | `body.json: {query, variables}`; invalid variables JSON becomes `{}` with `partial` |
| `body:sparql` | Extracted to an artifact and marked `unsupported`; body omitted |
| `auth:basic`, `auth:bearer`, `auth:apikey` | Matching `request.auth`; API key `in`/`placement` maps to header or query |
| Other auth (`digest`, `oauth2`, `awsv4`, `ntlm`, ...) | `unsupported`, auth omitted |
| Method `auth: none` | Explicitly no auth, overriding inherited auth |
| Inherited collection/folder auth | Used when the request has no explicit auth |
| `vars:pre-request` (static pairs) | Variables on the request; request values override inherited ones |
| `vars:post-response` | Extracted to `migration/scripts/<id>.post_response_vars.txt` with `manual` |
| `assert` block | Converted to declarative assertions where supported; unsupported lines reported |
| Script blocks | Extracted JS plus `manual`; never attached |
| `meta.dependsOn` / `depends_on` or a `depends_on` block | Resolved to `depends_on` IDs; unresolved or self references reported |
| Unknown blocks | `unsupported` entry naming the block |
| File with no method block or URL | Skipped with an `unsupported` entry naming the file and reason |

Bruno environments (`environments/*.bru`, sorted) become `environments/<slug>.yaml`, with the
environment `name` set to the slug. `project.environments.default` is `development` if present,
otherwise the first environment; if there are none, no default is set. `vars` becomes `variables`.
`vars:secret` becomes `secrets: {name: {source: environment, key: name}}`; secret values are never
copied, and a `manual` item explains how to provide them. Plain `vars` entries with credential-like
names are still copied but get a `manual` warning that the generated YAML contains them in
plaintext.

Assertions use `target: operator argument`:

| Bruno | Native |
|---|---|
| `res.status` + `eq N` | `status: N` |
| `res.body`, `res.body.path`, `res.body[0]...` | `json: {path: ...}` (`res.body` is path `$`) |
| `res.headers.name`, `res.headers["Name"]` | `header: {name: ...}` |
| `res.responseTime` | `response_time` |

Operators `eq`, `neq`, `gt`, `gte`, `lt`, `lte`, `contains`, `matches` and `in` map to the same
native operators (`gt`/`lt` on response time map to `greater_than`/`less_than`). `startsWith` and
`endsWith` become anchored `matches` regexes. `isDefined`/`isUndefined` become `exists` true/false,
`isNull`/`isNotNull` compare to `null`, and `isNumber`/`isString`/`isBoolean`/`isArray`/`isObject`
become `type`. Anything else, or anything that fails native schema validation, gets an
`unsupported` entry with the original line.

Bruno has no standard dependency field. `depends_on` is read only from the explicit metadata or
block described above. Target references can be a generated task ID, a relative `.bru` path with or
without `.bru`, or a unique file stem. Folder order and `seq` don't imply dependencies.

## OpenCollection (Bruno YAML)

OpenCollection is Bruno's YAML collection format: `opencollection.yml` at the collection root,
`folder.yml` in folders, and `.yml` request/environment files. `lyra import opencollection DIR`
imports it directly; `lyra import bruno DIR` auto-detects it as well.

| OpenCollection | Native YAML |
|---|---|
| `info.name` | Project `name` (`--name` overrides) |
| Top-level folders | One collection per folder, named from `folder.yml` `info.name` or the directory; root-level requests go in `Root` |
| Request path | Task/request ID from the slugified relative path (`Auth/Login.yml` -> `auth-login`); clashes get numeric suffixes |
| `info.name`, `info.tags`, `info.seq`, `info.description` / `docs` | Request `name`, `tags`, order, `description` |
| `http.method` / `http.url` (`graphql.method` / `graphql.url`) | `request.method` and `request.url`; GraphQL requests also work |
| `http.params` (`type: query`) | `request.params`; duplicates become lists; disabled entries skipped with `partial` |
| `http.params` (`type: path`) | Enabled values substituted into the URL; skipped disabled entries reported; remaining `:name` segments become `{{name}}` with `partial` |
| Request/collection/folder `headers` (collection and folder use `request.headers`) | `request.headers`; folder and collection headers are inherited, request values override case-insensitively; disabled entries skipped with `partial` |
| `http.body` `type: json` | `request.body.json`; invalid JSON stays as `raw` with `content_type: application/json` and `partial` |
| `http.body` `type: text` / `xml` | `body.raw` with `text/plain` / `application/xml` |
| `http.body` `type: form-urlencoded` | `body.form`; duplicates become lists; disabled fields skipped with `partial` |
| `http.body` `type: multipart-form` | `body.multipart`; file parts become `{file: ...}` (with optional `content_type`) |
| `http.body` `type: file` | `body.file`; the selected/first file variant is used |
| `http.body` `type: sparql` | Extracted to an artifact and marked `unsupported`; body omitted |
| `graphql.body` `{query, variables}` | `body.json: {query, variables}`; invalid variables JSON becomes `{}` with `partial` |
| `http.auth` / `graphql.auth` (`basic`, `bearer`, `apikey`) | Matching `request.auth`; API key `placement` maps to header or query; `inherit` uses parent auth; `none` overrides inherited auth |
| Other auth (`digest`, `oauth1`, `oauth2`, `awsv4`, `ntlm`, ...) | `unsupported`, auth omitted |
| Collection/folder `request.auth` | Used when the request has no explicit auth |
| Collection/folder `request.variables`, `runtime.variables` | Variables on the request; request values override inherited ones; typed values are preserved; disabled entries skipped with `partial` |
| `runtime.assertions` | Converted with the same operator mapping as `.bru` assertions; disabled entries skipped with `partial`; unsupported lines reported |
| `runtime.scripts` / collection/folder `request.scripts` | Extracted JS under `migration/scripts/<prefix>.<hook>.js` with `manual`; `before-request`/`after-response`/`tests` map to `pre_request`/`post_response`/`test` |
| `settings.followRedirects` / `settings.timeout` (ms) | `request.follow_redirects` / `request.timeout` (seconds); other settings are reported `unsupported` |
| Unknown fields / runtime actions / inline `items` | Reported `unsupported` |

Environments live in `environments/*.yml` (or inline `config.environments`) and become
`environments/<slug>.yaml`. Scalar and typed values (`{type, data}`) are converted to native YAML
types. `secret: true` entries become `secrets: {name: {source: environment, key: name}}`; their
values are never copied and a `manual` item explains how to provide them. Credential-like
non-secret entries are copied with a `manual` plaintext warning. `disabled: true` entries
are skipped with `partial`. `extends` inheritance is not resolved (reported `partial`). The default
environment comes from `extensions.bruno.presets.defaultEnvironment` when present, otherwise
`development` if present, otherwise the first environment.

Multiple body variants (lists with `selected`) import only the selected or first variant and report
`partial`. Nested directories that contain their own `opencollection.yml` are reported
`unsupported` and skipped; import them separately.

## Postman

Postman collections must be Collection **v2.1** JSON (`info.schema` containing `v2.1`). A different
declared version is rejected; a missing schema is accepted with a `partial` notice. Environment
files are passed with repeatable `-e/--environment`.

| Postman | Native YAML |
|---|---|
| `info.name`, `info.description` | Project `name` (`--name` overrides), `description` |
| Collection `variable[]` | Project variables. Disabled entries skipped with `partial`; secret values are not copied and get `manual` items |
| Nested folders | One collection per top-level folder, or `Root`; IDs use the full item path (`users-list-users`) |
| `request.method`, `url` | `request.method`, URL plus `params` |
| `url.query[]` | `params`; duplicates become lists; disabled entries skipped with `partial`; when a structured query exists, the raw query is removed from the URL |
| `url.variable[]` (`:id`) | Enabled values substituted into the URL; remaining `:name` segments become `{{name}}` with `partial`; disabled entries skipped with `partial` |
| `header[]` | `headers`; disabled skipped with `partial`; case-insensitive duplicates keep the last value and report `partial` |
| `body.mode: raw` | JSON body when language or Content-Type says JSON and parsing succeeds; otherwise raw with inferred Content-Type. Invalid JSON raw stays raw with `partial` |
| `body.mode: urlencoded` | `body.form`; duplicates become lists; disabled fields skipped with `partial` |
| `body.mode: formdata` | `body.multipart`; text fields stay strings; files become `{file: src, content_type?, filename?}`; arrays of `src` produce repeated parts |
| `body.mode: graphql` | `body.json: {query, variables}`; invalid variables become `{}` with `partial` |
| `body.mode: file` | `body.file`; missing `src` reported `unsupported` |
| `body.mode: none` or missing | No body |
| Other body modes | `unsupported`, body omitted |
| Request `auth` | Bearer, basic, API key and `noauth` map to `request.auth`; `noauth` clears inherited auth. Other types reported `unsupported` |
| Missing request auth | Inherits folder auth, then collection auth |
| Collection/folder events | Extracted JS with `collection.*` / `folder-*` prefixes and `manual` entries |
| Request events | Extracted JS as `<request-id>.<hook>[-N].js` with `manual` entries |
| `description` | Request `description` |
| `response[]` examples, `protocolProfileBehavior` | Reported `unsupported`, not converted |
| Unsupported HTTP method (e.g. `TRACE`) | Request skipped with `unsupported` |
| Malformed items | Reported individually |

Postman test scripts don't generate assertions; they are JavaScript and are extracted for manual
rewriting.

Environment JSON files need a `values` array. Each becomes `environments/<slug>.yaml` with the slug
of the environment name (`Staging` -> `staging`). Enabled non-secret values go to `variables`;
credential-like names not typed as `secret` are copied with a `manual` plaintext warning.
Secrets become `secrets: {key: {source: environment, key: key}}` with a `manual` notice; their
values are never written to YAML. Disabled entries are skipped with `partial`. Default environment
is `development` if present, otherwise the first file in argument order.

Dynamic Postman variables (`{{$randomInt}}`, `{{$guid}}`, etc.), OAuth2/AWS auth flows and scripts
need Python hooks. Collection variables become project-level; secret collection variables are left
for manual provisioning.
