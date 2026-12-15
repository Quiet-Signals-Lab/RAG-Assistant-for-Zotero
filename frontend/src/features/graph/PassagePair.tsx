import React from "react";
import type { Passage } from "../../api/graph";
import type { Span } from "../../types/desk";
import { Highlighted } from "../desk/parts";
import { sharedWords } from "./logic";

const Side: React.FC<{ passage: Passage; label: React.ReactNode; spans?: Span[] }> = ({ passage, label, spans }) => (
  <figure>
    <figcaption>{label}{passage.page ? ` · p. ${passage.page}` : ""}</figcaption>
    <blockquote className="passage__text"><Highlighted text={passage.text} spans={spans} /></blockquote>
  </figure>
);

/** Two passages side by side with the words they share marked. */
export const PassagePair: React.FC<{ a: Passage | null; b: Passage | null; aLabel: React.ReactNode; bLabel: React.ReactNode }> = ({ a, b, aLabel, bLabel }) => {
  if (!a && !b) return null;
  // A passage that carries its own mark (a shared thing's wording) is marked there alone; shared words would only add noise.
  const marked = !!(a?.mark || b?.mark);
  const [sa, sb] = marked ? [a?.mark && [a.mark], b?.mark && [b.mark]] : a && b ? sharedWords(a.text, b.text) : [undefined, undefined];
  return (
    <div className="pair">
      {a && <Side passage={a} label={aLabel} spans={sa || undefined} />}
      {b && <Side passage={b} label={bLabel} spans={sb || undefined} />}
    </div>
  );
};

export default PassagePair;
