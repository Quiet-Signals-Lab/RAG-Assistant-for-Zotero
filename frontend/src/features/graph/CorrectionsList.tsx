import React, { useCallback, useEffect, useId, useRef, useState } from "react";
import { listCorrections, undoCorrection, type Correction } from "../../api/graph";
import { CORRECTIONS_CHANGED, groupLabel } from "./logic";
import { correctionLine } from "./things.ts";

const messageOf = (error: unknown) => (error instanceof Error ? error.message : "Something went wrong.");

/** Library's list of the reader's "Not connected" corrections, newest first, each undoable. */
const CorrectionsList: React.FC = () => {
  const [items, setItems] = useState<Correction[]>([]);
  const [error, setError] = useState("");
  const [said, setSaid] = useState("");
  const heading = useRef<HTMLHeadingElement>(null);
  const uid = useId();

  const load = useCallback(async (): Promise<boolean> => {
    try {
      setItems(await listCorrections());
      setError("");
      return true;
    } catch (e) {
      setError(messageOf(e));
      return false;
    }
  }, []);

  useEffect(() => { void load(); }, [load]);

  // A "Not connected" or Undo made in an open list. Its own event is ignored: undo() reloads and keeps the reader's place.
  useEffect(() => {
    const onChange = (e: Event) => {
      if ((e as CustomEvent<string>).detail !== uid) void load();
    };
    window.addEventListener(CORRECTIONS_CHANGED, onChange);
    return () => window.removeEventListener(CORRECTIONS_CHANGED, onChange);
  }, [load, uid]);

  async function undo(item: Correction, what: string) {
    setSaid("");
    try {
      await undoCorrection(item.id);
    } catch (e) {
      setError(messageOf(e));
      return;
    }
    window.dispatchEvent(new CustomEvent(CORRECTIONS_CHANGED, { detail: uid }));
    // Only a list that shows the change may say it happened.
    if (await load()) setSaid(item.kind === "not_connected" ? `Undone. ${what} can be listed as connected again.` : "Undone.");
    heading.current?.focus(); // the row that had focus is gone
  }

  return (
    <section className="lib-section" aria-labelledby="corrections-title">
      <h3 id="corrections-title" className="scope-section-title" tabIndex={-1} ref={heading}>Your corrections</h3>
      <p role="status" className="lib-hint status-line">{said}</p>
      {error && <p className="desk-notice desk-notice--error" role="alert">{error}</p>}
      {items.length === 0 ? (error ? null : (
        <p className="lib-hint">None yet. “Not connected” on a connected paper adds one here, and you can undo it at any time.</p>
      )) : (
        <ul className="corrections">
          {items.map((item) => {
            if (item.kind !== "not_connected") {
              const line = correctionLine(item);
              return (
                <li key={item.id}>
                  <span>{line}</span>
                  <time dateTime={item.at}>{new Date(item.at).toLocaleDateString()}</time>
                  <button type="button" className="btn" aria-label={`Undo: ${line}`} onClick={() => undo(item, line)}>
                    Undo
                  </button>
                </li>
              );
            }
            const a = item.a_label || item.a_key;
            const b = item.b_label || item.b_key;
            return (
              <li key={item.id}>
                <span>Not connected · {groupLabel(item.link).toLocaleLowerCase()}</span>
                <span>
                  {item.a_label ? item.a_label : <span className="mono">{item.a_key}</span>}
                  {" and "}
                  {item.b_label ? item.b_label : <span className="mono">{item.b_key}</span>}
                </span>
                <time dateTime={item.at}>{new Date(item.at).toLocaleDateString()}</time>
                <button type="button" className="btn" aria-label={`Undo: not connected, ${a} and ${b}`} onClick={() => undo(item, `${a} and ${b}`)}>
                  Undo
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
};

export default CorrectionsList;
