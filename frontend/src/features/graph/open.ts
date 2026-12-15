import { getElectronAPI } from "../../utils/electron";

/** Open these papers as a map in the second window; in a browser, in a window of the same page. */
export function openGraph(itemIds: string[]): void {
  const ids = [...new Set(itemIds)];
  const api = getElectronAPI();
  if (api) {
    void api.openGraphWindow(ids).catch(() => undefined); // the main process says nothing a reader could act on
    return;
  }
  const { origin, pathname, search } = window.location;
  window.open(`${origin}${pathname}${search}#/graph${ids.length ? `?items=${ids.join(",")}` : ""}`, "graph");
}
