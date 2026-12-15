export type Snippet = {
  id: string;
  text: string;
  context: string;
  confidence: number;
  pageNumber?: number;
  section?: string;
  characterOffset?: number;
};

export type Source = {
  documentId: string;
  title: string;
  author: string;
  year?: string | number;
  confidence: number;
  pageNumber?: number;
  section?: string;
  retrievalTimestamp: number;
  snippets: Snippet[];
  // Legacy fields for backward compatibility
  zoteroKey?: string;
  localPdfPath?: string;
  authors?: string; // Backward compatibility with full authors list
  itemId?: string;
  itemKey?: string; // what Zotero needs to show the item
  groupId?: number; // set for a group library
};

export type Message = { 
  id: string; 
  role: "user" | "assistant"; 
  content: string; 
  createdAt: string;
  sources?: Source[];  // Response-scoped sources
  timestamp?: number;  // When response was generated
  reasoning?: string;  // Optional AI reasoning steps
  fromApp?: boolean;   // The application wrote this reply; messages saved without it were the model's
};

export type Session = {
  id: string;
  title: string;
  createdAt: string;
  updatedAt: string;
  messages: Message[];
  /** Zotero item ids the chat answers from, in sessions saved when search could open one. */
  itemIds?: string[];
};
