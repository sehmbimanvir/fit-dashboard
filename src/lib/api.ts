import axios from "axios";
import type { Activity, OverviewStats, RecordPoint } from "../types";

type StorageInfo = {
  data_dir: string;
  db_path: string;
  fit_files_dir: string;
};

type SyncSummary = {
  scanned: number;
  imported: number;
  duplicates: number;
  blacklisted: number;
  skipped: number;
  failed: number;
};

type ClearBlacklistSummary = {
  removed: number;
};

type BlacklistCountSummary = {
  count: number;
};

const configuredBase = (import.meta.env.VITE_API_BASE ?? "http://localhost:8080").replace(/\/$/, "");
const apiBase = configuredBase.endsWith("/api") ? configuredBase : `${configuredBase}/api`;

const SESSION_KEY = "sessionToken";
const SESSION_TS_KEY = "sessionTokenTs";
const SESSION_TTL_MS = 72 * 60 * 60 * 1000; // 72 hours

function isTauriRuntime(): boolean {
  return false;
}

function getStoredSession(): string | null {
  const token = localStorage.getItem(SESSION_KEY);
  if (!token) return null;
  const ts = localStorage.getItem(SESSION_TS_KEY);
  if (!ts) return null;
  if (Date.now() - Number(ts) > SESSION_TTL_MS) {
    localStorage.removeItem(SESSION_KEY);
    localStorage.removeItem(SESSION_TS_KEY);
    return null;
  }
  return token;
}

let sessionToken: string | null = getStoredSession();

const webClient = axios.create({
  baseURL: apiBase
});

webClient.interceptors.request.use((config) => {
  if (sessionToken) {
    config.headers["X-Session"] = sessionToken;
  }
  return config;
});

function sanitizeActivityName(name: string, device?: string): string {
  if (!name) return name;

  // 1. Remove prefix like "YYYY-MM-DD-HHMMSS-"
  const prefixRegex = /^\d{4}-\d{2}-\d{2}-\d{6}-/;
  let sanitized = name.replace(prefixRegex, "");

  // 2. Explicitly remove any "-Manvir’s Apple Watch" suffix (handling curly/straight quotes, spaces, and different dashes)
  sanitized = sanitized.replace(/\s*[-–—]\s*Manvir[’']s\s+Apple\s+Watch/gi, "");

  // 3. Remove suffix matching the device name if present
  if (device && device.trim()) {
    const trimmedDevice = device.trim();
    const escapedDevice = trimmedDevice
      .replace(/[-\/\\^$*+?.()|[\]{}]/g, '\\$&') // Escape regex special chars
      .replace(/['’]/g, "['’]")                  // Support curly/straight quotes
      .replace(/\s+/g, "[\\s\\xa0]+");           // Support any whitespace/non-breaking space
    const suffixRegex = new RegExp(`-${escapedDevice}$`, 'i');
    if (suffixRegex.test(sanitized)) {
      sanitized = sanitized.replace(suffixRegex, "");
    }
  }

  return sanitized.trim();
}

export const api = {
  setSession(token: string | null) {
    sessionToken = token;
    if (token) {
      localStorage.setItem(SESSION_KEY, token);
      if (!localStorage.getItem(SESSION_TS_KEY)) {
        localStorage.setItem(SESSION_TS_KEY, String(Date.now()));
      }
    } else {
      localStorage.removeItem(SESSION_KEY);
      localStorage.removeItem(SESSION_TS_KEY);
    }
  },

  getStoredSession,

  async status(): Promise<{ needs_onboarding: boolean }> {
    const res = await webClient.get("/status");
    return res.data;
  },

  async onboard(username: string, password: string) {
    const res = await webClient.post("/onboard", { username, password });
    return res.data;
  },

  async unlock(password: string) {
    const res = await webClient.post("/unlock", { password });
    return res.data;
  },

  async logout() {
    await webClient.post("/logout");
  },

  async importFit(file: File) {
    const fd = new FormData();
    fd.append("file", file);
    try {
      const res = await webClient.post("/import-fit", fd);
      return res.data as { status: "ok" | "duplicate" | "skipped"; activity_id?: number };
    } catch (error) {
      if (axios.isAxiosError(error)) {
        if (!error.response) {
          throw new Error("network error: backend unreachable or upload rejected by size limit");
        }
        const details = (error.response?.data as { error?: string } | undefined)?.error;
        throw new Error(details ?? error.message);
      }
      throw error;
    }
  },

  async importActivityPath(path: string) {
    throw new Error("path-based import is only supported in desktop mode");
  },

  async syncFitFiles(): Promise<SyncSummary> {
    const res = await webClient.post("/sync-fit-files");
    return res.data;
  },

  async listSyncFiles(): Promise<string[]> {
    const res = await webClient.get("/sync-fit-files/list");
    return res.data;
  },

  async processSyncFile(path: string): Promise<{ status: "imported" | "duplicate" | "blacklisted" | "skipped" | "ignored"; file: string }> {
    const res = await webClient.post("/sync-fit-files/process", { path });
    return res.data;
  },

  async getStorageInfo(): Promise<StorageInfo> {
    const res = await webClient.get("/storage-info");
    return res.data;
  },

  async clearBlacklistedHashes(): Promise<ClearBlacklistSummary> {
    const res = await webClient.post("/blacklist/clear");
    return res.data;
  },

  async getBlacklistedHashCount(): Promise<BlacklistCountSummary> {
    const res = await webClient.get("/blacklist/count");
    return res.data;
  },

  async listActivities(): Promise<Activity[]> {
    const res = await webClient.get("/activities");
    const data = res.data as Activity[];
    return data.map((activity) => ({
      ...activity,
      activity_name: sanitizeActivityName(activity.activity_name, activity.device)
    }));
  },

  async getOverview(): Promise<OverviewStats> {
    const res = await webClient.get("/overview");
    return res.data;
  },

  async getRecords(activityId: number, resolutionMs = 10000): Promise<RecordPoint[]> {
    const res = await webClient.get(`/records/${activityId}`, {
      params: { resolution_ms: resolutionMs }
    });
    return res.data;
  },

  async renameActivity(activityId: number, name: string) {
    await webClient.patch(`/activities/${activityId}`, { name });
  },

  async deleteActivity(activityId: number) {
    await webClient.delete(`/activities/${activityId}`);
  },

  async getLifetimeRunningStats(): Promise<{
    count: number;
    total_distance_m: number;
    total_duration_s: number;
    max_distance_m: number;
    avg_distance_m: number;
    avg_duration_s: number;
  }> {
    const res = await webClient.get("/activities/running/stats");
    return res.data;
  },

  async verifySupporterCode(code: string): Promise<boolean> {
    const res = await webClient.post("/supporter/verify", { code });
    return res.data;
  },

  async getSupporterStatus(): Promise<boolean> {
    const res = await webClient.get("/supporter/status");
    return res.data;
  },

  async setSupporterStatus(active: boolean): Promise<boolean> {
    const res = await webClient.post("/supporter/status", { active });
    return res.data;
  }
};
