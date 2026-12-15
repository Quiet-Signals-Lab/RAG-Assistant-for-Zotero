import React, { useEffect, useRef, useState } from "react";
import type { SavedMap } from "../../../api/graph";
import { openable, optionLine } from "./mapSaving";

/** The menu of saved maps; when one is open, its last option deletes it, asking in place. */
export const SavedMenu: React.FC<{ maps: SavedMap[]; openId: string | null; openName: string; onOpen(id: string): void; onDelete(): Promise<void> }> = ({ maps, openId, openName, onOpen, onDelete }) => {
  const ref = useRef<HTMLDetailsElement>(null);
  const [confirming, setConfirming] = useState(false);
  const close = () => {
    if (ref.current) ref.current.open = false;
    ref.current?.querySelector("summary")?.focus(); // the button pressed is hidden with the menu
    setConfirming(false);
  };
  const [open, setOpen] = useState(false);
  // A <details> does not close itself on Escape or a click elsewhere.
  useEffect(() => {
    if (!open) return;
    const away = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) ref.current.open = false;
    };
    const escape = (e: KeyboardEvent) => {
      if (e.key === "Escape") close();
    };
    document.addEventListener("mousedown", away);
    document.addEventListener("keydown", escape);
    return () => {
      document.removeEventListener("mousedown", away);
      document.removeEventListener("keydown", escape);
    };
  }, [open]);
  return (
    <details className="graph-menu graph-saved" ref={ref} onToggle={(e) => { setOpen(e.currentTarget.open); if (!e.currentTarget.open) setConfirming(false); }}>
      <summary>Saved maps…</summary>
      <div className="graph-menu__items graph-saved__items">
        {maps.length === 0 && <p className="graph-list__hint">No saved maps yet.</p>}
        {maps.map((m) => (
          <button key={m.id} type="button" className="btn" disabled={!openable(m)} aria-current={m.id === openId ? "true" : undefined} onClick={() => { close(); onOpen(m.id); }}>
            {optionLine(m)}
          </button>
        ))}
        {openId && !confirming && <button type="button" className="link-button" onClick={() => setConfirming(true)}>Delete this map</button>}
        {openId && confirming && (
          <div role="group" aria-label="Delete this map">
            <p className="graph-list__hint">Delete “{openName}”?</p>
            <button type="button" className="btn btn--danger" onClick={() => { close(); void onDelete(); }}>Delete</button>
            <button type="button" className="btn" onClick={() => setConfirming(false)}>Keep it</button>
          </div>
        )}
      </div>
    </details>
  );
};

/** The header's one primary action. An unsaved map asks for a name in place; a saved one saves at once. */
export const SaveButton: React.FC<{ saved: boolean; resetKey: string; disabled: boolean; busy: boolean; suggested: string; onSave(name: string | null): Promise<boolean> }> = ({ saved, resetKey, disabled, busy, suggested, onSave }) => {
  const [naming, setNaming] = useState(false);
  const [name, setName] = useState("");
  const button = useRef<HTMLButtonElement>(null);
  const field = useRef<HTMLInputElement>(null);
  // A different map or a different saved map: the name typed belongs to the old one.
  useEffect(() => setNaming(false), [resetKey]);
  useEffect(() => {
    if (naming) field.current?.select();
  }, [naming]);
  const done = () => {
    setNaming(false);
    setTimeout(() => button.current?.focus());
  };
  if (!naming) {
    return (
      <button
        type="button"
        ref={button}
        className="btn btn--primary"
        disabled={disabled}
        aria-disabled={busy || undefined} // not `disabled`: focus stays on the button while it saves
        onClick={() => {
          if (busy) return;
          if (saved) void onSave(null);
          else {
            setName(suggested);
            setNaming(true);
          }
        }}
      >
        Save map
      </button>
    );
  }
  const submit = () => {
    if (name.trim() && !busy) void onSave(name).then((ok) => ok && done());
  };
  return (
    <span className="graph-save">
      <input
        ref={field}
        type="text"
        className="graph-save__name"
        aria-label="Name this map"
        maxLength={80}
        value={name}
        autoFocus
        onChange={(e) => setName(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter") {
            e.preventDefault();
            submit();
          } else if (e.key === "Escape") {
            e.preventDefault();
            done();
          }
        }}
      />
      <button type="button" className="btn btn--primary" disabled={!name.trim() || busy} onClick={submit}>Save</button>
      <button type="button" className="btn" onClick={done}>Cancel</button>
    </span>
  );
};
