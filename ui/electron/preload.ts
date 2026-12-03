import { contextBridge, ipcRenderer } from "electron";

contextBridge.exposeInMainWorld("pf", {
  info: () => ipcRenderer.invoke("app:info"),
  pickExcel: () => ipcRenderer.invoke("dialog:pick-excel"),
  pickFolder: (current?: string) => ipcRenderer.invoke("dialog:pick-folder", current),
  openExternal: (url: string) => ipcRenderer.invoke("app:open-external", url),
});
