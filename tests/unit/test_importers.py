from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from lyra.core.exceptions import ConfigError, ImportFailedError
from lyra.core.project import validate_project
from lyra.importers.base import MigrationStatus, write_imported_project
from lyra.importers.bruno import BrunoImporter, parse_bru_blocks
from lyra.importers.postman import PostmanImporter


def read_yaml(path: Path):
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


# ---------------------------------------------------------------------------
# Bruno fixtures
# ---------------------------------------------------------------------------


def make_bruno(root: Path) -> Path:
    src = root / "bruno-src"
    src.mkdir(parents=True)
    write(src / "bruno.json", json.dumps({"version": "1", "name": "My API", "type": "collection"}))
    write(
        src / "collection.bru",
        """
headers {
  X-Root: root
}

script:pre-request {
  // collection level comment with a brace } in it
  const marker = "}";
  console.log("collection level");
}
""",
    )
    write(
        src / "environments" / "Dev.bru",
        """
vars {
  base_url: http://localhost:3000
  username: demo
}

vars:secret [
  api_key
]
""",
    )
    write(
        src / "Auth" / "folder.bru",
        """
meta {
  name: Auth Folder
}

headers {
  X-Folder: folder
}

auth:bearer {
  token: {{token}}
}
""",
    )
    write(
        src / "Auth" / "Login.bru",
        """
meta {
  name: Login
  seq: 1
  tags: [smoke, authentication]
  dependsOn: [Health]
}

post {
  url: {{base_url}}/login
  body: json
  auth: bearer
}

params:query {
  debug: true
  ~disabled_param: x
}

headers {
  Content-Type: application/json
  ~X-Off: nope
}

body:json {
  {
    "username": "{{username}}",
    "password": "secret",
    "nested": {"a": [1, 2, {"b": true}]}
  }
}

auth:bearer {
  token: {{token}}
}

script:pre-request {
  bru.setVar("x", 1);
}

tests {
  test("status", function() {
    expect(res.status).to.equal(200);
  });
}

assert {
  res.status: eq 200
  res.body.code: eq 0
  res.body.data.id: isNumber
  res.headers.content-type: contains application/json
  res.responseTime: lt 1000
  res.body.unsupported: length 3
}

docs {
  Login documentation
}
""",
    )
    write(
        src / "Auth" / "Profile.bru",
        """
meta {
  name: Profile
  seq: 2
}

get {
  url: {{base_url}}/profile
  body: none
}

assert {
  res.status: eq 200
  res.body.name: matches ^Demo
  res.body.empty: isDefined
}
""",
    )
    write(
        src / "Health.bru",
        """
meta {
  name: Health
  seq: 1
  tags: [smoke]
}

get {
  url: {{base_url}}/health
  body: none
}

assert {
  res.status: eq 200
}
""",
    )
    write(
        src / "Form.bru",
        """
meta {
  name: Form
  seq: 3
}
post {
  url: {{base_url}}/form
  body: formUrlEncoded
  auth: none
}
body:form-urlencoded {
  a: 1
  b: two
  ~off: x
}
""",
    )
    write(
        src / "Multi.bru",
        """
meta {
  name: Multi
  seq: 4
}
post {
  url: {{base_url}}/upload
  body: multipartForm
  auth: none
}
body:multipart-form {
  title: hello
  avatar: @file(./avatar.png)
}
""",
    )
    write(
        src / "Text.bru",
        """
meta {
  name: Text
  seq: 5
}
post {
  url: {{base_url}}/text
  body: text
  auth: none
}
body:text {
  hello text
}
""",
    )
    write(
        src / "Graph.bru",
        """
meta {
  name: Graph
  seq: 6
}
post {
  url: {{base_url}}/graphql
  body: graphql
  auth: none
}
body:graphql {
  query { users { id } }
}
body:graphql:vars {
  {"limit": 5}
}
""",
    )
    write(
        src / "Sparql.bru",
        """
meta {
  name: Sparql
  seq: 7
}
post {
  url: {{base_url}}/sparql
  body: sparql
  auth: none
}
body:sparql {
  SELECT * WHERE { ?s ?p ?o }
}
""",
    )
    write(
        src / "Digest.bru",
        """
meta {
  name: Digest
  seq: 8
}
post {
  url: {{base_url}}/digest
  body: none
  auth: digest
}
auth:digest {
  username: u
  password: p
}
examples {
  something unsupported
}
""",
    )
    write(
        src / "Weird.bru",
        """
meta {
  name: Weird
}
propfind {
  url: {{base_url}}/weird
}
""",
    )
    return src


def test_bruno_block_parser_handles_nested_braces_strings_and_comments() -> None:
    text = '''
meta {
  name: Login
}
tests {
  // } comment brace
  const s = "}}";
  if (true) { console.log({a: 1}); }
}
body:json {
  {"a": {"b": [1, 2]}}
}
'''
    blocks = parse_bru_blocks(text)
    assert set(blocks) == {"meta", "tests", "body:json"}
    assert 'const s = "}}"' in blocks["tests"]
    assert "console.log({a: 1})" in blocks["tests"]
    assert json.loads(blocks["body:json"]) == {"a": {"b": [1, 2]}}
    with pytest.raises(ImportFailedError, match="Unclosed"):
        parse_bru_blocks("meta {\n  name: x\n")


def test_bruno_import_full(tmp_path: Path) -> None:
    src = make_bruno(tmp_path)
    result = BrunoImporter().import_project(src)
    out = tmp_path / "out"
    write_imported_project(out, result)
    summary = validate_project(out)
    assert summary.requests == 9  # Weird.bru (unknown method) was not imported
    assert summary.collections == 2
    assert summary.environments == ["dev"]
    assert summary.environment == "dev"
    assert summary.name == "My API"

    project = read_yaml(out / "project.yaml")
    assert [c["file"] for c in project["collections"]] == ["collections/auth.yaml", "collections/root.yaml"]
    auth_collection = read_yaml(out / "collections/auth.yaml")
    assert auth_collection["name"] == "Auth Folder"
    assert [r["id"] for r in auth_collection["requests"]] == ["auth-login", "auth-profile"]
    login_entry = auth_collection["requests"][0]
    assert login_entry["depends_on"] == ["health"]
    root_collection = read_yaml(out / "collections/root.yaml")
    assert root_collection["name"] == "Root"
    assert [r["id"] for r in root_collection["requests"]] == ["health", "form", "multi", "text", "graph", "sparql", "digest"]

    # Headers inherit root + folder, request overrides; disabled entries are skipped.
    login = read_yaml(out / "requests" / "auth-login.yaml")
    assert login["name"] == "Login"
    assert login["tags"] == ["smoke", "authentication"]
    assert login["description"].strip() == "Login documentation"
    spec = login["request"]
    assert spec["method"] == "POST"
    assert spec["url"] == "{{base_url}}/login"
    assert spec["params"] == {"debug": "true"}
    assert spec["headers"] == {"X-Root": "root", "X-Folder": "folder", "Content-Type": "application/json"}
    assert spec["body"]["json"] == {
        "username": "{{username}}",
        "password": "secret",
        "nested": {"a": [1, 2, {"b": True}]},
    }
    assert spec["auth"] == {"type": "bearer", "token": "{{token}}"}
    # Remaining declarative assertions converted; unsupported one is reported.
    kinds = [next(iter(a)) for a in login["assertions"]]
    assert kinds == ["status", "json", "json", "header", "response_time"]
    assert login["assertions"][2]["json"] == {"path": "data.id", "type": "number"}
    assert login["assertions"][4] == {"response_time": {"less_than": 1000}}
    assert "scripts" not in login

    # Folder auth inherited when the request defines none.
    profile = read_yaml(out / "requests" / "auth-profile.yaml")
    assert profile["request"]["auth"] == {"type": "bearer", "token": "{{token}}"}
    assert [next(iter(a)) for a in profile["assertions"]] == ["status", "json", "json"]

    # Body conversions.
    assert read_yaml(out / "requests" / "form.yaml")["request"]["body"] == {"form": {"a": "1", "b": "two"}}
    assert read_yaml(out / "requests" / "multi.yaml")["request"]["body"] == {
        "multipart": {"title": "hello", "avatar": {"file": "./avatar.png"}}
    }
    text_req = read_yaml(out / "requests" / "text.yaml")["request"]
    assert text_req["body"]["raw"].strip() == "hello text"
    assert text_req["body"]["content_type"] == "text/plain"
    graph_req = read_yaml(out / "requests" / "graph.yaml")["request"]
    assert graph_req["body"] == {"json": {"query": "query { users { id } }", "variables": {"limit": 5}}}
    sparql_req = read_yaml(out / "requests" / "sparql.yaml")["request"]
    assert "body" not in sparql_req
    digest_req = read_yaml(out / "requests" / "digest.yaml")["request"]
    assert "auth" not in digest_req

    # Environment.
    env = read_yaml(out / "environments" / "dev.yaml")
    assert env["variables"] == {"base_url": "http://localhost:3000", "username": "demo"}
    assert env["secrets"] == {"api_key": {"source": "environment", "key": "api_key"}}

    # JavaScript extraction: verbatim artifacts, never executable hooks.
    scripts_dir = out / "migration" / "scripts"
    login_pre = (scripts_dir / "auth-login.pre_request.js").read_text()
    assert 'bru.setVar("x", 1);' in login_pre
    login_test = (scripts_dir / "auth-login.test.js").read_text()
    assert "expect(res.status).to.equal(200)" in login_test
    assert (scripts_dir / "collection.pre_request.js").is_file()
    assert not (out / "scripts").exists()

    manifest = json.loads((out / "migration" / "migration.json").read_text())
    assert manifest["source"] == {"format": "bruno", "name": "My API"}
    by_artifact = {i.get("artifact"): i for i in manifest["items"] if i.get("artifact")}
    assert by_artifact["migration/scripts/auth-login.pre_request.js"]["status"] == "manual"
    assert by_artifact["migration/scripts/auth-login.pre_request.js"]["request_id"] == "auth-login"
    assert by_artifact["migration/scripts/auth-login.test.js"]["category"] == "javascript"
    statuses = manifest["summary"]
    assert statuses["manual"] >= 3 and statuses["unsupported"] >= 2 and statuses["partial"] >= 1
    messages = " ".join(item["message"] for item in manifest["items"])
    assert "length 3" in messages  # unsupported assertion reported, not silent
    assert "digest" in messages
    assert "propfind" in messages or "method block" in messages
    assert "sparql" in messages.lower()
    assert "disabled_param" in messages
    assert "api_key" in messages
    markdown = (out / "migration" / "MIGRATION.md").read_text()
    assert "JavaScript policy" in markdown and "manual" in markdown
    assert "完全转换" in markdown and "需要手工迁移" in markdown


def test_bruno_import_errors_and_non_empty_output(tmp_path: Path) -> None:
    with pytest.raises(ImportFailedError, match="not a directory"):
        BrunoImporter().import_project(tmp_path / "missing")
    empty = tmp_path / "not-bruno"
    empty.mkdir()
    with pytest.raises(ImportFailedError, match="Not a Bruno collection"):
        BrunoImporter().import_project(empty)

    src = make_bruno(tmp_path)
    result = BrunoImporter().import_project(src)
    out = tmp_path / "existing"
    out.mkdir()
    (out / "keep.txt").write_text("do not overwrite")
    with pytest.raises(ConfigError, match="not empty"):
        write_imported_project(out, result)
    assert (out / "keep.txt").read_text() == "do not overwrite"
    assert not (out / "project.yaml").exists()


# ---------------------------------------------------------------------------
# Postman fixtures
# ---------------------------------------------------------------------------


def postman_collection() -> dict:
    return {
        "info": {
            "name": "Postman Demo",
            "description": "Postman collection description",
            "schema": "https://schema.getpostman.com/json/collection/v2.1.0/collection.json",
        },
        "auth": {"type": "bearer", "bearer": [{"key": "token", "value": "{{collection_token}}"}]},
        "event": [
            {"listen": "prerequest", "script": {"type": "text/javascript", "exec": ["console.log('collection');"]}}
        ],
        "variable": [
            {"key": "base_url", "value": "http://localhost:3000"},
            {"key": "collection_token", "value": "tok"},
            {"key": "secret_var", "value": "do-not-copy", "type": "secret"},
            {"key": "off_var", "value": "no", "disabled": True},
        ],
        "item": [
            {
                "name": "Users",
                "item": [
                    {
                        "name": "List Users",
                        "event": [
                            {"listen": "prerequest", "script": {"exec": ["const a = 1; // }", "pm.variables.set('a', a);"]}},
                            {"listen": "test", "script": {"exec": ["pm.test('ok', () => pm.response.to.have.status(200));"]}},
                        ],
                        "request": {
                            "method": "GET",
                            "header": [
                                {"key": "Accept", "value": "application/json"},
                                {"key": "X-Off", "value": "x", "disabled": True},
                            ],
                            "url": {
                                "raw": "{{base_url}}/users?page=1&tag=a&tag=b&off=1",
                                "query": [
                                    {"key": "page", "value": "1"},
                                    {"key": "tag", "value": "a"},
                                    {"key": "tag", "value": "b"},
                                    {"key": "off", "value": "1", "disabled": True},
                                ],
                            },
                        },
                    },
                    {
                        "name": "Create User",
                        "request": {
                            "method": "POST",
                            "url": {
                                "raw": "{{base_url}}/users/:id",
                                "variable": [{"key": "id", "value": "{{user_id}}"}],
                            },
                            "header": [{"key": "Content-Type", "value": "application/json"}],
                            "body": {
                                "mode": "raw",
                                "raw": '{"name": "{{name}}"}',
                                "options": {"raw": {"language": "json"}},
                            },
                            "auth": {
                                "type": "apikey",
                                "apikey": [
                                    {"key": "key", "value": "api_key"},
                                    {"key": "value", "value": "{{api_key}}"},
                                    {"key": "in", "value": "query"},
                                ],
                            },
                        },
                    },
                    {
                        "name": "Update User",
                        "request": {
                            "method": "PUT",
                            "url": "{{base_url}}/users/7",
                            "auth": {"type": "noauth"},
                            "body": {
                                "mode": "urlencoded",
                                "urlencoded": [
                                    {"key": "role", "value": "user"},
                                    {"key": "role", "value": "admin"},
                                    {"key": "skip", "value": "x", "disabled": True},
                                ],
                            },
                        },
                    },
                    {
                        "name": "Upload",
                        "request": {
                            "method": "POST",
                            "url": "{{base_url}}/upload",
                            "auth": {"type": "noauth"},
                            "body": {
                                "mode": "formdata",
                                "formdata": [
                                    {"key": "note", "value": "hello", "type": "text"},
                                    {
                                        "key": "file",
                                        "type": "file",
                                        "src": "fixtures/sample.txt",
                                        "contentType": "text/plain",
                                    },
                                    {"key": "skipped", "value": "x", "disabled": True},
                                ],
                            },
                        },
                    },
                ],
            },
            {
                "name": "Admin",
                "auth": {
                    "type": "basic",
                    "basic": [
                        {"key": "username", "value": "admin"},
                        {"key": "password", "value": "{{admin_password}}"},
                    ],
                },
                "event": [{"listen": "test", "script": {"exec": ["pm.test('admin', function () {});"]}}],
                "item": [
                    {"name": "Me", "request": {"method": "GET", "url": "{{base_url}}/admin/me"}}
                ],
            },
            {
                "name": "Health",
                "request": {"method": "GET", "url": "{{base_url}}/health?x=1"},
                "response": [{"name": "example"}],
                "protocolProfileBehavior": {"disableBodyPruning": True},
            },
            {
                "name": "GraphQL",
                "request": {
                    "method": "POST",
                    "url": "{{base_url}}/graphql",
                    "auth": {"type": "noauth"},
                    "body": {
                        "mode": "graphql",
                        "graphql": {"query": "query { users { id } }", "variables": '{"limit": 5}'},
                    },
                },
            },
            {
                "name": "RawText",
                "request": {
                    "method": "POST",
                    "url": "{{base_url}}/text",
                    "auth": {"type": "noauth"},
                    "body": {
                        "mode": "raw",
                        "raw": "<x>hi</x>",
                        "options": {"raw": {"language": "xml"}},
                    },
                },
            },
            {
                "name": "Binary",
                "request": {
                    "method": "POST",
                    "url": "{{base_url}}/binary",
                    "auth": {"type": "noauth"},
                    "body": {"mode": "file", "file": {"src": "files/blob.bin"}},
                },
            },
            {
                "name": "Bad Auth",
                "request": {
                    "method": "GET",
                    "url": "{{base_url}}/bad",
                    "auth": {"type": "oauth2", "oauth2": []},
                },
            },
            {
                "name": "Bad Method",
                "request": {"method": "TRACE", "url": "{{base_url}}/trace"},
            },
        ],
    }


def postman_environment() -> dict:
    return {
        "name": "Staging",
        "_postman_variable_scope": "environment",
        "values": [
            {"key": "base_url", "value": "https://staging.example.test", "enabled": True, "type": "default"},
            {"key": "api_token", "value": "s3cr3t", "enabled": True, "type": "secret"},
            {"key": "disabled_var", "value": "x", "enabled": False, "type": "default"},
        ],
    }


def make_postman(tmp_path: Path) -> tuple[Path, Path]:
    collection = tmp_path / "collection.json"
    environment = tmp_path / "staging.postman_environment.json"
    collection.write_text(json.dumps(postman_collection()), encoding="utf-8")
    environment.write_text(json.dumps(postman_environment()), encoding="utf-8")
    return collection, environment


def test_postman_import_full(tmp_path: Path) -> None:
    collection, environment = make_postman(tmp_path)
    result = PostmanImporter().import_project(collection, environment_paths=[environment])
    out = tmp_path / "out"
    write_imported_project(out, result)
    summary = validate_project(out)
    assert summary.name == "Postman Demo"
    assert summary.requests == 10  # TRACE request skipped
    assert summary.collections == 3
    assert summary.environments == ["staging"]
    assert summary.environment == "staging"

    project = read_yaml(out / "project.yaml")
    assert project["description"] == "Postman collection description"
    assert project["variables"] == {"base_url": "http://localhost:3000", "collection_token": "tok"}
    assert "secret_var" not in project["variables"] and "off_var" not in project["variables"]
    assert project["environments"] == {"default": "staging"}
    assert [c["name"] for c in project["collections"]] == ["Users", "Admin", "Root"]

    users_collection = read_yaml(out / "collections" / "users.yaml")
    assert [r["id"] for r in users_collection["requests"]] == ["users-list-users", "users-create-user", "users-update-user", "users-upload"]

    list_users = read_yaml(out / "requests" / "users-list-users.yaml")
    spec = list_users["request"]
    assert spec["url"] == "{{base_url}}/users"
    assert spec["params"] == {"page": "1", "tag": ["a", "b"]}
    assert "off" not in spec["params"]
    assert spec["headers"] == {"Accept": "application/json"}
    assert spec["auth"] == {"type": "bearer", "token": "{{collection_token}}"}

    create = read_yaml(out / "requests" / "users-create-user.yaml")["request"]
    assert create["url"] == "{{base_url}}/users/{{user_id}}"
    assert create["body"] == {"json": {"name": "{{name}}"}}
    assert create["auth"] == {"type": "api_key", "key": "api_key", "value": "{{api_key}}", "in": "query"}

    update = read_yaml(out / "requests" / "users-update-user.yaml")["request"]
    assert update["body"] == {"form": {"role": ["user", "admin"]}}
    assert "auth" not in update

    upload = read_yaml(out / "requests" / "users-upload.yaml")["request"]
    assert upload["body"] == {
        "multipart": {
            "note": "hello",
            "file": {"file": "fixtures/sample.txt", "content_type": "text/plain"},
        }
    }

    me = read_yaml(out / "requests" / "admin-me.yaml")["request"]
    assert me["auth"] == {"type": "basic", "username": "admin", "password": "{{admin_password}}"}

    health = read_yaml(out / "requests" / "health.yaml")["request"]
    assert health["url"] == "{{base_url}}/health?x=1"
    assert health["auth"] == {"type": "bearer", "token": "{{collection_token}}"}

    graph = read_yaml(out / "requests" / "graphql.yaml")["request"]
    assert graph["body"] == {"json": {"query": "query { users { id } }", "variables": {"limit": 5}}}
    raw_text = read_yaml(out / "requests" / "rawtext.yaml")["request"]
    assert raw_text["body"] == {"raw": "<x>hi</x>", "content_type": "application/xml"}
    binary = read_yaml(out / "requests" / "binary.yaml")["request"]
    assert binary["body"] == {"file": "files/blob.bin"}

    bad_auth = read_yaml(out / "requests" / "bad-auth.yaml")["request"]
    assert "auth" not in bad_auth
    assert not (out / "requests" / "bad-method.yaml").exists()

    # Postman environment conversion never copies secret values.
    env = read_yaml(out / "environments" / "staging.yaml")
    assert env["name"] == "staging"
    assert env["variables"] == {"base_url": "https://staging.example.test"}
    assert env["secrets"] == {"api_token": {"source": "environment", "key": "api_token"}}
    assert "s3cr3t" not in (out / "environments" / "staging.yaml").read_text()
    assert "disabled_var" not in env["variables"]

    # JavaScript artifacts for collection, folder and request scopes.
    scripts = out / "migration" / "scripts"
    assert "collection.pre_request.js" in [p.name for p in scripts.iterdir()]
    assert "folder-admin.test.js" in [p.name for p in scripts.iterdir()]
    list_pre = (scripts / "users-list-users.pre_request.js").read_text()
    assert "const a = 1; // }" in list_pre
    list_test = (scripts / "users-list-users.test.js").read_text()
    assert "pm.test('ok'" in list_test
    assert not (out / "scripts").exists()

    manifest = json.loads((out / "migration" / "migration.json").read_text())
    items = manifest["items"]
    statuses = manifest["summary"]
    assert statuses["manual"] >= 5  # collection + admin folder + request events + secrets
    assert statuses["unsupported"] >= 4  # oauth2, TRACE, response examples, protocolProfileBehavior
    assert statuses["partial"] >= 4  # disabled header/query/formdata fields, disabled variable, path variable
    joined = " ".join(item["message"] for item in items)
    for expected in ("oauth2", "TRACE", "response example", "protocolProfileBehavior", "Disabled", "secret"):
        assert expected.lower() in joined.lower(), expected
    assert any(item.get("artifact") == "migration/scripts/collection.pre_request.js" and item["status"] == "manual" for item in items)
    assert (out / "migration" / "MIGRATION.md").is_file()


def test_postman_environment_only_and_errors(tmp_path: Path) -> None:
    collection, environment = make_postman(tmp_path)
    # Environment JSON passed as a collection must fail clearly.
    with pytest.raises(ImportFailedError, match="Postman Collection"):
        PostmanImporter().import_project(environment)
    with pytest.raises(ImportFailedError, match="collection file not found"):
        PostmanImporter().import_project(tmp_path / "missing.json")
    data = json.loads(collection.read_text())
    data["info"]["schema"] = "https://schema.getpostman.com/json/collection/v2.0.0/collection.json"
    old = tmp_path / "old.json"
    old.write_text(json.dumps(data))
    with pytest.raises(ImportFailedError, match=r"v2\.1"):
        PostmanImporter().import_project(old)
    bad_env = tmp_path / "bad_env.json"
    bad_env.write_text(json.dumps({"name": "x"}))
    with pytest.raises(ImportFailedError, match="Postman environment"):
        PostmanImporter().import_project(collection, environment_paths=[bad_env])
    # No environments -> no default environment in project.yaml
    result = PostmanImporter().import_project(collection, project_name="Custom Name")
    out = tmp_path / "noenv"
    write_imported_project(out, result)
    project = read_yaml(out / "project.yaml")
    assert project["name"] == "Custom Name"
    assert "environments" not in project
    assert validate_project(out).environments == []


def test_import_result_finalize_and_migration_report_api() -> None:
    from lyra.importers.base import ImportResult, MigrationReport

    report = MigrationReport("test", "source")
    report.add(MigrationStatus.CONVERTED, "x", "a", "done")
    report.add(MigrationStatus.PARTIAL, "x", "b", "almost")
    report.add(MigrationStatus.UNSUPPORTED, "x", "c", "nope")
    report.add(MigrationStatus.MANUAL, "x", "d", "rewrite")
    report.add_artifact("migration/scripts/a.js", "console.log(1);\n", source="a", category="javascript", message="manual")
    result = ImportResult("proj", {"project.yaml": "version: '1'\n"}, report)
    result.finalize()
    assert set(result.files) >= {"project.yaml", "migration/scripts/a.js", "migration/migration.json", "migration/MIGRATION.md"}
    data = json.loads(result.files["migration/migration.json"])
    assert data["summary"] == {"converted": 1, "partial": 1, "unsupported": 1, "manual": 2, "total": 5}
    assert "a.js" in result.files["migration/MIGRATION.md"]


# ---------------------------------------------------------------------------
# OpenCollection fixtures
# ---------------------------------------------------------------------------


def make_opencollection(root: Path) -> Path:
    src = root / "oc-src"
    (src / "environments").mkdir(parents=True)
    write(
        src / "opencollection.yml",
        """
opencollection: "1.0.0"
info:
  name: OC API
  description: OpenCollection project
request:
  headers:
    - name: X-Root
      value: root
    - name: X-Off
      value: nope
      disabled: true
  variables:
    - name: root_var
      value: root-value
  auth:
    type: bearer
    token: "{{token}}"
  scripts:
    - type: before-request
      code: |
        console.log("collection pre");
extensions:
  bruno:
    presets:
      defaultEnvironment: Development
""",
    )
    write(
        src / "environments" / "Development.yml",
        """
name: Development
variables:
  - name: base_url
    value: http://localhost:3000
  - name: username
    value: demo
  - name: count
    value:
      type: number
      data: "3"
  - name: flag
    value:
      type: boolean
      data: "true"
  - name: "off"
    value: x
    disabled: true
  - secret: true
    name: api_key
""",
    )
    write(
        src / "Auth" / "folder.yml",
        """
info:
  name: Auth Folder
  type: folder
  seq: 1
request:
  headers:
    - name: X-Folder
      value: folder
  auth:
    type: bearer
    token: "{{token}}"
""",
    )
    write(
        src / "Auth" / "Login.yml",
        """
info:
  name: Login
  type: http
  seq: 1
  tags: [Smoke, auth]
  description: Login description
http:
  method: POST
  url: "{{base_url}}/users/:id"
  params:
    - name: id
      value: "42"
      type: path
    - name: debug
      value: "true"
      type: query
    - name: "off"
      value: x
      type: query
      disabled: true
  headers:
    - name: Content-Type
      value: application/json
    - name: X-Disabled
      value: y
      disabled: true
  body:
    type: json
    data: |
      {"username": "{{username}}"}
  auth: inherit
runtime:
  variables:
    - name: from_runtime
      value: runtime-value
  scripts:
    - type: before-request
      code: |
        bru.setVar("x", 1);
    - type: tests
      code: |
        test("ok", () => {});
  assertions:
    - expression: res.status
      operator: eq
      value: "200"
    - expression: res.body.name
      operator: isString
    - expression: res.body.count
      operator: gt
      value: "2"
    - expression: res.body.off
      operator: eq
      value: x
      disabled: true
settings:
  encodeUrl: true
  timeout: 0
""",
    )
    write(
        src / "Health.yml",
        """
info:
  name: Health
  type: http
  seq: 2
http:
  method: GET
  url: "{{base_url}}/health"
  auth:
    type: none
""",
    )
    write(
        src / "Graph.yml",
        """
info:
  name: Graph
  type: graphql
  seq: 3
graphql:
  method: POST
  url: "{{base_url}}/graphql"
  body:
    query: "query { users { id } }"
    variables: '{"limit": 5}'
""",
    )
    write(
        src / "Digest.yml",
        """
info:
  name: Digest
  type: http
  seq: 4
http:
  method: POST
  url: "{{base_url}}/digest"
  auth:
    type: digest
""",
    )
    return src


def test_opencollection_import_full(tmp_path: Path) -> None:
    src = make_opencollection(tmp_path)
    result = BrunoImporter().import_project(src)
    out = tmp_path / "out"
    write_imported_project(out, result)
    summary = validate_project(out)
    assert summary.requests == 4
    assert summary.collections == 2
    assert summary.environments == ["development"]
    assert summary.environment == "development"

    project = read_yaml(out / "project.yaml")
    assert project["name"] == "OC API"
    assert project["description"] == "OpenCollection project"
    auth_collection = read_yaml(out / "collections" / "auth.yaml")
    assert auth_collection["name"] == "Auth Folder"
    assert [r["id"] for r in auth_collection["requests"]] == ["auth-login"]
    root_collection = read_yaml(out / "collections" / "root.yaml")
    assert [r["id"] for r in root_collection["requests"]] == ["health", "graph", "digest"]

    login = read_yaml(out / "requests" / "auth-login.yaml")
    assert login["tags"] == ["smoke", "auth"]
    assert login["description"] == "Login description"
    assert login["variables"] == {
        "root_var": "root-value",
        "from_runtime": "runtime-value",
    }
    spec = login["request"]
    assert spec["method"] == "POST"
    assert spec["url"] == "{{base_url}}/users/42"
    assert spec["params"] == {"debug": "true"}
    assert spec["headers"] == {
        "X-Root": "root",
        "X-Folder": "folder",
        "Content-Type": "application/json",
    }
    assert spec["body"] == {"json": {"username": "{{username}}"}}
    assert spec["auth"] == {"type": "bearer", "token": "{{token}}"}
    kinds = [next(iter(a)) for a in login["assertions"]]
    assert kinds == ["status", "json", "json"]
    assert login["assertions"][1] == {"json": {"path": "name", "type": "string"}}
    assert login["assertions"][2] == {"json": {"path": "count", "gt": 2}}
    assert "scripts" not in login

    health = read_yaml(out / "requests" / "health.yaml")
    assert "auth" not in health["request"]

    graph = read_yaml(out / "requests" / "graph.yaml")
    assert graph["request"]["method"] == "POST"
    assert graph["request"]["body"] == {
        "json": {"query": "query { users { id } }", "variables": {"limit": 5}}
    }
    # A request without explicit auth inherits the collection auth.
    assert graph["request"]["auth"] == {"type": "bearer", "token": "{{token}}"}

    digest = read_yaml(out / "requests" / "digest.yaml")
    assert "auth" not in digest["request"]

    env = read_yaml(out / "environments" / "development.yaml")
    assert env["variables"] == {
        "base_url": "http://localhost:3000",
        "username": "demo",
        "count": 3,
        "flag": True,
    }
    assert env["secrets"] == {"api_key": {"source": "environment", "key": "api_key"}}

    scripts_dir = out / "migration" / "scripts"
    assert "collection pre" in (scripts_dir / "collection.pre_request.js").read_text()
    assert 'bru.setVar("x", 1);' in (scripts_dir / "auth-login.pre_request.js").read_text()
    assert "expect" not in (scripts_dir / "auth-login.test.js").read_text()
    assert 'test("ok"' in (scripts_dir / "auth-login.test.js").read_text()
    assert not (out / "scripts").exists()

    manifest = json.loads((out / "migration" / "migration.json").read_text())
    assert manifest["source"] == {"format": "opencollection", "name": "OC API"}
    messages = " ".join(item["message"] for item in manifest["items"])
    assert "digest" in messages
    assert "Disabled header 'X-Off'" in messages
    assert "Disabled query parameter 'off'" in messages
    assert "Disabled assertion 4" in messages
    assert "secret" in messages.lower()


def test_opencollection_detection_and_errors(tmp_path: Path) -> None:
    src = make_opencollection(tmp_path)
    # BrunoImporter auto-detects OpenCollection collections.
    result = BrunoImporter().import_project(src, project_name="Override")
    assert result.project_name == "Override"
    out = tmp_path / "override-out"
    write_imported_project(out, result)
    assert validate_project(out).name == "Override"

    # OpenCollectionImporter rejects a directory with the wrong format.
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(ImportFailedError, match="Not an OpenCollection"):
        from lyra.importers.opencollection import OpenCollectionImporter

        OpenCollectionImporter().import_project(plain)

    # A classic Bruno collection still goes through the .bru importer.
    bru = make_bruno(tmp_path)
    bru_result = BrunoImporter().import_project(bru)
    assert bru_result.migration.source_format == "bruno"


def test_importers_warn_on_plaintext_credential_like_environment_variables(tmp_path: Path) -> None:
    bruno_src = make_bruno(tmp_path)
    write(
        bruno_src / "environments" / "Dev.bru",
        """
vars {
  base_url: http://localhost:3000
  api_key: plaintext-bruno-value
}
""",
    )
    bruno_result = BrunoImporter().import_project(bruno_src)
    bruno_messages = [
        item.message for item in bruno_result.migration.items if item.category == "secret"
    ]
    assert any("api_key" in message and "plaintext" in message for message in bruno_messages)
    assert "plaintext-bruno-value" in bruno_result.files["environments/dev.yaml"]

    oc_src = make_opencollection(tmp_path)
    write(
        oc_src / "environments" / "Development.yml",
        """
name: Development
variables:
  - name: base_url
    value: http://localhost:3000
  - name: api_token
    value: plaintext-oc-value
""",
    )
    from lyra.importers.opencollection import OpenCollectionImporter

    oc_result = OpenCollectionImporter().import_project(oc_src)
    oc_messages = [
        item.message for item in oc_result.migration.items if item.category == "secret"
    ]
    assert any("api_token" in message and "plaintext" in message for message in oc_messages)
    assert "plaintext-oc-value" in oc_result.files["environments/development.yaml"]


def test_importers_do_not_follow_symlinked_entries(tmp_path: Path) -> None:
    bruno_src = make_bruno(tmp_path)
    try:
        (bruno_src / "loop").symlink_to(bruno_src, target_is_directory=True)
        (bruno_src / "outside.bru").symlink_to(tmp_path / "missing.bru")
    except (OSError, NotImplementedError):
        pytest.skip("symbolic links are not supported")
    bruno_result = BrunoImporter().import_project(bruno_src)
    bruno_messages = [item.message for item in bruno_result.migration.items]
    assert sum("Symbolic link was not followed" in message for message in bruno_messages) >= 2

    oc_src = make_opencollection(tmp_path)
    (oc_src / "loop").symlink_to(oc_src, target_is_directory=True)
    from lyra.importers.opencollection import OpenCollectionImporter

    oc_result = OpenCollectionImporter().import_project(oc_src)
    oc_messages = [item.message for item in oc_result.migration.items]
    assert any("Symbolic link was not followed" in message for message in oc_messages)
