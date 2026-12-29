from pathlib import Path

from scanner.code import extract
from scanner.model_bindings import resolve_accesses


def resolve(*sources):
    rows = [
        row
        for i, text in enumerate(sources)
        for row in extract(Path(f"Part{i}.java"), text)
    ]
    return [
        row
        for row in resolve_accesses(rows)
        if row["kind"] in {"access", "model_access"}
    ]


def test_generic_parameter_order_imports_and_aliases():
    rows = resolve(
        'package inventory; @Entity @Table(name="stock") class Item {}',
        'package warehouse; @Entity @Table(name="other") class Item {}',
        "package shared; interface Store<K, V> extends CrudRepository<V, K> {}",
        "package api; import shared.Store; import inventory.Item; interface Catalog extends Store<Long, Item> {}",
        "import api.Catalog; class Service { Catalog items; void run(){ items.findAll(); items.save(entry); } }",
    )
    assert [(r["name"], r["op"]) for r in rows] == [
        ("stock", "read"),
        ("stock", "write"),
    ]


def test_explicit_query_and_association_override_name():
    rows = resolve(
        '@Entity(name="Document") @Table(name="docs") class Report { @ManyToOne Owner owner; }',
        '@Entity @Table(name="people") class Owner {}',
        """interface AuditRepository extends JpaRepository<Owner, Long> {
           @Query("select d from Document d join fetch d.owner") List<Report> recent();
           @Query(value = "delete from queue where id in " +
              "(select id from expired)", nativeQuery = true) int purge();
        }""",
        """class Jobs { AuditRepository store;
          void run(){ store.recent();
            store.purge(); }
        }""",
    )
    assert {(r["source"], r["name"], r["op"]) for r in rows} == {
        ("Part3.java:2", "docs", "read"),
        ("Part3.java:2", "people", "read"),
        ("Part3.java:3", "queue", "write"),
        ("Part3.java:3", "expired", "read"),
    }


def test_ambiguous_types_cycles_and_unrelated_calls():
    rows = resolve(
        '@Entity @Table(name="guessed") class Example {}',
        "interface ExampleRepository extends A {} interface A extends ExampleRepository {}",
        "interface OtherRepository extends JpaRepository<Example, Long>, CrudRepository<Another, Long> {}",
        """class Demo { ExampleRepository first; OtherRepository second; String label;
            void run(){ first.findAll(); second.save(item); label.getBytes(); }
        }""",
    )
    assert [r["kind"] for r in rows] == ["model_access", "model_access"]


def test_binding_contract_without_language_adapter():
    result = resolve_accesses(
        [
            {
                "kind": "type_binding",
                "name": "Gateway",
                "qualified": "Gateway",
                "parameters": [],
                "parents": [
                    {"name": "Backend", "model_slot": 1, "arguments": ["Key", "Note"]}
                ],
            },
            {"kind": "orm", "model": "Note", "name": "notes"},
            {
                "kind": "typed_call",
                "name": "client",
                "receiver": "Gateway",
                "method": "store",
                "op": "write",
            },
        ]
    )
    assert result[-1]["kind"] == "access"
    assert result[-1]["name"] == "notes"


def test_rebinding_after_cached_scan(tmp_path, monkeypatch):
    import json

    from scanner.__main__ import run

    monkeypatch.setenv("DOCVIEWER_HOME", str(tmp_path / "cache"))
    root = tmp_path / "workspace"
    root.mkdir()
    (root / "Worker.java").write_text(
        "class Worker { LedgerRepository entries; void persist(){ entries.save(item); } }"
    )
    (root / "Models.java").write_text(
        '@Entity @Table(schema="sales", name="first") class A {}\n'
        '@Entity @Table(schema="sales", name="second") class B {}'
    )
    out = tmp_path / "result"
    for entity, table in [("A", "first"), ("B", "second")]:
        (root / "LedgerRepository.java").write_text(
            f"interface LedgerRepository extends JpaRepository<{entity}, Long> {{}}"
        )
        model = run([str(root), "--output", str(out), "--no-ai", "--non-interactive"])
        assert not any("таблица ORM" in warning for warning in model["warnings"])
        evidence = json.loads((out / "evidence.json").read_text())["evidence"]
        assert [event["value"] for event in evidence if event["kind"] == "access"] == [
            f"sales.{table} write"
        ]
        service = next(n for n in model["nodes"] if n["kind"] == "service")
        assert [
            o["table"]
            for o in service["internals"]["outputs"]
            if o["kind"] == "database"
        ] == [table]


def test_crud_contract_ignores_object_methods_and_implemented_overrides():
    rows = resolve(
        '@Entity @Table(name="items") class Item {}',
        """interface ItemRepository extends JpaRepository<Item, Long> {
            default void saveElsewhere(Item x) { remote.send(x); }
            default Item findByCode(String code) { return external.get(code); }
            default Item save(Item x) { return remote.send(x); }
        }""",
        """class Service { ItemRepository repo;
            void run(){
              repo.getClass();
              repo.saveElsewhere(x);
              repo.findByCode(code);
              repo.save(x);
              repo.findById(1L);
              repo.deleteByStatus(status);
            }
        }""",
    )
    assert [(r["method"], r["op"]) for r in rows] == [
        ("findById", "read"),
        ("deleteByStatus", "write"),
    ]


def test_unresolved_query_blocks_entity_fallback():
    rows = resolve(
        '@Entity @Table(name="items") class Item {}',
        """interface ItemRepository extends JpaRepository<Item, Long> {
            String SQL = "select * from archive";
            @Query(value = SQL, nativeQuery = true) Object findArchived();
            @Query(value = "invalid", nativeQuery = true) Object custom();
        }""",
        """class Service { ItemRepository repo; void run(){
            repo.findArchived();
            repo.custom();
        } }""",
    )
    assert [
        (r["kind"], r["source"]) for r in rows if r["source"].startswith("Part2")
    ] == [("model_access", "Part2.java:2"), ("model_access", "Part2.java:3")]
    assert not any(r["name"] == "items" and r["kind"] == "access" for r in rows)


def test_native_query_escaped_qualified_table_without_sqlglot(monkeypatch):
    from scanner import code

    monkeypatch.setattr(code, "sqlglot", None)
    rows = resolve(
        r"""interface Items extends JpaRepository<Item, Long> {
            @Query(value = "select * from \"sales\"." + "\"invoices\"", nativeQuery = true)
            Object custom();
        }""",
        "class Worker { Items repo; void run(){ repo.custom(); } }",
    )
    assert [(r["kind"], r["name"], r["op"]) for r in rows] == [
        ("access", "sales.invoices", "read")
    ]


def test_kotlin_bodyless_interface_does_not_consume_next_declaration():
    rows = extract(
        Path("Types.kt"),
        """
        @Entity @Table(name="catalog_items") class ItemEntity {}
        interface Catalog : JpaRepository<ItemEntity, Long>
        class Caller(val store: Catalog) {
            fun work() { store.findAll() }
        }
    """,
    )
    assert [
        (r["name"], r["op"]) for r in resolve_accesses(rows) if r["kind"] == "access"
    ] == [("catalog_items", "read")]


def test_local_namespace_for_receiver_parent_and_model():
    rows = resolve(
        'package a; @Entity @Table(name="a_items") class Item {}',
        'package b; @Entity @Table(name="b_items") class Item {}',
        "package a; interface Base<T> extends CrudRepository<T, Long> {}",
        "package b; interface Base<T> extends CrudRepository<T, Long> {}",
        "package a; interface Store extends Base<Item> {}",
        "package b; interface Store extends Base<Item> {}",
        "package a; class Service { Store store; void run(){ store.findAll(); } }",
        "package b; import a.Store; class Job { Store store; void run(){ store.findAll(); } }",
    )
    assert [r["name"] for r in rows] == ["a_items", "a_items"]


def test_multiline_query_overrides_default_model():
    rows = resolve(
        '@Entity @Table(name="archives") class Archive {}',
        '''interface Catalog extends JpaRepository<Current, Long> {
            @Query("""
                select a
                from Archive a
                where a.enabled = true
                """)
            List<Archive> findEnabled();
        }''',
        "class Worker { Catalog repo; void run(){ repo.findEnabled(); } }",
    )
    assert [(r["kind"], r["name"], r["op"]) for r in rows] == [
        ("access", "archives", "read")
    ]
