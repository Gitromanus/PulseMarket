import type { AppInfo } from "./types";

declare global {
  interface Window {
    pf: {
      info: () => Promise<AppInfo>;
      pickExcel: () => Promise<string | null>;
      pickFolder: (current?: string) => Promise<string | null>;
      openExternal: (url: string) => Promise<boolean>;
    };
  }
}

export {};
