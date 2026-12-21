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
