import type { Source } from "./session";

export type Role = "user" | "assistant";

export interface ChatMessage {
  id: string;
  role: Role;
  content: string;
  reasoning?: string; // Optional AI reasoning content
  fromApp?: boolean; // the application wrote this reply, not the model
  sources?: Source[];
}
