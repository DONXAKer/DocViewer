from pathlib import Path

import yaml

from scanner import code
from scanner.__main__ import run
from scanner.common import address
from scanner.discovery import identity


def put(root, path, text):
    file = root / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text, encoding="utf-8")


def scan(root, monkeypatch, sid):
    monkeypatch.setenv("DOCVIEWER_HOME", str(root.parent / "state"))
    args = [
        str(root),
        "--non-interactive",
        "--incremental",
        "--no-ai",
        "--profile",
        "local",
    ]
    model = run(args)
    assert run(args) == model
    folder = root / "docviewer-output" / "services" / sid
    assert list(folder.parent.iterdir()) == [folder]
    return yaml.safe_load((folder / "service.yaml").read_text()), (
        folder / "README.md"
    ).read_text()


def test_monolith(tmp_path, monkeypatch):
    root = tmp_path / "copy"
    put(
        root,
        "pom.xml",
        """<project xmlns="urn:maven">
        <parent><artifactId>base</artifactId></parent><artifactId>mcdb-monolith</artifactId>
        <dependencies><dependency><artifactId>mcdb-listing-express</artifactId></dependency></dependencies>
        </project>""",
    )
    put(root, "bootstrap.yml", "spring.application.name: '@project.artifactId@'")
    put(
        root,
        "application-local.properties",
        "spring.datasource.url=jdbc:oracle:thin:@server:1521/sales",
    )
    put(root, "src/main/docker/Dockerfile", "FROM base")
    put(root, "src/main/docker/assembly.xml", "<assembly/>")
    put(root, "src/main/docker/config/app.properties", "key=value")
    put(
        root,
        "src/main/java/ru/micex/api/Users.java",
        """
        @RequestMapping("/users") class Users {
            @Deprecated @GetMapping public void list() {}
            @PostMapping() public void save() {}
            @GetMapping ("/{id}") @Deprecated public void get() {}
            void log() {
                log.info("Update user in SAS. Getting user from SAS. ...");
                query("select * from clients");
            }
        }""",
    )
    service, doc = scan(root, monkeypatch, "mcdb-monolith")
    assert "Express" not in str(service["technology"])
    assert service["endpoints"] == [
        "GET /users (deprecated)",
        "GET /users/{id} (deprecated)",
        "POST /users",
    ]
    assert "ru.micex.api — эндпоинтов 3 · устаревших 2" in doc
    (db,) = service["databases"]
    assert db["engine"] == "Oracle" and db["id"] == "server-1521-sales"
    assert db["tables"] == [{"name": "clients", "access": ["read"]}]


def test_fallback(monkeypatch):
    monkeypatch.setattr(code, "sqlglot", None)
    assert code.sql_access("select * from SAS.", "A") == []
    assert code.sql_access("select * from SAS.users", "A")[0]["name"] == "SAS.users"
    assert address("jdbc:oracle:thin:alice/pass@//host:1521/svc") == (
        "oracle",
        "host:1521",
        "/svc",
    )
    assert address("jdbc:sqlserver://host:1433;databaseName=test;password=x") == (
        "sqlserver",
        "host:1433",
        "/test",
    )
    assert (
        "Express"
        in identity(
            Path("."),
            {Path("server.ts"): "import express from 'express'"},
            {},
            "",
            Path("app"),
        )[2]["framework"]
    )


def test_faces_and_enterprise(tmp_path, monkeypatch):
    root = tmp_path / "web"
    put(
        root,
        "pom.xml",
        "<project><artifactId>orders</artifactId><packaging>war</packaging></project>",
    )
    put(
        root,
        "src/main/webapp/index.xhtml",
        """<html xmlns:p="http://primefaces.org/ui">
        <!-- <p:button action="#{hidden.run}"/> -->
        <p:commandButton action="#{orders.save(user)}"/></html>""",
    )
    put(
        root,
        "src/main/webapp/WEB-INF/web.xml",
        """<web-app xmlns="urn:web">
      <servlet-mapping><servlet-name>Faces Servlet</servlet-name><url-pattern>*.jsf</url-pattern></servlet-mapping>
    </web-app>""",
    )
    put(
        root,
        "src/main/webapp/WEB-INF/faces-config.xml",
        """<faces-config><managed-bean>
      <managed-bean-name>legacy</managed-bean-name><managed-bean-class>shop.Legacy</managed-bean-class>
    </managed-bean></faces-config>""",
    )
    put(
        root,
        "src/main/resources/META-INF/persistence.xml",
        """<persistence xmlns="urn:jpa"><persistence-unit name="shop">
      <jta-data-source>java:/jdbc/shop</jta-data-source><properties>
      <property name="jakarta.persistence.jdbc.url" value="jdbc:oracle:thin:@db:1521/shop"/>
      </properties></persistence-unit></persistence>""",
    )
    put(
        root,
        "App.java",
        'import jakarta.ws.rs.ApplicationPath; @ApplicationPath("/api") class App {}',
    )
    put(
        root,
        "Orders.java",
        """import jakarta.ws.rs.*;
        @Path("/orders") class Orders {
          @GET public void list() {}
          @Path("/{id}") @DELETE public void delete() {}
        }""",
    )
    put(
        root,
        "Bean.java",
        'import javax.faces.bean.ManagedBean; @ManagedBean(name="orders") class Bean {}',
    )
    put(root, "Store.java", "import jakarta.ejb.Stateless; @Stateless class Store {}")
    put(
        root,
        "Report.java",
        '@WebServlet(urlPatterns={"/report"}) class Report { void doGet() {} }',
    )
    service, doc = scan(root, monkeypatch, "orders")
    assert service["endpoints"] == [
        "DELETE /api/orders/{id}",
        "GET /api/orders",
        "GET /report",
    ]
    for part in ("Java EE", "Jakarta EE", "JSF", "PrimeFaces", "JAX-RS", "EJB", "JPA"):
        assert part in service["technology"]["framework"]
    for part in (
        "index.xhtml → orders.save",
        "orders → Bean",
        "Stateless Store",
        "Faces Servlet → *.jsf",
        "legacy → shop.Legacy",
        "shop → java:/jdbc/shop",
    ):
        assert part in doc
    assert "hidden" not in doc
    assert service["databases"][0]["id"] == "db-1521-shop"


def test_web_profile_and_invalid_cached_access(tmp_path, monkeypatch):
    from app import projects
    from scanner import pipeline

    root = tmp_path / "store"
    put(root, "Main.java", "class Main {}")
    put(
        root,
        "application.properties",
        "spring.datasource.url=jdbc:postgresql://db/default",
    )
    put(
        root,
        "application-local.properties",
        "spring.datasource.url=jdbc:oracle:thin:@db:1521/local",
    )
    monkeypatch.setenv("DOCVIEWER_PROJECTS", str(root))
    monkeypatch.setenv("DOCVIEWER_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("DOCVIEWER_PROFILE", "local")
    monkeypatch.setattr(projects, "store_project", lambda *args: None)
    monkeypatch.setattr(
        pipeline,
        "extract",
        lambda *_: [
            {"kind": "access", "name": "SAS.", "op": "read", "source": "Main.java:1"}
        ],
    )
    project = projects.Project(name="store", folder=str(root))
    result = projects.scan(project, "store", 0)
    assert any("динамическое имя таблицы" in warning for warning in result["warnings"])
    service = root / "docviewer-output/services/store/service.yaml"
    (db,) = yaml.safe_load(service.read_text())["databases"]
    assert db["engine"] == "Oracle" and not db["tables"]
    monkeypatch.delenv("DOCVIEWER_PROFILE")
    projects.scan(project, "store", 1)
    (db,) = yaml.safe_load(service.read_text())["databases"]
    assert db["engine"] == "PostgreSQL" and not db["tables"]


def test_class_deprecation_and_feign():
    source = """@Deprecated @RequestMapping("/legacy") class Reports {
        @GetMapping void all() {}
        @PostMapping("/new") void create() {}
    }"""
    assert {f["value"] for f in code.extract(Path("Reports.java"), source)} == {
        "GET /legacy (deprecated)",
        "POST /legacy/new (deprecated)",
    }
    client = '@FeignClient("reports") ' + source
    assert not any(
        f["kind"] == "endpoint" for f in code.extract(Path("Client.java"), client)
    )


def test_sqlserver_braced_password_never_published(tmp_path, monkeypatch):
    from zipfile import ZipFile

    root = tmp_path / "store"
    url = "jdbc:sqlserver://db:1433;user=alice;password={prefix;databaseName=confidentialpart;tail};databaseName=orders"
    put(root, "Main.java", "class Main {}")
    put(root, "application.properties", "spring.datasource.url=" + url)
    service, _ = scan(root, monkeypatch, "store")
    assert [db["id"] for db in service["databases"]] == ["db-1433-orders"]
    for file in (root / "docviewer-output").rglob("*"):
        if file.is_file():
            assert b"confidentialpart" not in file.read_bytes()
            if file.suffix == ".zip":
                with ZipFile(file) as archive:
                    for name in archive.namelist():
                        assert b"confidentialpart" not in archive.read(name)
    assert address(url.replace("prefix", "prefix}}"))[2] == "/orders"
    assert address(url.replace("tail}", "tail")) == ("", "", "")
    assert address(url.replace("=orders", "={orders}"))[2] == "/orders"


def test_reparse_v17_java_cache(tmp_path, monkeypatch):
    import json

    from scanner.common import digest

    root = tmp_path / "orders"
    text = '@Path("/orders") class Orders { @GET void list() {} }'
    put(root, "Orders.java", text)
    scan(root, monkeypatch, "orders")
    (state,) = (tmp_path / "state").rglob("scan-state.json")
    old_hash = digest(["v17", text, bool(code.parser(".java")), bool(code.sqlglot)])
    state.write_text(json.dumps({"Orders.java": {"hash": old_hash, "facts": []}}))
    service, _ = scan(root, monkeypatch, "orders")
    assert service["endpoints"] == ["GET /orders"]
    assert json.loads(state.read_text())["Orders.java"]["hash"] != old_hash


def test_separate_java_classes_and_annotation_arrays():
    rows = code.extract(
        Path("Orders.java"),
        """
        @Deprecated class Helper {}
        @Path("/orders") public class Orders {
            @Path("/{id}") @Produces({"application/json", "text/plain"})
            @GET public String get() { return ""; }
        }
        @RequestMapping("/new") class Current {
            @Deprecated @SuppressWarnings({"unchecked"}) @GetMapping("/{id}") void get() {}
            @PostMapping void save() {}
            @RequestMapping("/nested") class Nested {
                @GetMapping void list() {}
            }
        }
        @Deprecated @RequestMapping("/old") class Old {
            @GetMapping void list() {}
        }""",
    )
    assert sorted(f["value"] for f in rows if f["kind"] == "endpoint") == [
        "GET /nested",
        "GET /new/{id} (deprecated)",
        "GET /old (deprecated)",
        "GET /orders/{id}",
        "POST /new",
    ]
    assert (
        next(f["source"] for f in rows if f["value"] == "GET /orders/{id}")
        == "Orders.java:5"
    )


def test_servlet_mapping_precedence_and_bean_name(tmp_path, monkeypatch):
    root = tmp_path / "shop"
    put(root, "pom.xml", "<project><artifactId>shop</artifactId></project>")
    put(
        root,
        "Handlers.java",
        """
        @ManagedBean(eager=true, name="orders") class Bean {}
        @WebServlet(initParams={@WebInitParam(name="target", value="/internal")},
                    name="Greet", urlPatterns={"/greet", "/hello"})
        class Handler { void doGet() {} void doPost() {} }
        @WebServlet("/other") class Other { void doGet() {} }
    """,
    )
    service, doc = scan(root, monkeypatch, "shop")
    assert service["endpoints"] == [
        "GET /greet",
        "GET /hello",
        "GET /other",
        "POST /greet",
        "POST /hello",
    ]
    assert "orders → Bean" in doc and "/internal" not in doc
    put(
        root,
        "src/main/webapp/WEB-INF/web.xml",
        """<web-app xmlns="urn:web">
      <servlet-mapping><servlet-name>Greet</servlet-name>
      <url-pattern>/real</url-pattern></servlet-mapping></web-app>""",
    )
    service, doc = scan(root, monkeypatch, "shop")
    assert service["endpoints"] == ["GET /other", "GET /real", "POST /real"]
    assert "Greet → /real" in doc
    assert all(path not in doc for path in ("/greet", "/hello", "/internal"))


def test_persistence_urls_are_scoped_by_file_and_unit(tmp_path, monkeypatch):
    root = tmp_path / "store"
    put(root, "Main.java", "class Main {}")
    for module in ("one", "two"):
        put(
            root,
            module + "/META-INF/persistence.xml",
            f"""<persistence xmlns="urn:jpa">
            <persistence-unit name="main"><properties>
              <property name="javax.persistence.jdbc.url" value="jdbc:postgresql://db/{module}"/>
            </properties></persistence-unit>
            <persistence-unit name="archive"><properties>
              <property name="jakarta.persistence.jdbc.url" value="jdbc:postgresql://db/{module}_archive"/>
            </properties></persistence-unit></persistence>""",
        )
    service, _ = scan(root, monkeypatch, "store")
    assert {db["id"] for db in service["databases"]} == {
        "db-one",
        "db-two",
        "db-one_archive",
        "db-two_archive",
    }


def test_scopes_preserve_package_and_ejb_import():
    rows = code.extract(
        Path("Services.java"),
        """
        package demo;
        import jakarta.ejb.Singleton;
        @Singleton class Cache { char brace = '}'; }
        @WebServlet("/status") class Status { void doGet() {} }
    """,
    )
    assert {row["value"] for row in rows if row["kind"] in {"ejb", "servlet"}} == {
        "Singleton Cache",
        "demo.Status → /status",
    }
