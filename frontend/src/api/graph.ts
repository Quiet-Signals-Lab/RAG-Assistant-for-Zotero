import { request } from "./client";
import type { ColourTag } from "../features/graph/window/colourTags";
import type { Arrange, Point } from "../features/graph/window/layouts";
import type { MapSettings } from "../features/graph/window/mapState";
import type { Span } from "../types/desk";

export interface Paper { item_id: string; item_key: string; group_id: number | null; title: string; year: number | null; authors: string[] }
export interface Passage { id: string; text: string; page: number | null; section: string | null; mark?: Span }
export interface Reason { kind: string; direction: "out" | "in" | null; detail: string; score: number; a: Passage | null; b: Passage | null; aspect?: string | null; thing_id?: string; a_wording?: string; b_wording?: string }
export interface ItemConnections { item: Paper; things?: ThingChip[]; groups: { kind: string; rows: { paper: Paper; reasons: Reason[] }[] }[] }
export interface LinkDetail { a: Paper; b: Paper; reasons: Reason[] }
export interface SharedAttribute { kind: string; name: string; item_ids: string[] }
export interface MapLink { a: string; b: string; reasons: (Omit<Reason, "a" | "b"> & { a_chunk: string | null; b_chunk: string | null })[] }
export interface GraphMap {
  papers: (Paper & { seed: boolean; attributes: { kind: string; name: string }[] })[];
  links: MapLink[]; shared: SharedAttribute[]; total: number; limit: number;
  /** Papers of the request the connection store does not have; they are left off the map. */
  missing: number;
}
export interface MapRequest { item_ids: string[]; kinds?: string[]; year_from?: number; year_to?: number; collection?: string; expand?: string; limit?: number }
/** A mention in a paper, named the way corrections name it so they survive a rebuild. */
export interface MentionRef { item_key: string; kind: string; wording: string }
export interface ThingChip { id: string; kind: string; name: string; papers: number }
export interface ThingRow { paper: Paper; role: "uses" | "compares" | "mentions"; surface: string; mention: MentionRef; passage: Passage | null }
export interface ThingPage {
  id: string; kind: string; name: string; wordings: { wording: string; surface: string; papers: number; count: number; refs: MentionRef[] }[];
  /** The mentions that gave the thing its name; with each wording's refs they are all of its mentions. The backend caps a list but sends the full count, so a cut is visible. */
  named_count: number; named_refs: MentionRef[];
  broader: { id: string; name: string }[]; narrower: { id: string; name: string }[];
  papers: ThingRow[]; others: { id: string; name: string; papers: number }[];
}
export interface ReviewSide { paper: Paper; passage: Passage | null; surface: string; mention: MentionRef }
export interface ReviewItem { id: number; kind: string; a: ReviewSide; b: ReviewSide }
/** `kind_of`: `a` is the narrower thing, `b` the broader. */
export type CorrectionBody =
  | { kind: "not_connected"; a_key: string; b_key: string; link: string; a_label?: string; b_label?: string; a_wording?: string; b_wording?: string }
  | { kind: "same" | "different" | "kind_of"; a: MentionRef[]; b: MentionRef[]; a_label?: string; b_label?: string }
  | { kind: "not_this"; mention: MentionRef; label?: string }
  | { kind: "rename"; mention: MentionRef; name: string; label?: string };
export type Correction = CorrectionBody & { id: string; at: string };
export interface StepProgress { done: number; total: number; model?: string; eta_seconds?: number | null }
/** Steps: references, citations, similar, online, and the model steps (aspects). `started` names the model steps the reader started;
 * `model_problem` is what stops them by Connections' own cloud switch, "" when nothing does. */
export interface BuildStatus {
  running: boolean; error: string | null; steps: Partial<Record<string, StepProgress>>; started?: string[]; model_problem?: string;
  /** Regrouping the things is running; `regroup_error` is why the last one stopped, "" when it did not. */
  regrouping?: boolean; regroup_error?: string;
}
export interface CompareCell { passage: Passage | null; source: string; things?: { id: string; name: string }[] }
export interface CompareRow { paper: Paper; cells: Record<string, CompareCell | null> }
export interface CompareTable { columns: string[]; rows: CompareRow[]; total: number; pending: number; working: boolean; error: string | null }
/** A map kept in graph.json; `missing` counts the papers that have left the index since it was saved. */
export interface SavedMap {
  id: string; name: string; at: string; item_ids: string[]; seeds: string[]; settings: MapSettings;
  colour_tags: ColourTag[]; layout: Arrange; positions: Record<string, Point>; missing: number;
}
export interface PaperPdf { pdf_key: string | null; group_id: number | null; pdf_path: string }

const id = encodeURIComponent;
const post = (body?: unknown, signal?: AbortSignal): RequestInit => ({ method: "POST", body: body === undefined ? undefined : JSON.stringify(body), signal });

/** A paper whose connections are not built yet comes back as a 404; callers tell it apart by `statusOf(error) === 404` (from ./errors), not the message. */
export function getItemConnections(itemId: string, signal?: AbortSignal): Promise<ItemConnections> {
  return request<ItemConnections>(`/api/graph/item/${id(itemId)}`, { signal });
}

export function getLink(a: string, b: string, signal?: AbortSignal): Promise<LinkDetail> {
  return request<LinkDetail>(`/api/graph/link?a=${id(a)}&b=${id(b)}`, { signal });
}

export function getMap(body: MapRequest, signal?: AbortSignal): Promise<GraphMap> {
  return request<GraphMap>("/api/graph/map", post(body, signal));
}

export function getBuildStatus(): Promise<BuildStatus> {
  return request<BuildStatus>("/api/graph/status");
}

export function startBuild(body: { steps?: string[]; cloud?: boolean } = {}): Promise<{ started: boolean }> {
  return request<{ started: boolean }>("/api/graph/build", post(body));
}

export function focusItem(itemId: string): Promise<{ focused: boolean }> {
  return request<{ focused: boolean }>("/api/graph/focus", post({ item_id: itemId }));
}

export function getEstimate(steps: string[]): Promise<{ passages: number; calls: number }> {
  return request<{ passages: number; calls: number }>(`/api/graph/estimate?steps=${id(steps.join(","))}`);
}

export function getCompare(body: { item_ids: string[]; columns: string[]; cloud?: boolean }, signal?: AbortSignal): Promise<CompareTable> {
  return request<CompareTable>("/api/graph/compare", post(body, signal));
}

export function pauseBuild(): Promise<{ paused: boolean }> {
  return request<{ paused: boolean }>("/api/graph/pause", post());
}

export async function listCorrections(): Promise<Correction[]> {
  return (await request<{ corrections: Correction[] }>("/api/graph/corrections")).corrections;
}

export function addCorrection(body: CorrectionBody): Promise<Correction> {
  return request<Correction>("/api/graph/corrections", post(body));
}

export async function undoCorrection(correctionId: string): Promise<void> {
  await request<unknown>(`/api/graph/corrections/${id(correctionId)}`, { method: "DELETE" });
}

export function getPdf(itemId: string): Promise<PaperPdf> {
  return request<PaperPdf>(`/api/graph/pdf/${id(itemId)}`);
}

export function listMaps(): Promise<{ maps: SavedMap[] }> {
  return request<{ maps: SavedMap[] }>("/api/graph/maps");
}

export function saveMap(mapId: string, map: Omit<SavedMap, "id" | "at" | "missing">): Promise<SavedMap> {
  return request<SavedMap>(`/api/graph/maps/${id(mapId)}`, { method: "PUT", body: JSON.stringify(map) });
}

export function deleteMap(mapId: string): Promise<{ deleted: boolean }> {
  return request<{ deleted: boolean }>(`/api/graph/maps/${id(mapId)}`, { method: "DELETE" });
}

export function readMapRequest(body: { text: string; kinds: { id: string; label: string }[]; collections: string[]; settings: MapSettings }): Promise<{ settings: MapSettings; changed: boolean; message: string }> {
  return request<{ settings: MapSettings; changed: boolean; message: string }>("/api/graph/map_request", post(body));
}

export function getThing(thingId: string, signal?: AbortSignal): Promise<ThingPage> {
  return request<ThingPage>(`/api/graph/thing/${id(thingId)}`, { signal });
}

export function getReview(): Promise<{ count: number; items: ReviewItem[] }> {
  return request<{ count: number; items: ReviewItem[] }>("/api/graph/review");
}

export function answerReview(reviewId: number, answer: "same" | "different" | "kind_of"): Promise<Correction> {
  return request<Correction>("/api/graph/review", post({ id: reviewId, answer }));
}

export function stopRegroup(): Promise<{ stopped: boolean }> {
  return request<{ stopped: boolean }>("/api/graph/regroup/stop", post());
}

export function regroup(cloud: boolean): Promise<{ started: boolean }> {
  return request<{ started: boolean }>("/api/graph/regroup", post({ cloud }));
}
