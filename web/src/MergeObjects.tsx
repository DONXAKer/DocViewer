import { useState } from "react";
import { GitMerge } from "lucide-react";
import type { Item, Model } from "./model";

export function MergeButton({
  open,
  disabled = false,
}: {
  open: () => void;
  disabled?: boolean;
}) {
  return (
    <button
      className="outline"
      disabled={disabled}
      title={
        disabled
          ? "Сохраните или отмените изменения карточки"
          : "Объединить дубли"
      }
      onClick={open}
    >
      <GitMerge size={15} />
      Объединить
    </button>
  );
}

function canJoin(a: Item, b: Item) {
  return (
    !b.missing &&
    a.db === b.db &&
    (a.kind === b.kind || (a.kind === "external" && b.kind === "service"))
  );
}
const label = (n: Item) => n.name + " · " + n.id;

export default function MergeObjects({
  model,
  item,
  busy,
  apply,
}: {
  model: Model;
  item?: Item;
  busy: boolean;
  apply: (source: string, target: string, undo: boolean) => void;
}) {
  const [query, search] = useState("");
  const [other, pick] = useState("");
  const [primary, setPrimary] = useState("");
  const last = model.object_merges?.at(-1);
  if (!item)
    return (
      last && (
        <div className="merge-form">
          <p>Вернуть отдельные объекты и их исходные связи?</p>
          <code>
            {last[0]} → {last[1]}
          </code>
          <button
            className="primary"
            disabled={busy}
            onClick={() => apply(last[0], last[1], true)}
          >
            Отменить объединение
          </button>
        </div>
      )
    );
  const options = model.nodes.filter(
    (n) => n.id !== item.id && (canJoin(n, item) || canJoin(item, n)),
  );
  const matches = options.filter((n) =>
    label(n).toLowerCase().includes(query.trim().toLowerCase()),
  );
  const second = matches.find((n) => n.id === other);
  const main =
    second && (primary === second.id || !canJoin(second, item) ? second : item);
  const duplicate = main === item ? second : item;
  const edges = model.edges.filter(
    (e) => e.source === duplicate?.id || e.target === duplicate?.id,
  );
  const internal = edges.filter(
    (e) => e.source === main?.id || e.target === main?.id,
  ).length;
  return (
    <div className="merge-form">
      <div>
        Открыт объект <strong>{label(item)}</strong>
      </div>
      {!options.length ? (
        <p>Нет совместимых объектов для объединения.</p>
      ) : (
        <>
          <label>
            Второй объект
            <input
              type="search"
              placeholder="Поиск по названию или ID"
              value={query}
              onChange={(e) => {
                search(e.target.value);
                pick("");
                setPrimary("");
              }}
            />
          </label>
          <select
            aria-label="Второй объект"
            value={other}
            onChange={(e) => {
              pick(e.target.value);
              setPrimary("");
            }}
          >
            <option value="">
              {matches.length ? "Выберите объект" : "Нет совпадений"}
            </option>
            {matches.map((n) => (
              <option key={n.id} value={n.id}>
                {label(n)}
              </option>
            ))}
          </select>
          {second && main && duplicate && (
            <>
              <label>
                Главный объект
                <select
                  value={main.id}
                  onChange={(e) => setPrimary(e.target.value)}
                >
                  {[item, second].map((n) => (
                    <option
                      key={n.id}
                      disabled={!canJoin(n === item ? second : item, n)}
                      value={n.id}
                    >
                      {label(n)}
                    </option>
                  ))}
                </select>
              </label>
              <div className="merge-preview">
                <code>
                  {duplicate.id} → {main.id}
                </code>
                <p>
                  На карте останется «{main.name}». Его описание и домен имеют
                  приоритет. Связи дубля перейдут к нему, одинаковые связи
                  объединятся.
                </p>
                {internal > 0 && (
                  <p>Связи между этими объектами исчезнут ({internal}).</p>
                )}
                {main.kind === "db" && (
                  <p>Таблицы с одинаковой схемой и именем объединятся.</p>
                )}
                <small>
                  Выбор сохранится при повторном сканировании. Отменить
                  последнее объединение можно на общей карте.
                </small>
              </div>
              <button
                className="primary"
                disabled={busy}
                onClick={() => apply(duplicate.id, main.id, false)}
              >
                Подтвердить объединение
              </button>
            </>
          )}
        </>
      )}
    </div>
  );
}
