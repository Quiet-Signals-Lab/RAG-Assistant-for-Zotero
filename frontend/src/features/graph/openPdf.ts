import { getPdf } from "../../api/graph";
import { buildZoteroOpenPdfUri, openLocalPdf, tryOpenZoteroUri } from "../../utils/zotero";

/** Open a paper's PDF at a page: Zotero's reader when the attachment is known, else the system viewer. */
export async function openPaperPdf(itemId: string, page?: number | null): Promise<void> {
  const pdf = await getPdf(itemId);
  if (pdf.pdf_key && tryOpenZoteroUri(buildZoteroOpenPdfUri(pdf.pdf_key, page ?? null, pdf.group_id))) return;
  if (pdf.pdf_path) return openLocalPdf(pdf.pdf_path);
  throw new Error("This paper has no PDF to open.");
}
