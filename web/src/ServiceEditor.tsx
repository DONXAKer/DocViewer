import { StudyButton } from "./Analysis";
import { MergeButton } from "./MergeObjects";
import { useState, useEffect } from "react";
import { Braces } from "lucide-react";
import type { Item } from "./model";

export type Editor = {
  services: Item[];
  onStatus: (value: {
    waiting: boolean;
    failure: string;
    dirty?: boolean;
  }) => void;
  merge: () => void;
  study?: () => void;
  generate: () => Promise<string>;
  save: (fields: {
    description?: string;
    domain?: string;
    others?: string[];
  }) => Promise<void>;
};

export default function ServiceEditor({
  item,
  editor,
}: {
  item: Item;
  editor: Editor;
}) {
  const [text, setText] = useState(item.description || "");
  const [suggestion, setSuggestion] = useState("");
  const [grouping, setGrouping] = useState(false);
  const [domain, setDomain] = useState(item.domain || "");
  const [name, setName] = useState("");
  const [others, setOthers] = useState<string[]>([]);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const { onStatus } = editor;
  const domains = [
    ...new Set(
      editor.services.map((s) => s.domain).filter((d): d is string => !!d),
    ),
  ].sort();
  const next = domain === "*" ? name.trim() : domain;
  const changeGroup =
    grouping && (next !== (item.domain || "") || others.length > 0);
  const changed = text.trim() !== (item.description || "").trim();
  useEffect(() => {
    onStatus({
      waiting: !!busy,
      failure: error,
      dirty: changed || changeGroup,
    });
    return () => onStatus({ waiting: false, failure: "" });
  }, [onStatus, busy, error, changed, changeGroup]);
  async function submit(generate: boolean) {
    setBusy(generate ? "generate" : "save");
    setError("");
    try {
      if (generate) setSuggestion(await editor.generate());
      else
        await editor.save({
          ...(changed ? { description: text } : {}),
          ...(changeGroup ? { domain: next, others } : {}),
        });
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy("");
    }
  }
  return (
    <div className="service-editor">
      {editor.study && (
        <StudyButton
          open={editor.study}
          disabled={!!busy || changed || grouping || !!suggestion}
        />
      )}
      <MergeButton
        open={editor.merge}
        disabled={!!busy || changed || grouping || !!suggestion}
      />
      <div className="line">
        <label htmlFor="service-description">Описание</label>
        <button
          disabled={!!busy || (!!editor.study && (changed || grouping))}
          title={
            editor.study && (changed || grouping)
              ? "Сохраните или сбросьте изменения карточки"
              : undefined
          }
          onClick={() => submit(true)}
        >
          {busy === "generate" ? "Анализирую…" : "Сгенерировать с ИИ"}
        </button>
      </div>
      {editor.study && (
        <small>
          ИИ изучит код и настройки через локальный API. Описание можно
          проверить до сохранения.
        </small>
      )}
      <textarea
        id="service-description"
        rows={4}
        maxLength={4000}
        value={text}
        disabled={busy === "save"}
        placeholder="Что делает сервис"
        onChange={(e) => setText(e.target.value)}
      />
      {suggestion && (
        <div className="draft">
          <strong>Черновик ИИ</strong>
          <p>{suggestion}</p>
          <div className="line">
            <button
              disabled={!!busy}
              onClick={() => {
                setText(suggestion);
                setSuggestion("");
              }}
            >
              Подставить
            </button>
            <button disabled={!!busy} onClick={() => setSuggestion("")}>
              Отклонить
            </button>
          </div>
        </div>
      )}
      <button
        className="domain-action"
        aria-expanded={grouping}
        disabled={!!busy}
        onClick={() => {
          setGrouping(!grouping);
          setOthers([]);
          setDomain(item.domain || "");
          setName("");
        }}
      >
        <Braces size={16} />{" "}
        {grouping
          ? "Отменить выбор домена"
          : item.domain
            ? "Изменить домен"
            : "Объединить в домен"}
      </button>
      {grouping && (
        <fieldset disabled={!!busy}>
          <select
            aria-label="Домен"
            value={domain}
            onChange={(e) => setDomain(e.target.value)}
          >
            <option value="">Без домена</option>
            {domains.map((d) => (
              <option key={d}>{d}</option>
            ))}
            <option value="*">+ Новый домен</option>
          </select>
          {domain === "*" && (
            <input
              autoFocus
              aria-label="Название домена"
              maxLength={100}
              type="text"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder="Название домена"
            />
          )}
          {editor.services.length > 1 && (
            <>
              <small>
                {next
                  ? "Добавить вместе с этим сервисом"
                  : "Также убрать из домена"}
              </small>
              <div className="domain-members">
                {editor.services
                  .filter((s) => s.id !== item.id)
                  .map((s) => (
                    <label key={s.id}>
                      <input
                        type="checkbox"
                        checked={others.includes(s.id)}
                        onChange={(e) =>
                          setOthers(
                            e.target.checked
                              ? [...others, s.id]
                              : others.filter((id) => id !== s.id),
                          )
                        }
                      />
                      <span>
                        {s.name}
                        {s.domain && <small> · {s.domain}</small>}
                      </span>
                    </label>
                  ))}
              </div>
            </>
          )}
        </fieldset>
      )}
      {(changed || grouping) && (
        <div className="line actions">
          <button
            className="primary"
            disabled={
              !!busy ||
              (!changed && !changeGroup) ||
              (grouping && domain === "*" && !next)
            }
            onClick={() => submit(false)}
          >
            {busy === "save" ? "Сохраняю…" : "Сохранить"}
            {changeGroup && others.length > 0
              ? " · " + (1 + others.length)
              : ""}
          </button>
          <button
            disabled={!!busy}
            onClick={() => {
              setText(item.description || "");
              setDomain(item.domain || "");
              setOthers([]);
              setGrouping(false);
              setError("");
              setName("");
            }}
          >
            Сбросить
          </button>
        </div>
      )}
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
    </div>
  );
}
