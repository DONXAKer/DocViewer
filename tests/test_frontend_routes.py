import json
from pathlib import Path

import yaml

from scanner.__main__ import run
from scanner.code import extract
from scanner.proxy import proxy_routes, proxy_target


def test_rtk_proxied_to_compose_service(tmp_path, monkeypatch):
    root = tmp_path / "workspace"
    monkeypatch.setenv("DOCVIEWER_HOME", str(tmp_path / "state"))
    site = root / "site"
    backend = root / "orders_backend"
    site.mkdir(parents=True)
    backend.mkdir()
    (site / "package.json").write_text('{"name":"shop","scripts":{"dev":"vite"}}')
    (site / "Dockerfile").write_text("COPY nginx.orders.conf /etc/nginx/orders.conf")
    (site / "Config.ts").write_text(
        "export const apiUrl: string = env.VITE_API_URL || '/api';"
    )
    (site / "orders.ts").write_text("""
import { FetchArgs, fetchBaseQuery, createApi } from '@reduxjs/toolkit/query/react';
const PATHS = {cart:'/cart', pay:'/pay', unused:'/unused'} as const;
const request = (url: string): FetchArgs => ({url, method: 'POST'});
const orders = createApi({
  baseQuery: fetchBaseQuery({baseUrl: apiUrl}),
  endpoints: (builder) => {
    const send = (url: string) => builder.mutation({query: request(url)});
    return {
      checkout: send<Order>(PATHS.cart),
      confirm: send<Payment>(PATHS.pay)
    };
  }
});
""")
    (site / "nginx.conf").write_text("""
location = /api/cart { include /etc/nginx/orders.conf; }
location ~ ^/api/(pay|unused)$ { include /etc/nginx/orders.conf; }
location /api/ { return 404; }
""")
    (site / "nginx.orders.conf").write_text(
        "set $backend orders:8080; proxy_pass http://$backend;"
    )
    (backend / "Dockerfile").touch()
    (backend / "Orders.java").write_text("""
protected void doPost(Request req, Response resp) {}
var route = new ServletRegistrationBean<>(servlet, "/api/*");
""")
    (backend / "compose.yaml").write_text("""
services:
  orders:
    image: store/backend
    container_name: orders_backend
""")
    args = [str(root), "--no-ai", "--incremental", "--non-interactive"]
    model = run(args)
    assert run(args) == model
    calls = [e for e in model["edges"] if e["kind"] == "call"]
    assert {e["endpoint"] for e in calls} == {"POST /api/cart", "POST /api/pay"}
    assert all(
        e["source"] == "service:shop" and e["target"] == "service:orders_backend"
        for e in calls
    )
    assert all("orders:8080" in e["description"] for e in calls)
    out = root / "docviewer-output"
    evidence = json.loads((out / "evidence.json").read_text(encoding="utf-8"))[
        "evidence"
    ]
    assert any(
        e["kind"] == "endpoint" and e["value"] == "POST /api/*" for e in evidence
    )
    assert any(
        e["kind"] == "proxy"
        and any(p.endswith("nginx.orders.conf") for p in e["value"]["configs"])
        for e in evidence
    )
    # A second deployment claims the same host. Leave it for review.
    other = root / "other"
    other.mkdir()
    (other / "Dockerfile").touch()
    (other / "compose.yaml").write_text(
        "services:\n  orders:\n    image: another\n    container_name: other"
    )
    assert not any(e["kind"] == "call" for e in run(args)["edges"])
    pending = yaml.safe_load((out / "unresolved.yaml").read_text(encoding="utf-8"))[
        "unresolved"
    ]
    assert any(q["reference"] == "orders:8080" for q in pending)


def test_fetch_identifiers_and_direct_rtk():
    assert not extract(
        Path("types.ts"),
        "import { FetchArgs, FetchBaseQueryError } from 'lib'; const err = FETCH_ERROR;",
    )
    rows = extract(
        Path("api.ts"),
        """
    const base = fetchBaseQuery({baseUrl: '/v1'});
    const api = {
      list: {query: () => '/items'},
      add: {query: (item) => ({url: '/item', method: 'POST', body: item})}
    };
    """,
    )
    assert [(r["method"], r["endpoint"]) for r in rows] == [
        ("GET", "/items"),
        ("POST", "/item"),
    ]


def test_nginx_specific_non_proxy_and_ambiguous_routes():
    routes = proxy_routes(
        {
            Path("nginx.conf"): """
    location / { proxy_pass http://main; }
    location /api/ { proxy_pass http://api:9000; }
    location = /api/file { return 404; }
    location = /api/details { proxy_pass http://one; }
    location = /api/details { proxy_pass http://two; }
    location = /api/secret { proxy_pass http://$dynamic; }
    """
        }
    )
    assert proxy_target(routes, "/api/items")[0] == "api:9000"
    assert proxy_target(routes, "/api/file") is None
    assert proxy_target(routes, "/api/details") is None
    assert proxy_target(routes, "/api/secret") is None


def test_local_ports_java_and_rtk(tmp_path, monkeypatch):
    root = tmp_path / "workspace"
    monkeypatch.setenv("DOCVIEWER_HOME", str(tmp_path / "state"))

    def put(name, text):
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    put("web/package.json", '{"name":"web","scripts":{"dev":"vite"}}')
    put(
        "web/Config.ts",
        "const baseUrl = (import.meta as ImportMeta & { env: Record<string, string> }).env.VITE_API || 'http://localhost:9000';",
    )
    put(
        "web/api.ts",
        """const raw = fetchBaseQuery({baseUrl});
    const endpoints = {
      byId: {query: (id) => `/items/${encodeURIComponent(id)}`},
      add: {query: () => {return {url: '/items',method:'post',body: {}};}}
    };""",
    )
    put("api/Dockerfile", "")
    put("api/application.properties", "server.port=9000")
    put("worker/Dockerfile", "")
    put(
        "worker/application.properties",
        "backend.url=http://127.0.0.1:9000\napplication.rest-path.url=http://localhost:9000\napplication.rest-path.action=/store",
    )
    put(
        "worker/Sender.java",
        """@Value("${backend.url}") private String server;
    String url = server + "/send/" + user.trim();
    restTemplate.getForEntity(url,String.class);
    restTemplate.postForEntity(new URI(restPath.getUrl() + restPath.getAction()), body, String.class);""",
    )
    put(
        "init/compose.yaml",
        "services:\n  init:\n    build: .\n    environment: {PG_HOST: db, PG_PORT: 5432, POSTGRES_DB: data}",
    )
    args = [str(root), "--non-interactive", "--no-ai", "--incremental"]
    model = run(args)
    assert model == run(args)
    assert {e["endpoint"] for e in model["edges"] if e["target"] == "service:api"} == {
        "GET /items/{id}",
        "POST /items",
        "GET /send/{user}",
        "POST /store",
    }
    assert any(e["target"] == "db:db-5432-data" for e in model["edges"])
    put("copy/Dockerfile", "")
    put("copy/application.properties", "server.port=9000")
    assert not any(e["kind"] == "call" for e in run(args)["edges"])
    put("web/entrypoint.sh", 'export UPSTREAM="${UPSTREAM:-http://api:9000}"')
    put(
        "web/nginx.conf",
        """location ^~ /api/items {
      set $service ${UPSTREAM};
      rewrite ^/api/(.*) /$1 break;
      proxy_pass $service;
    }""",
    )
    calls = [e for e in run(args)["edges"] if e["kind"] == "call"]
    assert len(calls) == 2 and all(
        e["source"] == "service:web" and e["target"] == "service:api" for e in calls
    )


def test_docker_spring_config_and_contract(tmp_path, monkeypatch):
    root = tmp_path / "workspace"
    monkeypatch.setenv("DOCVIEWER_HOME", str(tmp_path / "state"))
    sender = root / "sender"
    receiver = root / "sales" / "receiver"
    sender.mkdir(parents=True)
    receiver.mkdir(parents=True)
    (sender / "Dockerfile").write_text('ENV SALES_HOST="https://sales.example.com/v1"')
    (sender / "application.yaml").write_text("sales:\n  url: ${SALES_HOST}")
    (sender / "Config.java").write_text(
        '@ConfigurationProperties(prefix = "sales") public class SalesClientConfig {}'
    )
    (sender / "Client.java").write_text(
        'restTemplate.postForEntity(new URI(salesClientConfig.getUrl() + "/" + type + "/order"), body, String.class);'
    )
    (receiver / "Dockerfile").touch()
    (receiver / "Handler.java").write_text(
        '@RequestMapping("/v1/{type:" + Types.REGEX + "}/order") class Controller { @PostMapping() void save() {} }'
    )
    args = [str(root), "--non-interactive", "--no-ai"]
    calls = [e for e in run(args)["edges"] if e["kind"] == "call"]
    assert len(calls) == 1 and calls[0]["target"] == "service:receiver"
    assert calls[0]["endpoint"] == "POST /v1/{type}/order"
    (sender / "Dockerfile").write_text(
        'ENV SALES_HOST="https://unrelated.example.com/v1"'
    )
    assert all(
        e["target"].startswith("external:")
        for e in run(args)["edges"]
        if e["kind"] == "call"
    )


def test_nginx_selects_longest_prefix_before_evaluating_regex():
    routes = proxy_routes(
        {
            Path("nginx.conf"): """
        location ^~ /api/ { proxy_pass http://general; }
        location /api/admin/ { proxy_pass http://admin; }
        location ~ ^/api/(admin|public)/list$ { proxy_pass http://special; }
        location = /api/admin/exact { proxy_pass http://exact; }
    """
        }
    )
    assert proxy_target(routes, "/api/admin/orders")[0] == "admin"
    assert proxy_target(routes, "/api/admin/list")[0] == "special"
    assert proxy_target(routes, "/api/public/list")[0] == "general"
    assert proxy_target(routes, "/api/admin/exact")[0] == "exact"


def test_flask_route_methods_and_same_origin_call(tmp_path, monkeypatch):
    monkeypatch.setenv("DOCVIEWER_HOME", str(tmp_path / "state"))
    root = tmp_path / "workspace"
    front, backend = root / "front", root / "backend"
    front.mkdir(parents=True)
    backend.mkdir()
    (front / "package.json").write_text('{"name":"front","scripts":{"dev":"vite"}}')
    (front / "main.js").write_text("fetch('/customers')")
    (backend / "requirements.txt").write_text("flask")
    (backend / "app.py").write_text("""
app = Flask("demo")
@app.route("/customers")
def customers(): pass

@app.route(rule="/submit", methods=["post", "PUT"])
def submit(): pass

@app.route("/dynamic", methods=custom_methods)
def dynamic(): pass
""")
    model = run([str(root), "--no-ai", "--non-interactive"])
    api = next(n for n in model["nodes"] if n["id"] == "service:backend")
    assert set(api["endpoints"]) == {"GET /customers", "POST /submit", "PUT /submit"}
    assert any(
        e["source"] == "service:front"
        and e["target"] == api["id"]
        and e["kind"] == "call"
        for e in model["edges"]
    )
