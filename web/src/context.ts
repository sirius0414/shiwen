import { createContext, useContext } from "react";
import type { Resource } from "./api";
import type { Key } from "./i18n";
import type { ExclusionReceipt, Route, Session, Today } from "./models";

type Workspace = {
  session: Session;
  today: Resource<Today>;
  route: Route;
  go: (target: Route) => void;
  refresh: (message?: Key) => void;
  afterRemoval: (kind: "knowledge" | "thread", receipts: ExclusionReceipt[]) => void;
  epoch: number;
  logout: () => void;
  drafts: Record<string, string>;
  draft: (id: string, text: string) => void;
};
export const WorkspaceContext = createContext<Workspace | null>(null);
export function useWorkspace() {
  const value = useContext(WorkspaceContext);
  if (!value) throw Error("WorkspaceContext");
  return value;
}
