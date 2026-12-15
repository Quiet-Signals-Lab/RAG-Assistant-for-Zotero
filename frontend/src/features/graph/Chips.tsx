import React, { useState } from "react";
import type { ThingChip } from "../../api/graph";
import { chipLabel, kindLabel } from "./things.ts";

const SHOWN = 8;

/** What this paper shares with others; each chip opens the papers that mention it. */
const Chips: React.FC<{ things: ThingChip[]; onOpen: (id: string) => void }> = ({ things, onOpen }) => {
  const [all, setAll] = useState(false);
  if (things.length === 0) return null;
  const shown = all ? things : things.slice(0, SHOWN);
  return (
    <>
      <ul className="thing-chips" aria-label="Shared with other papers">
        {shown.map((t) => (
          <li key={t.id}>
            <button type="button" className="chip" aria-label={chipLabel(t)} onClick={() => onOpen(t.id)}>
              <span className="chip__kind">{kindLabel(t.kind)}</span> <b>{t.name}</b> · {t.papers}
            </button>
          </li>
        ))}
      </ul>
      {!all && things.length > SHOWN && (
        <button type="button" className="link-button" onClick={() => setAll(true)}>Show all {things.length}</button>
      )}
    </>
  );
};

export default Chips;
