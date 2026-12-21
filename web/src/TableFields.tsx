import { useState } from "react";
import type { Item } from "./model";

const origin = { migration: "Миграция", orm: "ORM", diagram: "PlantUML" };

export default function TableFields({ table }: { table: Item }) {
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
            Раскройте поле, чтобы сравнить описания. Приоритет у миграций, затем
            у PlantUML и ORM.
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
                {diff.conflicting
                  ? "Свойства различаются"
                  : "Есть не во всех описаниях"}
              </small>
            </summary>
            {sources.map((s, i) => {
              const value = diff.values.find((f) => f.definition === i);
              return (
                <div key={i} className="schema-source">
                  <span>
                    {s.service} · {origin[s.origin]}
                  </span>
                  {value === diff.values[0] && <strong>На карте</strong>}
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
          </details>
        );
      })}
    </>
  );
}
