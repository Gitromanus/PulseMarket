import { Fragment, useEffect, useState, type ReactNode } from "react";
import type { ApiClient } from "../api";
import type { LtespaceStatus, Settings } from "../types";

type ProfileRow = {
  name: string;
  new: boolean;
  runs: number;
};
type ProfileStats = {
  active: number;
  new: number;
  busy: number;
  items?: ProfileRow[];
};
type ProfileRun = {
  id: number;
  result: string;
  position: number | null;
  sku: string | null;
  query: string | null;
  started_at: string | null;
  finished_at: string | null;
  error_msg: string | null;
};

type CaptchaState = {
  ok: boolean;
  enabled: boolean;
  balance: number | null;
  currency: string;
  error: string | null;
};

type CamoufoxState = {
  installed: boolean;
  running: boolean;
  step: string | null;
  error: string | null;
};

type Props = {
  api: ApiClient;
  settings: Settings;
  onChange: (next: Settings) => void;
  onNotice: (text: string) => void;
};

const LTESPACE_REFERRAL = "https://ltespace.com/reviewer";
const CAPTCHA_REFERRAL = "https://2captcha.com/auth/register/?from=28654194";

const openExternal = (url: string) => {
  if (window.pf?.openExternal) {
    void window.pf.openExternal(url);
  } else {
    window.open(url, "_blank", "noopener,noreferrer");
  }
};

export default function SettingsPage({ api, settings, onChange, onNotice }: Props) {
  const [section, setSection] = useState<
    "general" | "proxies" | "profiles" | "browser" | "captcha" | "view"
  >("general");
  const [busy, setBusy] = useState(false);
  const [profileStats, setProfileStats] = useState<ProfileStats | null>(null);
  const [genCount, setGenCount] = useState(20);
  const [genBusy, setGenBusy] = useState(false);
  const [expanded, setExpanded] = useState<string | null>(null);
  const [profileRuns, setProfileRuns] = useState<Record<string, ProfileRun[]>>({});
  const [ltStatus, setLtStatus] = useState<LtespaceStatus | null>(null);
  const [ltBusy, setLtBusy] = useState(false);
  const [captchaStatus, setCaptchaStatus] = useState<CaptchaState | null>(null);
  const [captchaBusy, setCaptchaBusy] = useState(false);
  const [camoufox, setCamoufox] = useState<CamoufoxState | null>(null);
  const [camoufoxBusy, setCamoufoxBusy] = useState(false);

  const loadProfileStats = async () => {
    try {
      setProfileStats(await api.get<ProfileStats>("/api/browser/profiles"));
    } catch {
      /* счётчик не критичен для работы настроек */
    }
  };

  const loadCamoufox = async () => {
    try {
      setCamoufox(await api.get<CamoufoxState>("/api/browser/camoufox"));
    } catch {
      /* статус движка не критичен */
    }
  };

  useEffect(() => {
    void loadProfileStats();
    void loadCamoufox();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [api]);

  useEffect(() => {
    // Остался один рабочий провайдер — Camoufox.
    if (settings.browser.provider !== "camoufox") {
      onChange({
        ...settings,
        browser: { ...settings.browser, provider: "camoufox" },
      });
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (!camoufox?.running) return;
    let alive = true;
    const timer = window.setInterval(async () => {
      try {
        const next = await api.get<CamoufoxState>("/api/browser/camoufox");
        if (!alive) return;
        setCamoufox(next);
        if (!next.running) {
          if (next.error) onNotice(`Camoufox: ${next.error}`);
          else onNotice("Camoufox установлен");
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
  }, [camoufox?.running, api]);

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
  const setQuick = <K extends keyof Settings["general"]["quick_actions"]>(
    key: K,
    value: Settings["general"]["quick_actions"][K],
  ) => setGeneral("quick_actions", { ...settings.general.quick_actions, [key]: value });

  const generateProfiles = async () => {
    const count = Math.max(1, Math.min(500, Number(genCount) || 0));
    setGenBusy(true);
    try {
      const result = await api.post<{
        ok: boolean;
        error?: string;
        created?: number;
        names?: string[];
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
      setExpanded(null);
      await loadProfileStats();
    } catch (error) {
      onNotice(String(error).replace("Error: ", ""));
    }
  };

  const toggleRuns = async (name: string) => {
    if (expanded === name) {
      setExpanded(null);
      return;
    }
    setExpanded(name);
    if (profileRuns[name]) return;
    try {
      const result = await api.get<{ items: ProfileRun[] }>(
        `/api/browser/profiles/${encodeURIComponent(name)}/runs`,
      );
      setProfileRuns((prev) => ({ ...prev, [name]: result.items }));
    } catch (error) {
      onNotice(String(error).replace("Error: ", ""));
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
        file?: string;
      }>("/api/ltespace/sync");
      if (!result.ok) {
        onNotice(result.error ?? "Не удалось синхронизировать прокси LTESpace");
        return;
      }
      onNotice(
        `LTESpace: ${result.written ?? 0} прокси в пуле, пропущено ${result.skipped ?? 0}`,
      );
      if (result.file && settings.general.proxies_file !== result.file) {
        onChange({
          ...settings,
          general: { ...settings.general, proxies_file: result.file },
        });
      }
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
              (result.new_ip ? `: ${result.old_ip ?? "?"} → ${result.new_ip}` : "")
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

  const testBrowser = async () => {
    onNotice("Запускаем браузер…");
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

  const pickProfilesFolder = async () => {
    const selected = await window.pf?.pickFolder(settings.general.dir_active);
    if (selected) setGeneral("dir_active", selected);
  };

  const installCamoufox = async () => {    setCamoufoxBusy(true);
    try {
      const result = await api.post<{ ok: boolean; error?: string; installed?: boolean }>(
        "/api/browser/camoufox/install",
      );
      if (!result.ok) {
        onNotice(result.error ?? "Не удалось запустить установку Camoufox");
        return;
      }
      onNotice("Установка Camoufox запущена");
      await loadCamoufox();
    } catch (error) {
      onNotice(String(error).replace("Error: ", ""));
    } finally {
      setCamoufoxBusy(false);
    }
  };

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
            <legend>Прокси LTESpace</legend>
            <div className="input-row">
              <button className="btn" type="button" onClick={() => openExternal(LTESPACE_REFERRAL)}>
                Регистрация в LTESpace
              </button>
            </div>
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
                      {row.operator ?? "—"} · {row.city ?? "—"} · до {row.expire ?? "—"}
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
              Прокси LTESpace попадают в файл пула автоматически, а потоки берут их по кругу.
              Закреплять прокси за профилями вручную не нужно — приложение раздаёт адреса само.
            </span>
          </fieldset>
          )}

          {section === "profiles" && (
          <fieldset className="panel">
            <legend>Профили</legend>
            <Field label="Активные профили">
              <div className="input-row">
                <input value={settings.general.dir_active} onChange={(e) => setGeneral("dir_active", e.target.value)} />
                <button className="btn" type="button" onClick={pickProfilesFolder}>
                  Выбрать папку
                </button>
              </div>
            </Field>

            <div className="field">
              <span className="field-label">Сейчас в «Активных»</span>
              <div className="hint-block">
                {profileStats
                  ? `${profileStats.active} профилей · занято ${profileStats.busy}`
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
                созданием сохраните путь выше.
              </span>
            </div>
            <div className="field">
              <span className="field-label">Список профилей</span>
              <div className="table-wrap" style={{ maxHeight: 340 }}>
                <table>
                  <thead>
                    <tr>
                      <th>Профиль</th>
                      <th>Прогонов</th>
                      <th />
                    </tr>
                  </thead>
                  <tbody>
                    {profileRows.map((row) => (
                      <Fragment key={row.name}>
                        <tr>
                          <td>{row.name}</td>
                          <td>
                            <button
                              className="btn small"
                              type="button"
                              onClick={() => void toggleRuns(row.name)}
                              title="Показать историю прогонов профиля"
                            >
                              {row.runs}
                            </button>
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
                        {expanded === row.name && (
                          <tr>
                            <td colSpan={3}>
                              <div className="table-wrap" style={{ maxHeight: 220 }}>
                                <table>
                                  <thead>
                                    <tr>
                                      <th>Когда</th>
                                      <th>Результат</th>
                                      <th>SKU</th>
                                      <th>Запрос</th>
                                      <th>Позиция</th>
                                      <th>Ошибка</th>
                                    </tr>
                                  </thead>
                                  <tbody>
                                    {(profileRuns[row.name] ?? []).map((run) => (
                                      <tr key={run.id}>
                                        <td>{run.started_at ?? "—"}</td>
                                        <td>{run.result === "ok" ? "ок" : "ошибка"}</td>
                                        <td>{run.sku ?? "—"}</td>
                                        <td>{run.query ?? "—"}</td>
                                        <td>{run.position ?? "—"}</td>
                                        <td>{run.error_msg ?? "—"}</td>
                                      </tr>
                                    ))}
                                    {!(profileRuns[row.name] ?? []).length && (
                                      <tr>
                                        <td colSpan={6} className="muted">
                                          Прогонов пока нет
                                        </td>
                                      </tr>
                                    )}
                                  </tbody>
                                </table>
                              </div>
                            </td>
                          </tr>
                        )}
                      </Fragment>
                    ))}
                    {!profileRows.length && (
                      <tr>
                        <td colSpan={3} className="muted">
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
            <div className="input-row">
              <button className="btn" type="button" onClick={() => openExternal(CAPTCHA_REFERRAL)}>
                Регистрация в 2Captcha
              </button>
            </div>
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
              Одна задача стоит примерно $0.001. Если решить не удалось, приложение
              меняет IP по настройке LTESpace или останавливает прогон.
            </div>
          </fieldset>
          )}

          {section === "browser" && (
          <fieldset className="panel">
            <legend>Браузер · Camoufox</legend>
            <div className="hint-block">
              Используется только Camoufox — остальные провайдеры отключены.
            </div>
            {settings.browser.provider === "camoufox" && (
              <div className="hint-block">
                {camoufox?.installed ? (
                  "Camoufox установлен."
                ) : camoufox?.running ? (
                  `Установка Camoufox: ${camoufox.step ?? "идёт"}…`
                ) : (
                  <>
                    Camoufox не установлен.{" "}
                    <button
                      className="btn"
                      type="button"
                      onClick={installCamoufox}
                      disabled={camoufoxBusy}
                    >
                      Установить Camoufox
                    </button>
                  </>
                )}
                {camoufox?.error ? <div className="err-text">{camoufox.error}</div> : null}
                <div>
                  Camoufox — патченный Firefox с подменой отпечатка в C++ и GeoIP под
                  прокси. Профили создаются в папке активных профилей, отдельная папка
                  не нужна.
                </div>
              </div>
            )}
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
            <Field label="Проверочная страница" hint="сюда ходит поток при включённом браузере">
              <input
                value={settings.browser.check_url}
                onChange={(e) => setBrowser("check_url", e.target.value)}
              />
            </Field>
            <div className="input-row">
              <button className="btn" onClick={testBrowser} type="button">
                Проверить браузер
              </button>
            </div>
          </fieldset>
          )}
        </div>
      ) : (
        <div className="grid">
          <fieldset className="panel">
            <legend>Вероятности действий, %</legend>
            <Percent
              label="Использовать готовый профиль"
              hint="100% — всегда профиль из активных; 0% — временный"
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
