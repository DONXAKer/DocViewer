import { useState, useEffect, useCallback } from "react";
import type { Item, Column } from "./model";

const origin = { migration: "Миграция", orm: "ORM", diagram: "PlantUML" };

type Diff = NonNullable<Item["differences"]>[number];
type Editor = {
  busy: boolean;
  onStatus: (s: { waiting: boolean; failure: string; dirty?: boolean }) => void;
  request: (
    field: string,
    changes?: object,
  ) => Promise<{ choice: number; reason: string }>;
};
type Value = Omit<Column, "name">;
function properties({ type, mandatory, keys }: Value) {
  return { type, mandatory, keys };
}
function Decision({
  diff,
  sources,
  editor,
  action,
  pending,
  mark,
}: {
  mark: (name: string, dirty: boolean) => void;
  diff: Diff;
  sources: NonNullable<Item["definitions"]>;
  editor?: Editor;
  action: (field: string, fn: () => Promise<void>) => void;
  pending: string;
}) {
  const saved = diff.decision;
  const [column, setColumn] = useState<Value | null>(
    diff.stale ? null : saved?.column || null,
  );
  const [note, setNote] = useState(saved?.note || "");
  const [ai, suggest] = useState<{ choice: number; reason: string }>();
  const [mode, select] = useState(column ? "custom" : "");
  const original = diff.stale ? null : saved?.column || null;
  const dirty =
    note !== (saved?.note || "") ||
    JSON.stringify(column && properties(column)) !==
      JSON.stringify(original && properties(original));
  useEffect(() => {
    if (!dirty) return;
    mark(diff.name, true);
    return () => mark(diff.name, false);
  }, [mark, diff.name, dirty]);
  const value = column || properties(diff.values[0]);
  const busy = !!pending || editor?.busy;
  const choose = (id: string) => {
    select(id);
    const variant = diff.values.find((v) => v.definition + 1 === Number(id));
    setColumn(!id ? null : variant ? properties(variant) : value);
  };
  return (
    <div className="schema-resolution">
      {diff.stale && (
        <p className="error">
          Источники изменились. Проверьте прежнее решение
          {saved?.column &&
            " · " +
              [
                saved.column.type,
                ...saved.column.keys,
                saved.column.mandatory
                  ? "обязательное"
                  : "без отметки обязательности",
              ].join(" ")}
          . Оно не применяется.
        </p>
      )}
      {!editor ? (
        saved && <p>{saved.note}</p>
      ) : (
        <>
          <button
            title="Модель получит имена таблицы, поля, сервисов и варианты свойств поля"
            className="outline"
            disabled={busy}
            onClick={() =>
              action(diff.name, async () => {
                suggest(undefined);
                suggest(await editor.request(diff.name));
              })
            }
          >
            {pending === diff.name ? "Подождите…" : "Сравнить с ИИ"}
          </button>
          {ai && (
            <div className="schema-advice">
              <strong>
                {ai.choice
                  ? "ИИ предлагает вариант №" + ai.choice
                  : "Недостаточно данных"}
              </strong>
              <p>{ai.reason}</p>
              {!!ai.choice && (
                <button
                  disabled={busy}
                  onClick={() => choose(String(ai.choice))}
                >
                  Выбрать №{ai.choice}
                </button>
              )}
              {note.length + ai.reason.length + 1 <= 2000 &&
                !note.includes(ai.reason) && (
                  <button
                    disabled={busy}
                    onClick={() =>
                      setNote([note, ai.reason].filter(Boolean).join("\n"))
                    }
                  >
                    Добавить в комментарий
                  </button>
                )}
            </div>
          )}
          <label>
            Вариант для карты
            <select
              value={mode}
              disabled={busy}
              onChange={(e) => choose(e.target.value)}
            >
              <option value="">Автоматически</option>
              {diff.values.map((v) => (
                <option key={v.definition} value={v.definition + 1}>
                  №{v.definition + 1} · {sources[v.definition].service} ·{" "}
                  {v.type}
                </option>
              ))}
              <option value="custom">Свой вариант</option>
            </select>
          </label>
          {mode === "custom" && (
            <>
              <label>
                Тип поля
                <input
                  type="text"
                  maxLength={160}
                  value={value.type}
                  disabled={busy}
                  onChange={(e) =>
                    setColumn({ ...value, type: e.target.value })
                  }
                />
              </label>
              <div className="schema-flags">
                {["PK", "FK", "UK"].map((k) => (
                  <label key={k}>
                    <input
                      type="checkbox"
                      disabled={busy}
                      checked={value.keys.includes(k)}
                      onChange={(e) =>
                        setColumn({
                          ...value,
                          keys: e.target.checked
                            ? [...value.keys, k]
                            : value.keys.filter((x) => x !== k),
                        })
                      }
                    />
                    {k}
                  </label>
                ))}
                <label>
                  <input
                    disabled={busy}
                    type="checkbox"
                    checked={value.mandatory}
                    onChange={(e) =>
                      setColumn({ ...value, mandatory: e.target.checked })
                    }
                  />
                  Обязательное
                </label>
              </div>
            </>
          )}
          <label>
            Комментарий
            <textarea
              rows={3}
              maxLength={2000}
              value={note}
              disabled={busy}
              placeholder="Что известно об этом поле?"
              onChange={(e) => setNote(e.target.value)}
            />
          </label>
          <div className="schema-flags">
            <button
              className="primary"
              disabled={busy || (column ? !column.type.trim() : !note.trim())}
              onClick={() =>
                action(diff.name, async () => {
                  await editor.request(diff.name, { column, note });
                })
              }
            >
              {column ? "Сохранить решение" : "Сохранить комментарий"}
            </button>
            {saved && (
              <button
                disabled={busy}
                onClick={() => {
                  if (
                    window.confirm(
                      "Удалить решение и комментарий для поля " +
                        diff.name +
                        "?",
                    )
                  )
                    action(diff.name, async () => {
                      await editor.request(diff.name, {
                        column: null,
                        note: "",
                      });
                    });
                }}
              >
                Сбросить
              </button>
            )}
          </div>
        </>
      )}
    </div>
  );
}
export default function TableFields({
  table,
  editor,
}: {
  table: Item;
  editor?: Editor;
}) {
  const [pending, wait] = useState("");
  const [error, fail] = useState({ field: "", message: "" });
  const [modified, setModified] = useState<string[]>([]);
  const mark = useCallback((name: string, dirty: boolean) => {
    setModified((old) =>
      dirty ? [...old, name] : old.filter((k) => k !== name),
    );
  }, []);
  const status = editor?.onStatus;
  useEffect(() => {
    status?.({
      waiting: !!pending,
      failure: error.message,
      dirty: modified.length > 0,
    });
  }, [status, pending, error, modified]);
  useEffect(() => () => status?.({ waiting: false, failure: "" }), [status]);
  async function action(field: string, fn: () => Promise<void>) {
    wait(field);
    fail({ field: "", message: "" });
    try {
      await fn();
    } catch (e) {
      fail({ field, message: String(e) });
    } finally {
      wait("");
    }
  }

  const sources = table.definitions || [];
  const diffs = table.differences || [];
  const conflicts = diffs.filter((d) => d.conflicting).length;
  const [onlyDiffs, setOnlyDiffs] = useState(false);
  const byName = new Map(diffs.map((d) => [d.name, d]));
  return (
    <>
      {diffs.length > 0 && (
        <div className="schema-summary">
          <h4>Расхождения схем</h4>
          <p>
            Разные свойства полей · {conflicts}
            <br />
            Есть не во всех описаниях · {diffs.length - conflicts}
          </p>
          <details>
            <summary>Источники · {sources.length}</summary>
            {sources.map((s, i) => (
              <div className="schema-source" key={i}>
                <span>
                  {s.service} · {origin[s.origin]} · полей {s.count}
                </span>
                <code>{s.source}</code>
              </div>
            ))}
          </details>
          <p>
            Раскройте поле, чтобы сравнить описания. По умолчанию приоритет у
            миграций, затем у PlantUML и ORM.
          </p>
          <p>
            Решено ·{" "}
            {diffs.filter((d) => d.decision?.column && !d.stale).length} из{" "}
            {diffs.length}. Изменения касаются только карты.
          </p>
          {table.fields!.length > diffs.length && (
            <label>
              <input
                type="checkbox"
                checked={onlyDiffs}
                onChange={(e) => setOnlyDiffs(e.target.checked)}
              />
              Только расхождения · {diffs.length}
            </label>
          )}
        </div>
      )}
      {table.fields?.map((field) => {
        const diff = byName.get(field.name);
        if (!diff && onlyDiffs) return null;
        const row = (
          <span className="field" key={field.name}>
            <b>{field.keys.join(" ")}</b>
            <span>
              {field.name}
              {field.mandatory ? " *" : ""}
            </span>
            <code>{field.type}</code>
          </span>
        );
        if (!diff) return row;
        return (
          <details className="schema-field" key={field.name}>
            <summary>
              {row}
              <small>
                {diff.stale
                  ? "Проверить заново"
                  : diff.decision?.column
                    ? "Решено" +
                      (diff.decision.note ? " · " + diff.decision.note : "")
                    : diff.decision?.note
                      ? "Комментарий · " + diff.decision.note
                      : diff.conflicting
                        ? "Свойства различаются"
                        : "Есть не во всех описаниях"}
              </small>
            </summary>
            {sources.map((s, i) => {
              const value = diff.values.find((f) => f.definition === i);
              return (
                <div key={i} className="schema-source">
                  <span>
                    №{i + 1} · {s.service} · {origin[s.origin]}
                  </span>
                  {(!diff.decision?.column || diff.stale) &&
                    value === diff.values[0] && <strong>На карте</strong>}
                  <div>
                    {value
                      ? [
                          value.type,
                          value.keys.join(" "),
                          value.mandatory
                            ? "обязательное"
                            : "обязательность не указана",
                        ]
                          .filter(Boolean)
                          .join(" · ")
                      : "Поле не описано"}
                  </div>
                  <code>{s.source}</code>
                </div>
              );
            })}
            <Decision
              key={JSON.stringify([diff.decision, diff.stale, diff.values])}
              diff={diff}
              sources={sources}
              editor={editor}
              mark={mark}
              action={action}
              pending={pending}
            />
            {error.field === diff.name && (
              <p role="alert" className="error">
                {error.message}
              </p>
            )}
          </details>
        );
      })}
    </>
  );
}
