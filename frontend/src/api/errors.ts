// No imports: scripts/graph.check.mjs runs this under node, where client.ts (window, import.meta.env) cannot load.
/** The Error a failed request throws; `status` is the HTTP status when the backend answered. */
export type ApiError = Error & { status?: number };

/** Turn a non-2xx response into an Error carrying the backend's message and the HTTP status. */
export async function errorFromResponse(res: Response): Promise<ApiError> {
  const text = await res.text();
  const fail = (message: string): ApiError => Object.assign(new Error(message), { status: res.status });
  try {
    const body = JSON.parse(text);
    const detail = body?.detail ?? body?.error;
    if (typeof detail === "string") return fail(detail);
    if (detail) return fail(JSON.stringify(detail));
  } catch {
    // not JSON
  }
  return fail(`Request failed: ${res.status} ${text}`);
}

/** The HTTP status of a failed request, or undefined when the backend never answered. */
export function statusOf(error: unknown): number | undefined {
  return (error as ApiError | null)?.status;
}
