// What the connections' model steps and Compare say. Pure, no imports: the node check runs it.
type AspectReason = { kind: string; aspect?: string | null };

export const COLUMNS: { id: string; label: string }[] = [
  { id: "problem", label: "Problem" },
  { id: "method", label: "Method" },
  { id: "data", label: "Data or source" },
  { id: "finding", label: "Finding" },
];

export const MODEL_STEPS: { key: string; label: string; hint: string; job: string }[] = [
  {
    key: "aspects", label: "What passages are about", job: "passage_aspect",
    hint: "Labels each pair of similar passages with what both are about: the problem, method, data or finding. It runs only when you start it, on the language model you chose, and carries on after a restart.",
  },
  {
    key: "things", label: "Methods, datasets and sources", job: "pick_mentions",
    hint: "Finds the methods, datasets and sources that two or more of your papers mention, and groups the same ones together. It runs only when you start it, on the language model you chose, and carries on after a restart. Every name and quote shown comes from your papers.",
  },
];

export const ABOUT: Record<string, string> = {
  problem: "the problem", method: "the method", data: "the data or source", finding: "the finding",
};

/** The distinct aspects of the similar reasons, in order. */
function aspectsOf(reasons: AspectReason[]): string[] {
  const found = reasons.filter((r) => r.kind === "similar" && r.aspect).map((r) => r.aspect as string);
  return found.filter((a, i) => found.indexOf(a) === i);
}

export function aboutLine(reasons: AspectReason[]): string {
  const found = aspectsOf(reasons);
  return found.length ? `about ${found.map((a) => ABOUT[a] ?? a).join(" and ")}` : "";
}

export function similarEdgeText(reasons: AspectReason[]): string {
  const found = aspectsOf(reasons);
  return found.length ? `similar: ${found.join(", ")}` : "similar passages";
}

export function etaText(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined) return "";
  if (seconds < 60) return "under a minute left";
  if (seconds < 3600) return `about ${Math.round(seconds / 60)} min left`;
  return `about ${Math.round(seconds / 3600)} h left`;
}

export function modelLine(model: string, local: boolean, measured: boolean, eta: number | null | undefined): string {
  const name = model.slice(model.indexOf("/") + 1);
  const left = etaText(eta);
  return `${name}${local ? " on this computer" : ""}${measured ? "" : " · not measured for this step"}${left ? ` · ${left}` : ""}`;
}

export function cloudHint(provider: string, passages: number | null): string {
  const sent = passages === null ? "passages" : `up to ${passages.toLocaleString("en-US")} passages`;
  return `Off: these steps use only a model on this computer. On: ${sent} from your library are sent to ${provider}.`;
}

// backend/graph/builder.py NO_MODEL: the row offers "Choose one" for it instead of the text.
export const NO_MODEL = "No language model is set up. Choose one under Language model.";

/** A model step's row: whether it offers Start, and what its model line shows. `problem` is the status's
 * model_problem, undefined until the status has loaded. */
export function modelRow(running: boolean, started: boolean, done: boolean, problem: string | undefined): { start: boolean; meta: "none" | "model" | "choose" | "problem" } {
  return {
    start: !(running && started) && !done,
    meta: problem === undefined ? "none" : problem === "" ? "model" : problem === NO_MODEL ? "choose" : "problem",
  };
}
