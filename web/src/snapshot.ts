import type { Item, Model } from "./model";

type Index = { chunks?: Record<string, string>; terms?: Record<string, string[]> };
type Encoded<T> = T | { gzip: string };

async function decode<T extends object>(value: Encoded<T>): Promise<T> {
  if (!("gzip" in value)) return value;
  const raw = atob(value.gzip);
  const bytes = new Uint8Array(raw.length);
  for (let i = 0; i < bytes.length; i++) bytes[i] = raw.charCodeAt(i);
  const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream("gzip"));
  return JSON.parse(await new Response(stream).text());
}

type Details = Record<string, Pick<Item, "internals" | "markdown" | "fields" | "diagrams">>;

function readChunk(key: string) {
  return new Promise<Details>((resolve, reject) => {
    const script = document.createElement("script") as HTMLScriptElement & {
      payload?: Encoded<Details>;
    };
    const fail = () => {
      script.remove();
      reject(new Error("Не удалось открыть детали. Проверьте папку data рядом с HTML."));
    };
    if (!/^[a-f0-9]{64}$/.test(key)) return fail();
    script.src = "./data/" + key + ".js";
    script.onerror = fail;
    script.onload = () => {
      script.remove();
      if (!script.payload) return fail();
      resolve(decode<Details>(script.payload));
    };
    document.head.appendChild(script);
  });
}

export interface SnapshotSource {
  model: Model;
  terms(id: string): string[];
  details(id: string): Promise<Details> | undefined;
}

export async function openSnapshot(element: HTMLElement): Promise<SnapshotSource> {
  const { chunks = {}, terms = {}, ...model } = await decode<Model & Index>(
    JSON.parse(element.textContent!),
  );
  element.textContent = "";
  const pending = new Map<string, Promise<Details>>();
  return {
    model,
    terms: (id) => terms[id] ?? [],
    details(id) {
      const chunk = chunks[id];
      if (!chunk) return;
      if (!pending.has(id)) {
        pending.set(id, readChunk(chunk).catch((err) => {
          pending.delete(id);
          throw err;
        }));
      }
      return pending.get(id);
    },
  };
}
