import React from "react";
import { buildZoteroSelectUri, tryOpenZoteroUri } from "../../utils/zotero";

interface Props {
  itemKey?: string | null;
  groupId?: string | number | null;
  children: React.ReactNode;
  className?: string;
}

/** A paper's name as a link that selects the item in Zotero. Plain text when the key is unknown. */
export function ZoteroLink({ itemKey, groupId, children, className }: Props) {
  const uri = buildZoteroSelectUri(itemKey, groupId);
  if (!uri) return <>{children}</>;
  return (
    <a
      href={uri}
      title="Show in Zotero"
      className={className ? `zotero-link ${className}` : "zotero-link"}
      onClick={(e) => {
        e.preventDefault();
        e.stopPropagation(); // the row around a name selects or opens something else
        tryOpenZoteroUri(uri);
      }}
    >
      {children}
    </a>
  );
}
