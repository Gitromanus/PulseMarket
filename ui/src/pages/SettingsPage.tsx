import { useEffect, useState, type ReactNode } from "react";
import type { ApiClient } from "../api";
import type { LtespaceStatus, Settings } from "../types";

type ProfileRow = {
  name: string;
  new: boolean;
  proxy: string | null;
  proxy_status: string | null;
  proxy_missing: boolean;
  warmed_at: string | null;
  warm_error: string | null;
};
type ProfileStats = {
  active: number;
  new: number;
  done: number;
  noauth: number;
  busy: number;
  unwarmed?: number;
  items?: ProfileRow[];
};
type ProxyRow = {
  index: number;
  server: string;
  masked: string;
  valid: boolean;
  status: string | null;
  profiles: number;
};
type ProxyList = { file: string; items: ProxyRow[]; total: number; invalid: number };
type WarmupStatus = {
  running: boolean;
  total: number;
  done: number;
  failed: number;
  current: string | null;
  error: string | null;
  started_at: string | null;
  finished_at: string | null;
};
type ProxyCheckItem = {
  masked: string;
  server: string;
  status: "ok" | "blocked" | "challenge" | "error";
  http: number | null;
  ip?: string | null;
  error: string | null;
  checked_at: string;
};
type ProxyCheckStatus = {
  running: boolean;
  total: number;
  checked: number;
  ok: number;
  blocked: number;
  challenge: number;
  failed: number;
  current: string | null;
  error: string | null;
  started_at: string | null;
  finished_at: string | null;
  items: ProxyCheckItem[];
};

type FpAuditItem = {
  profile: string;
  label: string;
  visitor_id: string;
  confidence: number | null;
  incognito: boolean;
  headless: boolean;
  browser: string | null;
  os: string | null;
  device: string | null;
  ip: string | null;
  timezone: string | null;
  screen: string | null;
  cores: number | null;
  memory: number | null;
  webgl: string | null;
  stable: boolean;
  runs: number;
  checked_at: string | null;
  duplicate: boolean;
  linked_profiles: string[];
  attach?: boolean;
  ads_profile?: string | null;
};
type FpAuditSummary = {
  checked: number;
  unique_visitors: number;
  linked_groups: { visitor_id: string; profiles: string[] }[];
  linked_profiles: string[];
  low_confidence: string[];
  incognito: string[];
  headless: string[];
  unstable: string[];
  updated_at: string | null;
};
type FpAuditState = {
  status: WarmupStatus;
  items: FpAuditItem[];
  summary: FpAuditSummary;
};

type CaptchaState = {
  ok: boolean;
  enabled: boolean;
  balance: number | null;
  currency: string;
  error: string | null;
};

type AdsPowerState = {
  ok: boolean;
  reachable?: boolean;
  key_ok?: boolean;
  total?: number | null;
  mapped?: number;
  error?: string;
};

type AdsOpenItem = {
  profile_id: string;
  port: number;
  ws: string;
  browser?: string | null;
  updated_at?: string;
};

type ProxyPlanItem = {
  name: string;
  assigned: boolean;
  type?: "http" | "socks5";
  host?: string;
  port?: number;
  user?: string;
  password?: string;
  line?: string;
};

type Props = {
  api: ApiClient;
  settings: Settings;
  onChange: (next: Settings) => void;
  onNotice: (text: string) => void;
};

export default function SettingsPage({ api, settings, onChange, onNotice }: Props) {
  const [section, setSection] = useState<
    "general" | "proxies" | "profiles" | "browser" | "captcha" | "view"
  >("general");
  const [busy, setBusy] = useState(false);
  const [profileStats, setProfileStats] = useState<ProfileStats | null>(null);
  const [genCount, setGenCount] = useState(20);
  const [genBusy, setGenBusy] = useState(false);
  const [warmup, setWarmup] = useState<WarmupStatus | null>(null);
  const [warmCount, setWarmCount] = useState(10);
  const [proxyCheck, setProxyCheck] = useState<ProxyCheckStatus | null>(null);
  const [proxyList, setProxyList] = useState<ProxyList | null>(null);
  const [proxyLine, setProxyLine] = useState("");
  const [proxyBusy, setProxyBusy] = useState(false);
  const [ltStatus, setLtStatus] = useState<LtespaceStatus | null>(null);
  const [ltBusy, setLtBusy] = useState(false);
  const [captchaStatus, setCaptchaStatus] = useState<CaptchaState | null>(null);
  const [captchaBusy, setCaptchaBusy] = useState(false);
  const [fpAudit, setFpAudit] = useState<FpAuditState | null>(null);
  const [fpBusy, setFpBusy] = useState(false);
  const [ads, setAds] = useState<AdsPowerState | null>(null);
  const [adsBusy, setAdsBusy] = useState(false);
  const [fpAttachBusy, setFpAttachBusy] = useState(false);
  const [proxyPlan, setProxyPlan] = useState<ProxyPlanItem[] | null>(null);
  const [proxyPlanBusy, setProxyPlanBusy] = useState(false);

  const loadProfileStats = async () => {
    try {
      setProfileStats(await api.get<ProfileStats>("/api/browser/profiles"));
    } catch {
      /* счётчик не критичен для работы настроек */
    }
  };

  const loadWarmup = async () => {
    try {
      setWarmup(await api.get<WarmupStatus>("/api/browser/warmup"));
    } catch {
      /* статус прогрева не критичен */
    }
  };

  const loadProxyCheck = async () => {
    try {
      setProxyCheck(await api.get<ProxyCheckStatus>("/api/browser/proxies/check"));
    } catch {
      /* проверка прокси не критична */
    }
  };

  const loadProxies = async () => {
    try {
      setProxyList(await api.get<ProxyList>("/api/browser/proxies"));
    } catch {
      /* список прокси не критичен */
    }
  };

  const loadFpAudit = async () => {
    try {
      setFpAudit(await api.get<FpAuditState>("/api/browser/fp-audit"));
    } catch {
      /* проверка отпечатков не критична для работы настроек */
    }
  };

  useEffect(() => {
    void loadProfileStats();
    void loadWarmup();
    void loadProxyCheck();
    void loadProxies();
    void loadFpAudit();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [api]);

  useEffect(() => {
    // ShardBrowser выпилен из настроек: старый сохранённый провайдер
    // переводим на Camoufox, чтобы select не оставался пустым.
    if (settings.browser.provider === "shardx") {
      onChange({
        ...settings,
        browser: { ...settings.browser, provider: "camoufox" },
      });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (!fpAudit?.status.running) return;
    let alive = true;
    const timer = window.setInterval(async () => {
      try {
        const next = await api.get<FpAuditState>("/api/browser/fp-audit");
        if (!alive) return;
        setFpAudit(next);
      } catch {
        /* ядро перезапускается — попробуем на следующем тике */
      }
    }, 2000);
    return () => {
      alive = false;
      window.clearInterval(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [fpAudit?.status.running, api]);

  useEffect(() => {
    if (!warmup?.running) return;
    let alive = true;
    const timer = window.setInterval(async () => {
      try {
        const next = await api.get<WarmupStatus>("/api/browser/warmup");
        if (!alive) return;
        setWarmup(next);
        if (!next.running) {
          void loadProfileStats();
          void loadProxies();
        }
      } catch {
        /* ядро перезапускается — попробуем на следующем тике */
      }
    }, 2000);
    return () => {
      alive = false;
      window.clearInterval(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [warmup?.running, api]);

  useEffect(() => {
    if (!proxyCheck?.running) return;
    let alive = true;
    const timer = window.setInterval(async () => {
      try {
        const next = await api.get<ProxyCheckStatus>("/api/browser/proxies/check");
        if (!alive) return;
        setProxyCheck(next);
        if (!next.running) {
          void loadProxies();
          void loadProfileStats();
        }
      } catch {
        /* ядро перезапускается — попробуем на следующем тике */
      }
    }, 2000);
    return () => {
      alive = false;
      window.clearInterval(timer);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [proxyCheck?.running, api]);

  const generateProfiles = async () => {
    const count = Math.max(1, Math.min(500, Number(genCount) || 0));
    setGenBusy(true);
    try {
      const result = await api.post<{
        ok: boolean;
        error?: string;
        created?: number;
        names?: string[];
        profiles?: ProfileStats;
      }>("/api/browser/profiles/generate", { count });
      if (!result.ok) {
        onNotice(result.error ?? "Не удалось создать профили");
        return;
      }
      await loadProfileStats();
      const names = result.names ?? [];
      onNotice(
        `Создано профилей: ${result.created ?? count}` +
          (names.length ? ` (${names[0]} … ${names[names.length - 1]})` : ""),
      );
    } catch (error) {
      onNotice(String(error).replace("Error: ", ""));
    } finally {
      setGenBusy(false);
    }
  };

  const setGeneral = <K extends keyof Settings["general"]>(key: K, value: Settings["general"][K]) =>
    onChange({ ...settings, general: { ...settings.general, [key]: value } });
  const setView = <K extends keyof Settings["view"]>(key: K, value: Settings["view"][K]) =>
    onChange({ ...settings, view: { ...settings.view, [key]: value } });
  const setBrowser = <K extends keyof Settings["browser"]>(key: K, value: Settings["browser"][K]) =>
    onChange({ ...settings, browser: { ...settings.browser, [key]: value } });
  const setLtespace = <K extends keyof Settings["ltespace"]>(
    key: K,
    value: Settings["ltespace"][K],
  ) => onChange({ ...settings, ltespace: { ...settings.ltespace, [key]: value } });
  const setCaptcha = <K extends keyof Settings["captcha"]>(
    key: K,
    value: Settings["captcha"][K],
  ) => onChange({ ...settings, captcha: { ...settings.captcha, [key]: value } });
  const setFingerprint = <K extends keyof Settings["fingerprint"]>(
    key: K,
    value: Settings["fingerprint"][K],
  ) => onChange({ ...settings, fingerprint: { ...settings.fingerprint, [key]: value } });
  const setQuick = <K extends keyof Settings["general"]["quick_actions"]>(
    key: K,
    value: Settings["general"]["quick_actions"][K],
  ) => setGeneral("quick_actions", { ...settings.general.quick_actions, [key]: value });

  const deleteProfile = async (name: string) => {
    if (
      !window.confirm(
        `Удалить профиль «${name}»? Папка с куки, кэшем и отпечатком будет удалена безвозвратно.`,
      )
    ) {
      return;
    }
    try {
      const result = await api.delete<{ ok: boolean; error?: string }>(
        `/api/browser/profiles/${encodeURIComponent(name)}`,
      );
      if (!result.ok) {
        onNotice(result.error ?? "Не удалось удалить профиль");
        return;
      }
      onNotice(`Профиль ${name} удалён`);
      await loadProfileStats();
    } catch (error) {
      onNotice(String(error).replace("Error: ", ""));
    }
  };

  const startWarmup = async (force = false) => {
    const count = Math.max(1, Math.min(500, Number(warmCount) || 0));
    try {
      const result = await api.post<{
        ok: boolean;
        error?: string;
        total?: number;
        status?: WarmupStatus;
      }>("/api/browser/warmup/start", { count, force });
      if (!result.ok) {
        onNotice(result.error ?? "Не удалось запустить прогрев");
        return;
      }
      if (result.status) setWarmup(result.status);
      onNotice(`Прогрев запущен: ${result.total ?? count} профилей`);
      await loadProfileStats();
    } catch (error) {
      onNotice(String(error).replace("Error: ", ""));
    }
  };

  const stopWarmup = async () => {
    try {
      const result = await api.post<{ ok: boolean; error?: string; status?: WarmupStatus }>(
        "/api/browser/warmup/stop",
      );
      if (result.status) setWarmup(result.status);
      onNotice(result.ok ? "Прогрев остановлен" : (result.error ?? "Прогрев не запущен"));
      await loadProfileStats();
    } catch (error) {
      onNotice(String(error).replace("Error: ", ""));
    }
  };

  const startProxyCheck = async () => {
    try {
      const result = await api.post<{ ok: boolean; error?: string; total?: number; status?: ProxyCheckStatus }>(
        "/api/browser/proxies/check/start",
      );
      if (!result.ok) {
        onNotice(result.error ?? "Не удалось запустить проверку");
        return;
      }
      if (result.status) setProxyCheck(result.status);
      onNotice(`Проверка прокси запущена: ${result.total ?? 0} шт.`);
    } catch (error) {
      onNotice(String(error).replace("Error: ", ""));
    }
  };

  const stopProxyCheck = async () => {
    try {
      const result = await api.post<{ ok: boolean; error?: string; status?: ProxyCheckStatus }>(
        "/api/browser/proxies/check/stop",
      );
      if (result.status) setProxyCheck(result.status);
      onNotice(result.ok ? "Проверка прокси остановлена" : (result.error ?? "Проверка не запущена"));
    } catch (error) {
      onNotice(String(error).replace("Error: ", ""));
    }
  };

  const pruneProxies = async (includeErrors: boolean) => {
    const what = includeErrors ? "нерабочие и заблокированные" : "заблокированные";
    if (!window.confirm(`Удалить из proxies.txt ${what} прокси? Старый файл сохранится в .bak.`)) {
      return;
    }
    try {
      const result = await api.post<{
        ok: boolean;
        error?: string;
        removed?: number;
        left?: number;
        status?: ProxyCheckStatus;
      }>("/api/browser/proxies/prune", { include_errors: includeErrors });
      if (result.status) setProxyCheck(result.status);
      onNotice(
        result.ok
          ? `Удалено прокси: ${result.removed} · осталось: ${result.left}`
          : (result.error ?? "Не удалось почистить прокси"),
      );
      if (result.ok) {
        // У профилей, привязанных к удалённым адресам, сразу выбираем новые.
        await api.post("/api/browser/proxies/assign");
        await loadProxies();
        await loadProfileStats();
      }
    } catch (error) {
      onNotice(String(error).replace("Error: ", ""));
    }
  };

  const addProxy = async () => {
    const line = proxyLine.trim();
    if (!line) return;
    setProxyBusy(true);
    try {
      const result = await api.post<ProxyList & { ok: boolean; error?: string }>("/api/browser/proxies", {
        line,
      });
      if (!result.ok) {
        onNotice(result.error ?? "Не удалось добавить прокси");
        return;
      }
      setProxyLine("");
      setProxyList(result);
      onNotice("Прокси добавлен");
      await loadProfileStats();
    } catch (error) {
      onNotice(String(error).replace("Error: ", ""));
    } finally {
      setProxyBusy(false);
    }
  };

  const deleteProxy = async (index: number) => {
    if (!window.confirm("Удалить этот прокси из файла?")) return;
    setProxyBusy(true);
    try {
      const result = await api.delete<ProxyList & { ok: boolean; error?: string }>(
        `/api/browser/proxies/${index}`,
      );
      if (!result.ok) {
        onNotice(result.error ?? "Не удалось удалить прокси");
        return;
      }
      setProxyList(result);
      onNotice("Прокси удалён");
      await loadProfileStats();
    } catch (error) {
      onNotice(String(error).replace("Error: ", ""));
    } finally {
      setProxyBusy(false);
    }
  };

  const assignProxies = async () => {
    setProxyBusy(true);
    try {
      const result = await api.post<ProxyList & { ok: boolean; error?: string; assigned?: number }>(
        "/api/browser/proxies/assign",
      );
      if (!result.ok) {
        onNotice(result.error ?? "Не удалось закрепить прокси");
        return;
      }
      setProxyList(result);
      onNotice(`Закреплено прокси за профилями: ${result.assigned ?? 0}`);
      await loadProfileStats();
    } catch (error) {
      onNotice(String(error).replace("Error: ", ""));
    } finally {
      setProxyBusy(false);
    }
  };

  const rebalanceProxies = async () => {
    if (
      !window.confirm(
        "Пересчитать привязки всех профилей по всему пулу? У профилей сменится IP.",
      )
    ) {
      return;
    }
    setProxyBusy(true);
    try {
      const result = await api.post<ProxyList & { ok: boolean; error?: string; assigned?: number }>(
        "/api/browser/proxies/rebalance",
      );
      if (!result.ok) {
        onNotice(result.error ?? "Не удалось перераспределить прокси");
        return;
      }
      setProxyList(result);
      onNotice(`Перераспределено профилей: ${result.assigned ?? 0}`);
      await loadProfileStats();
    } catch (error) {
      onNotice(String(error).replace("Error: ", ""));
    } finally {
      setProxyBusy(false);
    }
  };

  const loadLtespace = async () => {
    if (!settings.ltespace.api_key.trim()) {
      onNotice("Сначала сохраните API-ключ LTESpace");
      return;
    }
    setLtBusy(true);
    try {
      setLtStatus(await api.get<LtespaceStatus>("/api/ltespace/status"));
    } catch (error) {
      onNotice(String(error).replace("Error: ", ""));
    } finally {
      setLtBusy(false);
    }
  };

  const loadCaptcha = async () => {
    if (!settings.captcha.api_key.trim()) {
      onNotice("Сначала сохраните API-ключ 2Captcha");
      return;
    }
    setCaptchaBusy(true);
    try {
      await api.put("/api/settings", settings);
      setCaptchaStatus(await api.get<CaptchaState>("/api/captcha/balance"));
    } catch (error) {
      onNotice(String(error).replace("Error: ", ""));
    } finally {
      setCaptchaBusy(false);
    }
  };

  const syncLtespace = async () => {
    setLtBusy(true);
    try {
      const result = await api.post<{
        ok: boolean;
        error?: string;
        written?: number;
        skipped?: number;
        pinned?: number;
        profiles?: number;
        file?: string;
      }>("/api/ltespace/sync");
      if (!result.ok) {
        onNotice(result.error ?? "Не удалось синхронизировать прокси LTESpace");
        return;
      }
      onNotice(
        `LTESpace: ${result.written ?? 0} прокси в пуле, пропущено ${result.skipped ?? 0}, ` +
          `перезакреплено профилей ${result.pinned ?? 0} из ${result.profiles ?? 0}`,
      );
      if (result.file && settings.general.proxies_file !== result.file) {
        onChange({
          ...settings,
          general: { ...settings.general, proxies_file: result.file },
        });
      }
      await loadProxies();
      await loadLtespace();
    } catch (error) {
      onNotice(String(error).replace("Error: ", ""));
    } finally {
      setLtBusy(false);
    }
  };

  const rotateLtespace = async (port: number) => {
    setLtBusy(true);
    try {
      const result = await api.post<{
        ok: boolean;
        error?: string;
        old_ip?: string | null;
        new_ip?: string | null;
      }>("/api/ltespace/rotate", {
        port,
      });
      onNotice(
        result.ok
          ? `LTESpace: IP порта ${port} сменён` +
              (result.new_ip
                ? `: ${result.old_ip ?? "?"} → ${result.new_ip}`
                : "")
          : (result.error ?? "Не удалось сменить IP"),
      );
      if (result.ok) await loadLtespace();
    } catch (error) {
      onNotice(String(error).replace("Error: ", ""));
    } finally {
      setLtBusy(false);
    }
  };

  const save = async () => {
    setBusy(true);
    try {
      await api.put("/api/settings", settings);
      const check = await api.post<{ ok: boolean; warnings: string[] }>("/api/settings/validate", settings);
      await loadProfileStats();
      await loadProxies();
      if (settings.ltespace.api_key.trim()) await loadLtespace();
      onNotice(
        check.warnings.length
          ? `Сохранено, но есть замечания: ${check.warnings.join(" · ")}`
          : "Настройки сохранены",
      );
    } catch (error) {
      onNotice(String(error).replace("Error: ", ""));
    } finally {
      setBusy(false);
    }
  };

  const auditFingerprints = async () => {
    try {
      const result = await api.get<{
        profiles: number;
        unique_seeds: number;
        duplicate_gpu: Record<string, number>;
        duplicate_screens: Record<string, number>;
      }>("/api/browser/fingerprints");
      const gpuDup = Object.keys(result.duplicate_gpu ?? {}).length;
      const screenDup = Object.keys(result.duplicate_screens ?? {}).length;
      onNotice(
        `Отпечатки: профилей ${result.profiles}, уникальных seed ${result.unique_seeds}` +
          (gpuDup ? ` · совпадений GPU ${gpuDup}` : " · GPU уникальны") +
          (screenDup ? ` · экранов ${screenDup}` : " · экраны уникальны"),
      );
    } catch (error) {
      onNotice(String(error).replace("Error: ", ""));
    }
  };

  const checkAdsPower = async () => {
    setAdsBusy(true);
    try {
      // Ключ из формы должен попасть в settings.json — страница статуса
      // читает сохранённые настройки.
      await api.put("/api/settings", settings);
      const state = await api.get<AdsPowerState>("/api/browser/adspower");
      setAds(state);
      onNotice(
        state.ok
          ? `AdsPower ок · профилей в аккаунте ${state.total ?? "?"} · связано ${state.mapped ?? 0}`
          : (state.error ?? "AdsPower недоступен"),
      );
    } catch (error) {
      onNotice(String(error).replace("Error: ", ""));
    } finally {
      setAdsBusy(false);
    }
  };

  const attachFpAudit = async () => {
    setFpAttachBusy(true);
    try {
      const open = await api.get<{ items: AdsOpenItem[] }>("/api/browser/adspower/open");
      if (!open.items.length) {
        onNotice(
          "Открытых профилей AdsPower нет: откройте профиль в AdsPower (кнопка «Открыть») и оставьте окно открытым",
        );
        return;
      }
      const results: string[] = [];
      for (const target of open.items) {
        try {
          const result = await api.post<{
            ok: boolean;
            error?: string;
            item?: { profile?: string; visitor_id?: string; ip?: string };
          }>("/api/browser/fp-audit/attach", { profile_id: target.profile_id });
          results.push(
            result.ok
              ? `${target.profile_id}: ${result.item?.visitor_id ?? "—"} · ${result.item?.ip ?? "—"}`
              : `${target.profile_id}: ${result.error ?? "ошибка"}`,
          );
        } catch (error) {
          results.push(`${target.profile_id}: ${String(error).replace("Error: ", "")}`);
        }
      }
      await loadFpAudit();
      onNotice(`AdsPower: ${results.join(" · ")}`);
    } catch (error) {
      onNotice(String(error).replace("Error: ", ""));
    } finally {
      setFpAttachBusy(false);
    }
  };

  const loadProxyPlan = async () => {
    setProxyPlanBusy(true);
    try {
      const result = await api.get<{ items: ProxyPlanItem[] }>("/api/browser/proxy-plan");
      setProxyPlan(result.items);
    } catch (error) {
      onNotice(String(error).replace("Error: ", ""));
    } finally {
      setProxyPlanBusy(false);
    }
  };

  const copyText = async (text: string) => {
    try {
      await navigator.clipboard.writeText(text);
      onNotice("Скопировано в буфер обмена");
    } catch {
      onNotice(`Не удалось скопировать. Значение: ${text}`);
    }
  };

  const startFpAudit = async () => {
    setFpBusy(true);
    try {
      const result = await api.post<{ ok: boolean; error?: string; total?: number }>(
        "/api/browser/fp-audit/start",
        {
          count: settings.fingerprint.audit_limit,
          api_key: settings.fingerprint.api_key,
        },
      );
      onNotice(
        result.ok
          ? `Проверка через Fingerprint запущена: ${result.total ?? ""} профилей`
          : (result.error ?? "Не удалось запустить проверку"),
      );
      await loadFpAudit();
    } catch (error) {
      onNotice(String(error).replace("Error: ", ""));
    } finally {
      setFpBusy(false);
    }
  };

  const stopFpAudit = async () => {
    setFpBusy(true);
    try {
      await api.post("/api/browser/fp-audit/stop");
      await loadFpAudit();
    } catch (error) {
      onNotice(String(error).replace("Error: ", ""));
    } finally {
      setFpBusy(false);
    }
  };

  const clearFpAudit = async () => {
    setFpBusy(true);
    try {
      await api.post("/api/browser/fp-audit/clear");
      await loadFpAudit();
      onNotice("История проверок отпечатков очищена");
    } catch (error) {
      onNotice(String(error).replace("Error: ", ""));
    } finally {
      setFpBusy(false);
    }
  };

  const testBrowser = async () => {    onNotice("Запускаем браузер…");
    try {
      const result = await api.post<{
        ok: boolean;
        error?: string;
        title?: string;
        http?: number;
        kind?: string;
        profile?: string;
        visible?: boolean;
        hwnd?: number | null;
      }>("/api/browser/check");
      if (!result.ok) {
        onNotice(result.error ?? "Браузер не запустился");
        return;
      }
      onNotice(
        `Браузер ок: «${result.title}» · HTTP ${result.http} · ${result.kind} · ` +
          `профиль ${result.profile}` +
          (result.visible ? ` · окно ${result.hwnd ?? ""}` : " · headless"),
      );
    } catch (error) {
      onNotice(String(error).replace("Error: ", ""));
    }
  };

  const proxyItems = proxyCheck?.items ?? [];
  const badProxies = proxyItems.filter(
    (item) => item.status === "blocked" || item.status === "error",
  );
  const problemProxies = proxyItems.filter((item) => item.status !== "ok");
  const statusText: Record<ProxyCheckItem["status"], string> = {
    ok: "ок",
    blocked: "блок Ozon",
    challenge: "капча",
    error: "ошибка",
  };
  const proxyStatusText: Record<string, string> = {
    ok: "ок",
    blocked: "блок Ozon",
    challenge: "капча",
    error: "ошибка",
    invalid: "не распознан",
  };
  const proxyStatusLabel = (status: string | null | undefined) =>
    status ? (proxyStatusText[status] ?? status) : "не проверен";
  const profileRows = profileStats?.items ?? [];

  return (
    <div className="settings">
      <div className="subtabs">
        <button
          className={section === "general" ? "subtab active" : "subtab"}
          onClick={() => setSection("general")}
        >
          Основные
        </button>
        <button
          className={section === "proxies" ? "subtab active" : "subtab"}
          onClick={() => setSection("proxies")}
        >
          Прокси
        </button>
        <button
          className={section === "profiles" ? "subtab active" : "subtab"}
          onClick={() => setSection("profiles")}
        >
          Профили
        </button>
        <button
          className={section === "browser" ? "subtab active" : "subtab"}
          onClick={() => setSection("browser")}
        >
          Браузер
        </button>
        <button
          className={section === "captcha" ? "subtab active" : "subtab"}
          onClick={() => setSection("captcha")}
        >
          2Captcha
        </button>
        <button className={section === "view" ? "subtab active" : "subtab"} onClick={() => setSection("view")}>
          Просмотр
        </button>
        <div className="spacer" />
        <button className="btn primary" onClick={save} disabled={busy}>
          {busy ? "Сохранение…" : "Сохранить"}
        </button>
      </div>

      {section !== "view" ? (
        <div className="grid">
          {section === "proxies" && (
          <fieldset className="panel">
            <legend>Прокси</legend>
            <Field label="Файл прокси (.txt)" hint="построчно: socks5://user:pass@ip:port">
              <input
                value={settings.general.proxies_file}
                onChange={(e) => setGeneral("proxies_file", e.target.value)}
                placeholder="C:\app\proxies.txt"
              />
            </Field>
            <div className="field">
              <span className="field-label">Список прокси</span>
              <div className="table-wrap" style={{ maxHeight: 240 }}>
                <table>
                  <thead>
                    <tr>
                      <th>#</th>
                      <th>Прокси</th>
                      <th>Статус</th>
                      <th>Профилей</th>
                      <th />
                    </tr>
                  </thead>
                  <tbody>
                    {(proxyList?.items ?? []).map((row) => (
                      <tr key={row.index}>
                        <td className="muted">{row.index + 1}</td>
                        <td title={row.server}>{row.masked}</td>
                        <td>{proxyStatusLabel(row.status)}</td>
                        <td>{row.profiles}</td>
                        <td>
                          <button
                            className="btn danger"
                            type="button"
                            onClick={() => deleteProxy(row.index)}
                            disabled={proxyBusy}
                          >
                            Удалить
                          </button>
                        </td>
                      </tr>
                    ))}
                    {!proxyList?.items.length && (
                      <tr>
                        <td colSpan={5} className="muted">
                          Прокси пока нет
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
              <span className="field-hint">
                Файл: {proxyList?.file || "не задан"}. Пароли скрыты, в файле они сохраняются как есть.
              </span>
              <div className="input-row">
                <input
                  value={proxyLine}
                  onChange={(e) => setProxyLine(e.target.value)}
                  placeholder="http://user:pass@ip:port"
                />
                <button className="btn" type="button" onClick={addProxy} disabled={proxyBusy || !proxyLine.trim()}>
                  Добавить
                </button>
                <button
                  className="btn"
                  type="button"
                  onClick={assignProxies}
                  disabled={proxyBusy || !(proxyList?.total ?? 0)}
                >
                  Закрепить за профилями
                </button>
              </div>
              <div className="input-row">
                <button
                  className="btn danger"
                  type="button"
                  onClick={rebalanceProxies}
                  disabled={proxyBusy || !(proxyList?.total ?? 0)}
                >
                  Перераспределить все
                </button>
              </div>
              <span className="field-hint">
                «Закрепить» добавляет привязки только новым профилям, старые не трогает.
                «Перераспределить все» заново раскладывает все активные профили по всему пулу —
                у них сменится IP.
              </span>
            </div>
            <div className="field">
              <span className="field-label">Прокси LTESpace (API)</span>
              <Toggle
                label="Использовать прокси из аккаунта LTESpace"
                value={settings.ltespace.enabled}
                onChange={(v) => setLtespace("enabled", v)}
              />
              <Field
                label="API-ключ"
                hint="Кабинет → Настройки → API. Ключ применяется после «Сохранить»"
              >
                <input
                  type="password"
                  value={settings.ltespace.api_key}
                  onChange={(e) => setLtespace("api_key", e.target.value)}
                  placeholder="ltespace_…"
                  autoComplete="off"
                />
              </Field>
              <Field
                label="Файл пула LTESpace"
                hint="Отдельный файл: прокси, добавленные вручную, не затираются"
              >
                <input
                  value={settings.ltespace.proxies_file}
                  onChange={(e) => setLtespace("proxies_file", e.target.value)}
                  placeholder="пусто — %APPDATA%\pf-automation\proxies_ltespace.txt"
                />
              </Field>
              <Field
                label="Протокол в пуле"
                hint="http — HTTP CONNECT (годится и для HTTPS), socks5 — SOCKS5"
              >
                <select
                  value={settings.ltespace.protocol}
                  onChange={(e) =>
                    setLtespace(
                      "protocol",
                      e.target.value as Settings["ltespace"]["protocol"],
                    )
                  }
                >
                  <option value="http">http</option>
                  <option value="socks">socks5</option>
                  <option value="auto">auto (http)</option>
                </select>
              </Field>
              <Toggle
                label="Обновлять список прокси перед прогоном"
                value={settings.ltespace.sync_proxies}
                onChange={(v) => setLtespace("sync_proxies", v)}
              />
              <Toggle
                label="Менять IP при блоке Ozon (приватный тариф)"
                value={settings.ltespace.rotate_on_block}
                onChange={(v) => setLtespace("rotate_on_block", v)}
              />
              <Toggle
                label="Новый IP перед каждым прогоном"
                value={settings.ltespace.rotate_before_run}
                onChange={(v) => setLtespace("rotate_before_run", v)}
              />
              <Toggle
                label="Капча: остановить прогон, сменить IP и запустить заново"
                value={settings.ltespace.restart_on_captcha}
                onChange={(v) => setLtespace("restart_on_captcha", v)}
              />
              <Field label="Пауза перед перезапуском, с" hint="0–600">
                <input
                  type="number"
                  min={0}
                  max={600}
                  value={settings.ltespace.captcha_restart_delay_sec}
                  onChange={(e) =>
                    setLtespace(
                      "captcha_restart_delay_sec",
                      Math.max(0, Math.min(600, Number(e.target.value))),
                    )
                  }
                />
              </Field>
              <Field label="Лимит автоперезапусков" hint="0 — без ограничений">
                <input
                  type="number"
                  min={0}
                  max={20}
                  value={settings.ltespace.captcha_restart_limit}
                  onChange={(e) =>
                    setLtespace(
                      "captcha_restart_limit",
                      Math.max(0, Math.min(20, Number(e.target.value))),
                    )
                  }
                />
              </Field>
              <div className="input-row">
                <button className="btn" type="button" onClick={loadLtespace} disabled={ltBusy}>
                  Проверить ключ
                </button>
                <button
                  className="btn"
                  type="button"
                  onClick={syncLtespace}
                  disabled={ltBusy || !settings.ltespace.api_key.trim()}
                >
                  Подтянуть прокси
                </button>
              </div>
              {ltStatus && (
                <div className="hint-block">
                  {ltStatus.ok
                    ? `Баланс ${ltStatus.balance ?? 0} ${ltStatus.currency ?? ""} · прокси ${ltStatus.proxies.length}`
                    : `Ошибка: ${ltStatus.error ?? "неизвестно"}`}
                  {ltStatus.ok &&
                    ltStatus.proxies.map((row) => (
                      <div key={row.port}>
                        {row.host}:{row.port}
                        {row.ip ? ` · IP ${row.ip}` : ""} · {row.tariff ?? "—"} ·{" "}
                        {row.operator ?? "—"} ·{" "}
                        {row.city ?? "—"} · до {row.expire ?? "—"}
                        {row.manual_rotation_available && (
                          <>
                            {" "}
                            <button
                              className="btn"
                              type="button"
                              onClick={() => rotateLtespace(row.port)}
                              disabled={ltBusy}
                            >
                              Сменить IP
                            </button>
                          </>
                        )}
                      </div>
                    ))}
                </div>
              )}
              <span className="field-hint">
                Прокси LTESpace попадают в отдельный файл, а потоки берут их как обычный пул.
                Перед прогоном список обновляется сам; при блоке Ozon IP меняется, если тариф
                поддерживает ручную ротацию.
              </span>
            </div>
            <div className="field">
              <span className="field-label">Проверка прокси на Ozon</span>
              <div className="input-row">
                <button
                  className="btn"
                  type="button"
                  onClick={startProxyCheck}
                  disabled={Boolean(proxyCheck?.running)}
                >
                  {proxyCheck?.running ? "Проверяем…" : "Проверить прокси"}
                </button>
                {proxyCheck?.running && (
                  <button className="btn danger" type="button" onClick={stopProxyCheck}>
                    Стоп
                  </button>
                )}
                {!proxyCheck?.running && badProxies.length > 0 && (
                  <button className="btn danger" type="button" onClick={() => pruneProxies(true)}>
                    Убрать нерабочие ({badProxies.length})
                  </button>
                )}
              </div>
              <span className="field-hint">
                Открывает выдачу Ozon через каждый прокси и отмечает блок-страницу «Похоже, нет
                соединения». Идёт в фоне, прогон должен быть остановлен.
              </span>
              {proxyCheck && proxyCheck.total > 0 && (
                <div className="hint-block">
                  {proxyCheck.running ? "Идёт проверка" : "Проверено"}: {proxyCheck.checked}/
                  {proxyCheck.total} · ок {proxyCheck.ok} · блок {proxyCheck.blocked} · капча{" "}
                  {proxyCheck.challenge} · ошибок {proxyCheck.failed}
                  {proxyCheck.current ? ` · ${proxyCheck.current}` : ""}
                  {proxyCheck.error ? ` · ${proxyCheck.error}` : ""}
                </div>
              )}
              {problemProxies.length > 0 && (
                <div className="hint-block">
                  {problemProxies.slice(0, 12).map((item) => (
                    <div key={item.server}>
                      {item.masked} — {statusText[item.status]}
                      {item.ip ? ` · IP ${item.ip}` : ""}
                      {item.http ? ` (HTTP ${item.http})` : ""}
                      {item.error ? `: ${item.error}` : ""}
                    </div>
                  ))}
                  {problemProxies.length > 12 ? <div>…и ещё {problemProxies.length - 12}</div> : null}
                </div>
              )}
            </div>
          </fieldset>
          )}

          {section === "profiles" && (
          <fieldset className="panel">
            <legend>Директории профилей</legend>
            <Field label="Активные профили">
              <input value={settings.general.dir_active} onChange={(e) => setGeneral("dir_active", e.target.value)} />
            </Field>
            <Field label="Отработанные профили">
              <input value={settings.general.dir_done} onChange={(e) => setGeneral("dir_done", e.target.value)} />
            </Field>
            <Field label="Без авторизации («безакк»)">
              <input value={settings.general.dir_noauth} onChange={(e) => setGeneral("dir_noauth", e.target.value)} />
            </Field>

            <div className="field">
              <span className="field-label">Сейчас в «Активных»</span>
              <div className="hint-block">
                {profileStats
                  ? `${profileStats.active} профилей · к прогреву ${profileStats.unwarmed ?? profileStats.new} · занято ${profileStats.busy} · ` +
                    `отработано ${profileStats.done} · безакк ${profileStats.noauth}`
                  : "…"}
              </div>
            </div>
            <div className="field">
              <span className="field-label">Генератор профилей</span>
              <div className="input-row">
                <input
                  type="number"
                  min={1}
                  max={500}
                  value={genCount}
                  onChange={(e) => setGenCount(Number(e.target.value))}
                />
                <button className="btn" type="button" onClick={generateProfiles} disabled={genBusy}>
                  {genBusy ? "Создаём…" : "Создать"}
                </button>
              </div>
              <span className="field-hint">
                Создаёт пустые папки в «Активные профили» и выдаёт каждой свой отпечаток. Перед
                созданием сохраните пути выше.
              </span>
            </div>
            <div className="field">
              <span className="field-label">Прогрев профилей</span>
              <div className="input-row">
                <input
                  type="number"
                  min={1}
                  max={500}
                  value={warmCount}
                  onChange={(e) => setWarmCount(Number(e.target.value))}
                  title="Сколько профилей прогреть за раз"
                />
                <button
                  className="btn"
                  type="button"
                  onClick={() => void startWarmup(false)}
                  disabled={Boolean(warmup?.running) || (profileStats?.unwarmed ?? 0) === 0}
                >
                  Прогреть непрогретые
                </button>
                <button
                  className="btn"
                  type="button"
                  onClick={() => void startWarmup(true)}
                  disabled={Boolean(warmup?.running)}
                  title="Прогреть заново даже те профили, что прогреты недавно"
                >
                  Прогреть заново
                </button>
                {warmup?.running && (
                  <button className="btn danger" type="button" onClick={stopWarmup}>
                    Стоп
                  </button>
                )}
              </div>
              <span className="field-hint">
                Открывает профили на Ozon (главная, 1–2 поиска, карточка товара), чтобы появились
                куки и история. Работает в {Math.max(1, settings.general.threads)} поток(а) — как
                задано в «Основных», но не больше свободных прокси. Каждый профиль идёт через свой
                закреплённый прокси; прогресс — ниже. Идёт только при остановленном прогоне,
                примерно 40–70 сек на профиль. Повторно профиль не греется, пока не пройдёт порог
                ниже.
              </span>
              <div className="input-row" style={{ marginTop: 8 }}>
                <span className="field-label" style={{ margin: 0 }}>
                  Повторный прогрев через
                </span>
                <input
                  type="number"
                  min={0}
                  max={365}
                  style={{ maxWidth: 80 }}
                  value={settings.general.warmup_repeat_days}
                  onChange={(e) => setGeneral("warmup_repeat_days", Number(e.target.value))}
                  title="Дней до повторного прогрева (0 — каждый раз)"
                />
                <span className="field-hint" style={{ margin: 0 }}>
                  дней (0 — греть каждый раз)
                </span>
              </div>
              {warmup && (warmup.running || warmup.done + warmup.failed > 0) && (
                <div className="hint-block">
                  {warmup.running ? "Идёт прогрев" : "Прогрев завершён"}:{" "}
                  {warmup.done + warmup.failed}/{warmup.total}
                  {warmup.current ? ` · ${warmup.current}` : ""}
                  {warmup.failed ? ` · ошибок ${warmup.failed}` : ""}
                  {warmup.error ? ` · ${warmup.error}` : ""}
                </div>
              )}
            </div>
            <div className="field">
              <span className="field-label">Профили и закреплённые прокси</span>
              <div className="table-wrap" style={{ maxHeight: 280 }}>
                <table>
                  <thead>
                    <tr>
                      <th>Профиль</th>
                      <th>Прогрет</th>
                      <th>Прокси</th>
                      <th />
                    </tr>
                  </thead>
                  <tbody>
                    {profileRows.map((row) => (
                      <tr key={row.name}>
                        <td>{row.name}</td>
                        <td
                          title={row.warm_error ? `Последняя ошибка: ${row.warm_error}` : undefined}
                        >
                          {row.warmed_at ? row.warmed_at : "нет"}
                        </td>
                        <td>
                          {row.proxy
                            ? `${row.proxy} · ${proxyStatusLabel(row.proxy_status)}`
                            : row.proxy_missing
                              ? "прокси удалён из пула"
                              : "не закреплён"}
                        </td>
                        <td>
                          <button
                            className="btn small danger"
                            type="button"
                            title="Удалить профиль вместе с папкой и куки"
                            onClick={() => void deleteProfile(row.name)}
                          >
                            Удалить
                          </button>
                        </td>
                      </tr>
                    ))}
                    {!profileRows.length && (
                      <tr>
                        <td colSpan={4} className="muted">
                          Профилей пока нет
                        </td>
                      </tr>
                    )}
                  </tbody>
                </table>
              </div>
            </div>
          </fieldset>
          )}

          {section === "general" && (
          <fieldset className="panel">
            <legend>Параметры запуска</legend>
            <div className="row3">
              <Field label="Потоков">
                <input
                  type="number"
                  min={1}
                  max={64}
                  value={settings.general.threads}
                  onChange={(e) => setGeneral("threads", Number(e.target.value))}
                />
              </Field>
              <Field label="Лимит повторений" hint="0 = без лимита">
                <input
                  type="number"
                  min={0}
                  value={settings.general.repeat_limit}
                  onChange={(e) => setGeneral("repeat_limit", Number(e.target.value))}
                />
              </Field>
              <Field label="Лимит ошибок" hint="стоп после N подряд">
                <input
                  type="number"
                  min={0}
                  value={settings.general.error_limit}
                  onChange={(e) => setGeneral("error_limit", Number(e.target.value))}
                />
              </Field>
            </div>
            <Field
              label="Потоков на один прокси"
              hint="сколько потоков могут одновременно работать через один IP; 1 — не делить"
            >
              <input
                type="number"
                min={1}
                max={64}
                value={settings.general.proxy_max_threads}
                onChange={(e) => setGeneral("proxy_max_threads", Number(e.target.value))}
              />
            </Field>
            <div className="row3">
              <Field label="Интервал старта потоков, сек" hint="0 — все сразу">
                <input
                  type="number"
                  min={0}
                  max={600}
                  value={settings.general.thread_start_interval_sec}
                  onChange={(e) => setGeneral("thread_start_interval_sec", Number(e.target.value))}
                />
              </Field>
              <Field label="Пауза между карточками, от" hint="секунд">
                <input
                  type="number"
                  min={0}
                  max={3600}
                  value={settings.general.task_gap_min_sec}
                  onChange={(e) => setGeneral("task_gap_min_sec", Number(e.target.value))}
                />
              </Field>
              <Field label="Пауза между карточками, до" hint="секунд">
                <input
                  type="number"
                  min={0}
                  max={3600}
                  value={settings.general.task_gap_max_sec}
                  onChange={(e) => setGeneral("task_gap_max_sec", Number(e.target.value))}
                />
              </Field>
            </div>
          </fieldset>
          )}

          {section === "general" && (
          <fieldset className="panel">
            <legend>Быстрые действия из выдачи / каталога</legend>
            <Toggle
              label="Добавлять в корзину из поиска"
              value={settings.general.quick_actions.cart_from_search}
              onChange={(v) => setQuick("cart_from_search", v)}
            />
            <Toggle
              label="Переходить в корзину"
              value={settings.general.quick_actions.goto_cart}
              onChange={(v) => setQuick("goto_cart", v)}
            />
            <Toggle
              label="Просматривать фото в выдаче"
              value={settings.general.quick_actions.view_photos}
              onChange={(v) => setQuick("view_photos", v)}
            />
            <Toggle
              label="Добавлять в избранное"
              value={settings.general.quick_actions.favorite}
              onChange={(v) => setQuick("favorite", v)}
            />
          </fieldset>
          )}

          {section === "captcha" && (
          <fieldset className="panel">
            <legend>2Captcha — решение капчи-пазла</legend>
            <Toggle
              label="Решать капчу Ozon автоматически"
              value={settings.captcha.enabled}
              onChange={(v) => setCaptcha("enabled", v)}
            />
            <Field
              label="API-ключ"
              hint="2captcha.com → Настройки → API. Ключ хранится в settings.json и наружу не отдаётся."
            >
              <input
                type="password"
                value={settings.captcha.api_key}
                onChange={(e) => setCaptcha("api_key", e.target.value)}
                placeholder="ключ 2Captcha"
                autoComplete="off"
                spellCheck={false}
              />
            </Field>
            <div className="row3">
              <Field label="Ждать решение, сек" hint="30–600">
                <input
                  type="number"
                  min={30}
                  max={600}
                  value={settings.captcha.solve_timeout_sec}
                  onChange={(e) =>
                    setCaptcha(
                      "solve_timeout_sec",
                      Math.max(30, Math.min(600, Number(e.target.value) || 30)),
                    )
                  }
                />
              </Field>
              <Field label="Интервал опроса, сек" hint="2–30, 2Captcha рекомендует 5">
                <input
                  type="number"
                  min={2}
                  max={30}
                  value={settings.captcha.poll_interval_sec}
                  onChange={(e) =>
                    setCaptcha(
                      "poll_interval_sec",
                      Math.max(2, Math.min(30, Number(e.target.value) || 5)),
                    )
                  }
                />
              </Field>
              <Field label="Попыток на капчу" hint="1–5, каждая попытка платная">
                <input
                  type="number"
                  min={1}
                  max={5}
                  value={settings.captcha.attempts}
                  onChange={(e) =>
                    setCaptcha(
                      "attempts",
                      Math.max(1, Math.min(5, Number(e.target.value) || 1)),
                    )
                  }
                />
              </Field>
            </div>
            <div className="input-row">
              <button
                className="btn"
                type="button"
                onClick={loadCaptcha}
                disabled={captchaBusy || !settings.captcha.api_key.trim()}
              >
                {captchaBusy ? "Проверка…" : "Проверить баланс"}
              </button>
            </div>
            {captchaStatus && (
              <div className="hint-block">
                {captchaStatus.ok
                  ? `2Captcha доступен · баланс ${captchaStatus.balance ?? 0} ${captchaStatus.currency}`
                  : `2Captcha: ${captchaStatus.error ?? "недоступен"}`}
              </div>
            )}
            <div className="hint-block">
              Когда Ozon показывает пазл, приложение снимает фон и фрагмент со страницы
              и отправляет их в 2Captcha методом Drag &amp; Drop. Сервис возвращает центр
              фрагмента, а приложение двигает ползунок, сверяя фактическое положение.
              Работает и при прогреве профилей, и в обычных прогонах. Одна задача стоит
              примерно $0.001. Если решить не удалось, приложение ведёт себя как раньше:
              ждёт оператора или меняет IP по настройке LTESpace.
            </div>
          </fieldset>
          )}

          {section === "browser" && (
          <>
          <fieldset className="panel">
            <legend>Браузер</legend>
            <Field label="Провайдер">
              <select
                value={settings.browser.provider}
                onChange={(e) => setBrowser("provider", e.target.value as Settings["browser"]["provider"])}
              >
                <option value="vanilla">Playwright Chromium (отладка)</option>
                <option value="adspower">AdsPower (Local API)</option>
                <option value="camoufox">Camoufox (Firefox, бесплатный)</option>
                <option value="cdp">Antidetect по CDP (Dolphin/GoLogin/Octo)</option>
              </select>
            </Field>
            {settings.browser.provider === "cdp" && (
              <Field label="CDP endpoint" hint="для провайдера cdp">
                <input value={settings.browser.cdp_endpoint} onChange={(e) => setBrowser("cdp_endpoint", e.target.value)} />
              </Field>
            )}
            {settings.browser.provider === "adspower" && (
              <>
                <Field label="AdsPower Local API" hint="по умолчанию http://127.0.0.1:50325">
                  <input
                    value={settings.browser.adspower_api}
                    onChange={(e) => setBrowser("adspower_api", e.target.value)}
                  />
                </Field>
                <Field
                  label="AdsPower API key"
                  hint="AdsPower → Настройки → API (Local API) → включить и скопировать ключ"
                >
                  <input
                    type="password"
                    value={settings.browser.adspower_key}
                    onChange={(e) => setBrowser("adspower_key", e.target.value)}
                  />
                </Field>
                <div className="row3">
                  <Field label="Группа AdsPower" hint="0 — без группы">
                    <input
                      value={settings.browser.adspower_group}
                      onChange={(e) => setBrowser("adspower_group", e.target.value)}
                    />
                  </Field>
                  <Field label="Префикс имени" hint="отличает профили приложения в AdsPower">
                    <input
                      value={settings.browser.adspower_prefix}
                      onChange={(e) => setBrowser("adspower_prefix", e.target.value)}
                    />
                  </Field>
                </div>
                <div className="input-row">
                  <button className="btn" onClick={checkAdsPower} type="button" disabled={adsBusy}>
                    {adsBusy ? "Проверка…" : "Проверить AdsPower"}
                  </button>
                </div>
                {ads && (
                  <div className="hint-block">
                    {ads.ok
                      ? `AdsPower доступен · профилей в аккаунте ${ads.total ?? "—"} · связано с приложением ${ads.mapped ?? 0}`
                      : (ads.error ?? "AdsPower недоступен")}
                  </div>
                )}
                <div className="hint-block">
                  Каждый профиль приложения = отдельный профиль AdsPower: он создаётся
                  автоматически, получает прокси из пула, а отпечаток (canvas, WebGL, шрифты,
                  TLS) генерирует AdsPower. Показ/скрытие окна недоступно — окном управляет
                  AdsPower.
                </div>
              </>
            )}
            {settings.browser.provider === "camoufox" && (
              <>
              <Field
                label="Папка профилей Camoufox"
                hint="пусто — рядом с профилем приложения (<папка профиля>/camoufox); можно указать другой диск, например D:\\camoufox-profiles"
              >
                <input
                  value={settings.browser.camoufox_dir}
                  placeholder="C:\\Users\\…\\AppData\\Roaming\\pf-automation\\profiles\\…"
                  onChange={(e) => setBrowser("camoufox_dir", e.target.value)}
                />
              </Field>
              <div className="hint-block">
                Camoufox — патченный Firefox с подменой отпечатка в C++ и GeoIP под
                прокси. Бесплатный, без ключа и лимита профилей. Первый запуск скачивает
                движок (~1.3 ГБ). Отпечаток генерируется один раз и хранится в
                папке профиля (<code>camoufox/fingerprint.json</code>), чтобы не меняться
                между запусками. Установка: <code>pip install "camoufox[geoip]"</code>,
                затем <code>python -m camoufox fetch</code>.
              </div>
              </>
            )}
            <Field
              label="Движок браузера"
              hint="auto — установленный Chrome, иначе Chromium (меньше отпечатков)"
            >
              <select
                value={settings.browser.channel}
                onChange={(e) => setBrowser("channel", e.target.value as Settings["browser"]["channel"])}
              >
                <option value="auto">Авто (Chrome, затем Edge)</option>
                <option value="chrome">Google Chrome</option>
                <option value="edge">Microsoft Edge</option>
                <option value="chromium">Chromium из Playwright</option>
              </select>
            </Field>
            <div className="row3">
              <Field label="Локаль">
                <input value={settings.browser.locale} onChange={(e) => setBrowser("locale", e.target.value)} />
              </Field>
              <Field label="Часовой пояс" hint="пусто — по городу прокси, затем системный">
                <input
                  value={settings.browser.timezone}
                  placeholder="системный"
                  onChange={(e) => setBrowser("timezone", e.target.value)}
                />
              </Field>
              <Field
                label="Без окна (headless)"
                hint="окно скрыто, задания выполняются; открыть его можно кликом по превью потока"
              >
                <button
                  type="button"
                  role="switch"
                  aria-checked={settings.browser.headless}
                  className={settings.browser.headless ? "switch on" : "switch"}
                  onClick={() => setBrowser("headless", !settings.browser.headless)}
                  title="Скрывать окно браузера (открывается кликом по превью)"
                >
                  <i />
                </button>
              </Field>
            </div>
            <Field label="Проверочная страница" hint="M2: сюда ходит поток при включённом браузере">
              <input
                value={settings.browser.check_url}
                onChange={(e) => setBrowser("check_url", e.target.value)}
              />
            </Field>
            <div className="input-row">
              <button className="btn" onClick={testBrowser} type="button">
                Проверить браузер
              </button>
              <button className="btn ghost" onClick={auditFingerprints} type="button">
                Аудит отпечатков
              </button>
            </div>
          </fieldset>

          <fieldset className="panel">
            <legend>Проверка через Fingerprint.com</legend>
            <Field
              label="Public API key"
              hint="dashboard.fingerprint.com → API Keys → ключ типа Public. Origin http://127.0.0.1 должен быть разрешён."
            >
              <input
                value={settings.fingerprint.api_key}
                placeholder="например, jXqRyNfRJhhI7li3qodj"
                spellCheck={false}
                onChange={(e) => setFingerprint("api_key", e.target.value)}
              />
            </Field>
            <Field
              label="Профилей за проверку"
              hint="по одному браузеру подряд, как прогрев: 1 профиль ≈ 5–15 с"
            >
              <input
                type="number"
                min={1}
                max={50}
                value={settings.fingerprint.audit_limit}
                onChange={(e) =>
                  setFingerprint("audit_limit", Math.max(1, Math.min(50, Number(e.target.value) || 1)))
                }
              />
            </Field>
            <div className="input-row">
              <button
                className="btn primary"
                onClick={startFpAudit}
                type="button"
                disabled={fpBusy || Boolean(fpAudit?.status.running) || !settings.fingerprint.api_key.trim()}
              >
                {fpAudit?.status.running ? "Проверка идёт…" : "Проверить отпечатки"}
              </button>
              {fpAudit?.status.running && (
                <button className="btn ghost" onClick={stopFpAudit} type="button" disabled={fpBusy}>
                  Остановить
                </button>
              )}
              {fpAudit?.items.length ? (
                <button className="btn ghost" onClick={clearFpAudit} type="button" disabled={fpBusy}>
                  Очистить историю
                </button>
              ) : null}
              <button
                className="btn ghost"
                onClick={attachFpAudit}
                type="button"
                disabled={fpAttachBusy}
                title="Проверить все открытые профили AdsPower (работает и на Free)"
              >
                {fpAttachBusy ? "Подключение…" : "Проверить открытые AdsPower"}
              </button>
            </div>

            <div className="hint-block">
              Кнопка «Проверить открытые AdsPower» не требует Local API: она находит
              у запущенных профилей отладочный порт (SunBrowser пишет его в
              DevToolsActivePort) и проверяет их по очереди через CDP. Работает и на
              Free, но только для профилей, открытых вручную.
            </div>

            <div className="input-row">
              <button className="btn ghost" onClick={loadProxyPlan} type="button" disabled={proxyPlanBusy}>
                {proxyPlanBusy ? "Загрузка…" : "Прокси для профилей (AdsPower)"}
              </button>
            </div>
            {proxyPlan && (
              <div className="table-wrap" style={{ maxHeight: 240 }}>
                <table>
                  <thead>
                    <tr>
                      <th>Профиль</th>
                      <th>Тип</th>
                      <th>Хост</th>
                      <th>Порт</th>
                      <th>Логин</th>
                      <th>Пароль</th>
                      <th />
                    </tr>
                  </thead>
                  <tbody>
                    {proxyPlan.map((item) => (
                      <tr key={item.name}>
                        <td>{item.name}</td>
                        {item.assigned ? (
                          <>
                            <td className="mono">{item.type}</td>
                            <td className="mono">{item.host}</td>
                            <td className="mono">{item.port}</td>
                            <td className="mono">{item.user || "—"}</td>
                            <td className="mono">{item.password || "—"}</td>
                            <td>
                              <button
                                className="btn ghost"
                                type="button"
                                onClick={() => copyText(item.line ?? "")}
                              >
                                Копировать
                              </button>
                            </td>
                          </>
                        ) : (
                          <td colSpan={6} className="mono">
                            прокси не закреплён
                          </td>
                        )}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            <div className="hint-block">
              На Free-тарифе Local API закрыт, поэтому прокси в AdsPower задаётся
              вручную — но один раз на профиль: адрес LTESpace при ротации IP не
              меняется. Скопируй строку «хост:порт:логин:пароль» и вставь в карточку
              профиля AdsPower (Прокси). На платном тарифе этот шаг не нужен:
              приложение создаёт профиль сразу с прокси из пула.
            </div>

            {fpAudit?.status.running && (
              <div className="hint-block">
                Проверка: {fpAudit.status.done} из {fpAudit.status.total}
                {fpAudit.status.failed ? ` · ошибок ${fpAudit.status.failed}` : ""}
                {fpAudit.status.current ? ` · сейчас ${fpAudit.status.current}` : ""}
              </div>
            )}

            {fpAudit && fpAudit.summary.checked > 0 && (
              <>
                <div className="hint-block">
                  Проверено {fpAudit.summary.checked} · уникальных visitorId{" "}
                  {fpAudit.summary.unique_visitors} · связанных групп{" "}
                  {fpAudit.summary.linked_groups.length}
                  {fpAudit.summary.low_confidence.length
                    ? ` · низкая уверенность у ${fpAudit.summary.low_confidence.length}`
                    : ""}
                  {fpAudit.summary.unstable.length
                    ? ` · visitorId менялся у ${fpAudit.summary.unstable.length}`
                    : ""}
                </div>
                {fpAudit.summary.linked_groups.length > 0 && (
                  <div className="hint-block">
                    Один visitorId у профилей:{" "}
                    {fpAudit.summary.linked_groups
                      .map((group) => group.profiles.join(" = "))
                      .join("; ")}{" "}
                    — Fingerprint считает их одним устройством. Vanilla-подмена не меняет
                    WebGL-параметры, набор шрифтов и TLS — это общие сигналы одной машины.
                    Для полной изоляции нужен cdp-провайдер (Dolphin/AdsPower/GoLogin/Octo)
                    с отдельным профилем на каждый аккаунт.
                  </div>
                )}
                <div className="table-wrap" style={{ maxHeight: 260 }}>
                  <table>
                    <thead>
                      <tr>
                        <th>Профиль</th>
                        <th>visitorId</th>
                        <th>Уверенность</th>
                        <th>IP</th>
                        <th>Браузер</th>
                        <th>Флаги</th>
                      </tr>
                    </thead>
                    <tbody>
                      {fpAudit.items.map((item) => (
                        <tr key={item.profile}>
                          <td>
                            {item.label}
                            {item.runs > 1 ? (
                              <span className="err-text">×{item.runs}</span>
                            ) : null}
                          </td>
                          <td className="mono" title={item.visitor_id}>
                            {item.visitor_id ? `${item.visitor_id.slice(0, 12)}…` : "—"}
                          </td>
                          <td className="mono">
                            {item.confidence == null ? "—" : item.confidence.toFixed(2)}
                          </td>
                          <td className="mono">{item.ip ?? "—"}</td>
                          <td className="mono">{item.browser ?? "—"}</td>
                          <td>
                            {item.attach && <span className="tag">AdsPower</span>}{" "}
                            {item.duplicate && <span className="tag err">связан</span>}{" "}
                            {item.incognito && <span className="tag err">incognito</span>}{" "}
                            {item.headless && <span className="tag err">headless</span>}{" "}
                            {!item.stable && <span className="tag err">ID менялся</span>}{" "}
                            {!item.duplicate &&
                              !item.incognito &&
                              !item.headless &&
                              item.stable && <span className="tag ok">ок</span>}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </>
            )}

            <div className="hint-block">
              Fingerprint — независимый детектор: он не подменяет отпечаток, а проверяет,
              склеиваются ли профили в один visitorId. Повторная проверка того же профиля
              должна давать тот же ID; совпадение ID у разных профилей — признак утечки
              canvas/WebGL/шрифтов или общего прокси.
            </div>
          </fieldset>
          </>
          )}
        </div>
      ) : (
        <div className="grid">
          <fieldset className="panel">
            <legend>Вероятности действий, %</legend>
            <Percent
              label="Использовать готовый профиль"
              hint="100% — всегда прогретый профиль; 0% — всегда новый"
              value={settings.view.profile_use_pct}
              onChange={(v) => setView("profile_use_pct", v)}
            />
            <Percent label="Лайк товара" value={settings.view.like_pct} onChange={(v) => setView("like_pct", v)} />
            <Percent
              label="Добавление в корзину"
              value={settings.view.cart_pct}
              onChange={(v) => setView("cart_pct", v)}
            />
            <Percent
              label="«Предложения других продавцов»"
              value={settings.view.other_sellers_pct}
              onChange={(v) => setView("other_sellers_pct", v)}
            />
            <Percent
              label="«Смотрите также»"
              value={settings.view.see_also_pct}
              onChange={(v) => setView("see_also_pct", v)}
            />
            <Percent
              label="Добавить в сравнение"
              value={settings.view.compare_pct}
              onChange={(v) => setView("compare_pct", v)}
            />
          </fieldset>

          <fieldset className="panel">
            <legend>Глубина и тайминги</legend>
            <Field label="Максимум страниц поиска">
              <input
                type="number"
                min={1}
                max={50}
                value={settings.view.max_search_pages}
                onChange={(e) => setView("max_search_pages", Number(e.target.value))}
              />
            </Field>

            <Toggle
              label="Догружать глубокие позиции через API"
              value={settings.view.deep_position_api}
              onChange={(v) => setView("deep_position_api", v)}
            />
            <div className="hint-block">
              После первых экранов прокрутки бот догружает выдачу тем же запросом,
              который использует бесконечный скролл Ozon. Выключено — только
              обычная прокрутка: позиции глубже ~150 останутся неизвестными.
            </div>

            <Toggle
              label="Карточка по прямой ссылке, если товара нет в выдаче"
              value={settings.view.direct_card_on_missing}
              onChange={(v) => setView("direct_card_on_missing", v)}
            />
            <div className="hint-block">
              Ozon может не показывать товар в поиске из-за региона или лимита
              выдачи. С включённой опцией прогон откроет карточку из задания и
              выполнит лайк/корзину, но позиция останется неизвестной.
            </div>

            <Range
              label="Время на карточке товара, сек"
              value={settings.view.card_time_sec}
              onChange={(v) => setView("card_time_sec", v)}
            />
            <Range
              label="Время в отзывах, сек"
              value={settings.view.reviews_time_sec}
              onChange={(v) => setView("reviews_time_sec", v)}
            />

            <div className="hint-block">
              Сценарий M0 использует ускоренные тайминги, чтобы проверять очередь и отчётность. Реальные
              значения подключаются вместе с браузерным слоем (M2) и не хардкодятся в коде.
            </div>
          </fieldset>
        </div>
      )}
    </div>
  );
}

function Field({ label, hint, children }: { label: string; hint?: string; children: ReactNode }) {
  return (
    <label className="field">
      <span className="field-label">{label}</span>
      {children}
      {hint && <span className="field-hint">{hint}</span>}
    </label>
  );
}

function Percent({ label, hint, value, onChange }: { label: string; hint?: string; value: number; onChange: (v: number) => void }) {
  return (
    <div className="percent-row">
      <div>
        <div className="field-label">{label}</div>
        {hint && <div className="field-hint">{hint}</div>}
      </div>
      <div className="percent-controls">
        <input type="range" min={0} max={100} value={value} onChange={(e) => onChange(Number(e.target.value))} />
        <input
          className="percent-input"
          type="number"
          min={0}
          max={100}
          value={value}
          onChange={(e) => onChange(Math.max(0, Math.min(100, Number(e.target.value))))}
        />
        <span className="pct">%</span>
      </div>
    </div>
  );
}

function Range({ label, value, onChange }: { label: string; value: [number, number]; onChange: (v: [number, number]) => void }) {
  return (
    <div className="field">
      <span className="field-label">{label}</span>
      <div className="range-row">
        <input
          type="number"
          min={1}
          value={value[0]}
          onChange={(e) => onChange([Number(e.target.value), value[1]])}
        />
        <span className="muted">—</span>
        <input
          type="number"
          min={1}
          value={value[1]}
          onChange={(e) => onChange([value[0], Number(e.target.value)])}
        />
      </div>
    </div>
  );
}

function Toggle({ label, value, onChange }: { label: string; value: boolean; onChange: (v: boolean) => void }) {
  return (
    <div className="toggle-row">
      <span>{label}</span>
      <button
        type="button"
        role="switch"
        aria-checked={value}
        className={value ? "switch on" : "switch"}
        onClick={() => onChange(!value)}
      >
        <i />
      </button>
    </div>
  );
}
