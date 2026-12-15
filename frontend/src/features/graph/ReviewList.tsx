import React, { useCallback, useEffect, useId, useRef, useState } from "react";
import { answerReview, getReview, type ReviewItem, type ReviewSide } from "../../api/graph";
import { ZoteroLink } from "../../components/ui/ZoteroLink";
import { CORRECTIONS_CHANGED, paperLabel } from "./logic.ts";
import PassagePair from "./PassagePair";
import { reviewQuestion } from "./things.ts";

const messageOf = (error: unknown) => (error instanceof Error ? error.message : "Something went wrong.");

const paperLink = (side: ReviewSide) => (
  <ZoteroLink itemKey={side.paper.item_key} groupId={side.paper.group_id}>{paperLabel(side.paper)}</ZoteroLink>
);

/** Library's list of pairs the model was unsure about, one question at a time. Nothing on a card says what the model thought. */
const ReviewList: React.FC<{ onAnswered?: () => void; reloadVersion?: number }> = ({ onAnswered, reloadVersion }) => {
  const [items, setItems] = useState<ReviewItem[]>([]);
  const [count, setCount] = useState(0);
  const [position, setPosition] = useState(0);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const question = useRef<HTMLHeadingElement>(null);
  const moved = useRef(false); // focus follows the reader's own move, never the first load
  const uid = useId();

  const load = useCallback(async () => {
    try {
      const review = await getReview();
      setItems(review.items);
      setCount(review.count);
      setPosition(0);
      setError("");
    } catch (e) {
      setError(messageOf(e));
    }
  }, []);

  // Pairs may appear after a run or regroup (reloadVersion) or return after an Undo made elsewhere. Its own answers are ignored: it keeps its place.
  useEffect(() => { void load(); }, [load, reloadVersion]);
  useEffect(() => {
    const onChange = (e: Event) => {
      if ((e as CustomEvent<string>).detail !== uid) void load();
    };
    window.addEventListener(CORRECTIONS_CHANGED, onChange);
    return () => window.removeEventListener(CORRECTIONS_CHANGED, onChange);
  }, [load, uid]);

  // Focus moves after the render that shows the new card, never onto one not there yet.
  useEffect(() => {
    if (!moved.current) return;
    moved.current = false;
    (question.current ?? document.getElementById("corrections-title"))?.focus(); // the list is gone after the last card
  }, [position, items]);

  const item = items[position];
  if (!item) return error ? <p className="desk-notice desk-notice--error" role="alert">{error}</p> : null;

  async function next(answered: boolean) {
    setError("");
    moved.current = true;
    if (position + 1 < items.length) {
      setPosition(position + 1);
      if (answered) setCount((n) => Math.max(0, n - 1));
    } else await load();
  }

  async function answer(how: "same" | "different" | "kind_of") {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      await answerReview(item.id, how);
    } catch (e) {
      setError(messageOf(e));
      setBusy(false);
      return;
    }
    window.dispatchEvent(new CustomEvent(CORRECTIONS_CHANGED, { detail: uid }));
    onAnswered?.();
    await next(true);
    setBusy(false);
  }

  async function skip() {
    if (busy) return;
    setBusy(true);
    await next(false);
    setBusy(false);
  }

  const missing = [item.a, item.b].filter((side) => !side.passage);
  return (
    <details className="lib-section" id="graph-review" open>
      <summary>To review · {count}</summary>
      <p className="review__count">{position + 1} of {items.length}</p>
      <h4 tabIndex={-1} ref={question}>{reviewQuestion(item.kind)}</h4>
      <PassagePair a={item.a.passage} b={item.b.passage} aLabel={paperLink(item.a)} bLabel={paperLink(item.b)} />
      {missing.map((side, i) => (
        <p key={i} className="lib-hint">{paperLink(side)}: “{side.surface}” has no passage to quote.</p>
      ))}
      {error && <p className="desk-notice desk-notice--error" role="alert">{error}</p>}
      <div className="review__answers" role="group" aria-label="Answer">
        <button type="button" className="btn" aria-disabled={busy} onClick={() => void answer("same")}>Same</button>
        <button type="button" className="btn" aria-disabled={busy} onClick={() => void answer("different")}>Different</button>
        <button type="button" className="btn" aria-disabled={busy} onClick={() => void answer("kind_of")}>First is a kind of second</button>
        <button type="button" className="btn" aria-disabled={busy} onClick={() => void skip()}>Skip</button>
      </div>
      <p className="lib-hint">Your answers are kept, and every later rebuild follows them.</p>
    </details>
  );
};

export default ReviewList;
