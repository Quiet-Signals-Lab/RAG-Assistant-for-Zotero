// Colour tags: small coloured circles on papers that share a chosen attribute. Pure, no imports.
export const COLOUR_COUNT = 8;
export const ATTRIBUTE_KINDS: { kind: string; label: string }[] = [
  { kind: "tag", label: "Tags" },
  { kind: "collection", label: "Collections" },
  { kind: "author", label: "Authors" },
  { kind: "method", label: "Methods" },
  { kind: "problem", label: "Problems" },
  { kind: "dataset", label: "Datasets" },
  { kind: "measure", label: "Measures" },
  { kind: "software", label: "Software" },
  { kind: "source", label: "Sources" },
  { kind: "person", label: "People" },
  { kind: "place", label: "Places" },
  { kind: "period", label: "Periods" },
];
export interface Attribute { kind: string; name: string }
/** `colour` is 0 to 7: the token `--tag-<colour + 1>`. */
export interface ColourTag extends Attribute { colour: number }

const same = (a: Attribute, kind: string, name: string) => a.kind === kind && a.name === name;

export function addTag(tags: ColourTag[], kind: string, name: string): ColourTag[] {
  if (tags.length >= COLOUR_COUNT || tags.some((t) => same(t, kind, name))) return tags;
  const colour = Array.from({ length: COLOUR_COUNT }, (_, c) => c).find((c) => !tags.some((t) => t.colour === c)) as number;
  return [...tags, { kind, name, colour }];
}

export const removeTag = (tags: ColourTag[], kind: string, name: string): ColourTag[] => tags.filter((t) => !same(t, kind, name));

export const coloursFor = (tags: ColourTag[], attributes: Attribute[]): number[] =>
  tags.filter((t) => attributes.some((a) => same(a, t.kind, t.name))).map((t) => t.colour);

export function choices(shared: (Attribute & { item_ids: string[] })[], tags: ColourTag[]) {
  const open = shared.filter((s) => !tags.some((t) => same(t, s.kind, s.name)));
  const kinds = [...ATTRIBUTE_KINDS, ...[...new Set(open.map((s) => s.kind))]
    .filter((k) => !ATTRIBUTE_KINDS.some((a) => a.kind === k))
    .map((k) => ({ kind: k, label: k.charAt(0).toUpperCase() + k.slice(1) }))];
  return kinds
    .map(({ kind, label }) => ({ kind, label, options: open.filter((s) => s.kind === kind).map((s) => ({ name: s.name, count: s.item_ids.length })) }))
    .filter((g) => g.options.length > 0);
}

/** Why the "Add colour tag" menu can or cannot offer something: full, nothing shared, or every shared attribute already in use. */
export function addState(shared: (Attribute & { item_ids: string[] })[], tags: ColourTag[]): "ok" | "full" | "none" | "used" {
  if (tags.length >= COLOUR_COUNT) return "full";
  if (choices(shared, tags).length) return "ok";
  return shared.length ? "used" : "none";
}
