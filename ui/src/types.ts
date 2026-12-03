export type LogEvent = {
  ts: string;
  thread: number | null;
  level: "info" | "success" | "warn" | "error" | string;
  msg: string;
};

export type ThreadState = {
  id: number;
  status: string;
  task_id: number | null;
  browser_visible: boolean;
  sku?: string;
  query?: string | null;
  run_no?: number | null;
  run_target?: number | null;
  profile?: string | null;
  profile_kind?: string | null;
  proxy?: string | null;
  proxy_ip?: string | null;
  hwnd?: number | null;
};

export type Stats = {
  pending: number;
  done: number;
  errors: number;
  paused: number;
  total: number;
  threads_active: number;
  run_state: string;
  ok: number;
  runs_done?: number;
  runs_target?: number;
  progress_percent?: number;
  progress_tasks?: number;
  run_started_at?: string | null;
  run_finished_at?: string | null;
  run_elapsed_sec?: number;
};

export type RunRow = {
  id: number;
  task_id: number | null;
  thread_id: number | null;
  result: string;
  position: number | null;
  cart_added: number;
  liked: number;
  sku: string | null;
  query: string | null;
  marketplace: string | null;
  started_at: string;
  finished_at: string;
  error_msg: string | null;
};

export type QuickActions = {
  cart_from_search: boolean;
  goto_cart: boolean;
  view_photos: boolean;
  favorite: boolean;
};

export type Settings = {
  general: {
    proxies_file: string;
    dir_active: string;
    threads: number;
    proxy_max_threads: number;
    repeat_limit: number;
    repeat_cooldown_min: number;
    error_limit: number;
    sync_enabled: boolean;
    sync_interval_sec: number;
    quick_actions: QuickActions;
  };
  view: {
    profile_use_pct: number;
    like_pct: number;
    cart_pct: number;
    other_sellers_pct: number;
    see_also_pct: number;
    compare_pct: number;
    review_like_pct: number;
    max_search_pages: number;
    deep_position_api: boolean;
    direct_card_on_missing: boolean;
    card_time_sec: [number, number];
    reviews_time_sec: [number, number];
  };
  browser: {
    provider: "camoufox" | "cdp" | "vanilla" | "adspower" | "shardx";
    channel: "auto" | "chrome" | "edge" | "chromium";
    headless: boolean;
    locale: string;
    timezone: string;
    enabled: boolean;
    check_url: string;
  };
  license: { key: string; server: string };
  captcha: {
    api_key: string;
    enabled: boolean;
    solve_timeout_sec: number;
    poll_interval_sec: number;
    attempts: number;
  };
  ltespace: {
    api_key: string;
    enabled: boolean;
    proxies_file: string;
    sync_proxies: boolean;
    rotate_on_block: boolean;
    rotate_before_run: boolean;
    protocol: "http" | "socks" | "auto";
  };
};

export type LtespaceProxy = {
  id: number | null;
  port: number;
  host: string;
  ip?: string | null;
  masked: string;
  tariff: string | null;
  operator: string | null;
  city: string | null;
  country: string | null;
  rotation: number | null;
  expire: string | null;
  active: boolean;
  manual_rotation_available: boolean;
};

export type LtespaceStatus = {
  ok: boolean;
  enabled: boolean;
  balance: number | null;
  currency: string | null;
  proxies: LtespaceProxy[];
  file: string;
  error: string | null;
};

export type LicenseStatus = {
  enabled: boolean;
  valid: boolean;
  mode: string;
  hwid: string;
  server: string;
  key: string;
  subject: string | null;
  expires: string | null;
  days_left: number | null;
  features: string[];
  error: string | null;
  warning: string | null;
  offline_until: string | null;
  last_check: string | null;
};

export type SyncState = {
  backend: string;
  mode: string;
  enabled: boolean;
  last_pull: string | null;
  last_push: string | null;
  pulled: number;
  pushed: number;
  last_error: string | null;
  interval: number;
};

export type SchedulerState = {
  enabled: boolean;
  interval_min: number;
  last_run: string | null;
  next_run: string | null;
  last_result: string | null;
  run_state: string;
};

export type Report = {
  tasks: { pending: number; done: number; errors: number; paused: number; total: number };
  runs: { total: number; ok: number; errors: number; today: number };
  profiles: { active: number; busy: number };
  proxies: { total: number; busy: number; invalid: number };
  sessions: { threads: number };
  processes: { chromium: number; chromium_mb: number; backend_mb: number };
  disk: { db_mb: number; artifacts_mb: number; artifacts_files: number };
  scheduler: SchedulerState;
};

export type AppInfo = { apiBase: string; token: string; wsUrl: string };



export type UpdateStatus = {
  current: string;
  channel: string;
  manifest_url: string;
  latest: string | null;
  available: boolean;
  download_url: string | null;
  notes: string | null;
  published_at: string | null;
  checked_at: string | null;
  error: string | null;
};

export type ManualItem = {
  id: string;
  created_at: string;
  kind: string;
  profile: string;
  profile_kind: string;
  proxy: string;
  pid: number | null;
  hwnd: number | null;
  visible: boolean;
  url: string;
};

export type ProfileEntry = { name: string; path: string };

export type ProfileLists = { active: ProfileEntry[] };
