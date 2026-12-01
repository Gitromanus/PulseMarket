import { useEffect, useMemo, useRef, useState } from "react";
import type { ApiClient } from "../api";
import type { LogEvent, Stats, ThreadState } from "../types";
import { Modal, ReportPanel, SchedulerPanel } from "../components/Dialogs";

type LogKind = "info" | "success" | "warn" | "error";

const LOG_KINDS: { key: LogKind; label: string }[] = [
  { key: "info", label: "Информационные" },
  { key: "success", label: "Успешные" },
  { key: "warn", label: "Важные" },
  { key: "error", label: "Ошибки" },
];

const LOG_FILTERS_KEY = "pulsemarket.log.filters";
const DEFAULT_LOG_FILTERS: Record<LogKind, boolean> = {
  info: true,
  success: true,
  warn: true,
  error: true,
};

function loadLogFilters(): Record<LogKind, boolean> {
  try {
    const raw = localStorage.getItem(LOG_FILTERS_KEY);
    if (!raw) return { ...DEFAULT_LOG_FILTERS };
    const parsed = JSON.parse(raw) as Partial<Record<LogKind, boolean>>;
    return {
      info: parsed.info ?? true,
      success: parsed.success ?? true,
      warn: parsed.warn ?? true,
      error: parsed.error ?? true,
    };
  } catch {
    return { ...DEFAULT_LOG_FILTERS };
  }
}

type Props = {
  api: ApiClient;
  stats: Stats | null;
  threads: ThreadState[];
  logs: LogEvent[];
  running: boolean;
  onStart: () => void;
  onStop: () => void;
  onOpenTasks: () => void;
  onNotice: (text: string) => void;
  onToggleBrowser: (thread: ThreadState) => void;
  onShowBrowser: (thread: ThreadState) => void;
  onClearLogs: () => void;
};

export default function WorkerPage(props: Props) {
  const { stats, threads, logs, running } = props;
  const [dialog, setDialog] = useState<"scheduler" | "report" | null>(null);
  const [clock, setClock] = useState(Date.now());
  const [logFilters, setLogFilters] = useState<Record<LogKind, boolean>>(loadLogFilters);

  const logCounts = useMemo<Record<LogKind, number>>(() => {
    const counts: Record<LogKind, number> = { info: 0, success: 0, warn: 0, error: 0 };
    for (const entry of logs) counts[logKind(entry.level)] += 1;
    return counts;
  }, [logs]);

  useEffect(() => {
    try {
      localStorage.setItem(LOG_FILTERS_KEY, JSON.stringify(logFilters));
    } catch {
      // Приватный режим или запрет хранилища — фильтры просто не переживут перезапуск.
    }
  }, [logFilters]);

  useEffect(() => {
    if (!running) return;
    const timer = window.setInterval(() => setClock(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [running, stats?.run_started_at]);

  const startedAt = stats?.run_started_at ? Date.parse(stats.run_started_at) : NaN;
  const elapsed =
    running && Number.isFinite(startedAt)
      ? Math.max(0, (clock - startedAt) / 1000)
      : (stats?.run_elapsed_sec ?? 0);

  return (
    <div className="worker">
      <div className="toolbar">
        <button
          className={`${running ? "btn danger" : "btn primary"} run-btn`}
          onClick={running ? props.onStop : props.onStart}
          disabled={stats?.run_state === "stopping"}
          title={running ? "Остановить прогон" : "Запустить прогон"}
        >
          <span>
            {stats?.run_state === "stopping"
              ? "Останавливаем…"
              : running
                ? "■ Остановить"
                : "▶ Старт"}
          </span>
          {(running || elapsed > 0) && (
            <span className="run-btn-time" title="Время с начала прогона">
              {formatDuration(elapsed)}
            </span>
          )}
        </button>
        <button className="btn ghost" onClick={props.onOpenTasks}>
          Очередь: {stats?.pending ?? 0}
        </button>
        <div className="spacer" />
        <button id="btn-scheduler" className="btn" onClick={() => setDialog("scheduler")}>
          Планировщик
        </button>
        <button id="btn-report" className="btn" onClick={() => setDialog("report")}>
          Отчёт о ресурсах
        </button>
      </div>

      <section className="panel">
        <div className="panel-head">
          <h3>Потоки</h3>
          <span className="muted">{threads.length ? `${threads.length} шт.` : "не запущены"}</span>
        </div>
        {threads.length === 0 ? (
          <div className="empty">
            Нажмите «Старт», чтобы поднять потоки. Если очередь пуста — добавьте задания
            на вкладке «Задания».
          </div>
        ) : (
          <div className="threads">
            {threads.map((thread) => (
              <div className="thread-card" key={thread.id}>
                <div className="thread-head">
                  <span className="thread-title">Поток №{thread.id}</span>
                  <span className={`dot dot-${thread.status}`} />
                </div>
                <div className="thread-main">
                  <div className="thread-body">
                    {thread.task_id && thread.run_no ? (
                      <div className="thread-row">
                        <span>Прогон</span>
                        <b>
                          {thread.run_no} / {thread.run_target ?? "?"}
                        </b>
                      </div>
                    ) : null}
                    <div className="thread-row">
                      <span>Запрос</span>
                      <b title={thread.query ?? thread.sku ?? ""}>
                        {thread.query || thread.sku || "—"}
                      </b>
                    </div>
                    {thread.profile && (
                      <div className="thread-row">
                        <span>Профиль</span>
                        <b title={thread.profile}>{thread.profile}</b>
                      </div>
                    )}
                    {thread.proxy_ip && (
                      <div className="thread-row">
                        <span>Внешний IP</span>
                        <b title={thread.proxy_ip}>{thread.proxy_ip}</b>
                      </div>
                    )}
                  </div>
                  <BrowserPreview
                    api={props.api}
                    thread={thread}
                    onOpen={props.onShowBrowser}
                    onHide={props.onToggleBrowser}
                  />
                </div>
              </div>
            ))}
          </div>
        )}
      </section>

      <div className="subtabs log-head">
        <span className="subtab active">
          Лог <span className="count">{logs.length}</span>
        </span>
        <div className="log-filters">
          {LOG_KINDS.map((kind) => (
            <button
              key={kind.key}
              type="button"
              className={`log-filter ${kind.key} ${logFilters[kind.key] ? "on" : "off"}`}
              onClick={() =>
                setLogFilters((prev) => ({ ...prev, [kind.key]: !prev[kind.key] }))
              }
              title={`Показать/скрыть: ${kind.label}`}
            >
              <span className="log-filter-dot" />
              {kind.label}
              <span className="count">{logCounts[kind.key]}</span>
            </button>
          ))}
          <button
            type="button"
            className="btn small ghost"
            onClick={() =>
              setLogFilters({ info: true, success: true, warn: true, error: true })
            }
          >
            Все
          </button>
        </div>
        <button
          className="btn small ghost"
          style={{ marginLeft: "auto" }}
          onClick={props.onClearLogs}
          disabled={logs.length === 0}
          title="Очистить историю логов (журнал ядра тоже)"
        >
          Очистить логи
        </button>
      </div>

      <LogView logs={logs} enabled={logFilters} />

      {dialog && (
        <Modal
          title={dialog === "scheduler" ? "Планировщик" : "Отчёт о ресурсах"}
          onClose={() => setDialog(null)}
        >
          {dialog === "scheduler" ? (
            <SchedulerPanel api={props.api} onNotice={props.onNotice} />
          ) : (
            <ReportPanel api={props.api} onNotice={props.onNotice} />
          )}
        </Modal>
      )}
    </div>
  );
}

function BrowserPreview({
  api,
  thread,
  onOpen,
  onHide,
}: {
  api: ApiClient;
  thread: ThreadState;
  onOpen: (thread: ThreadState) => void;
  onHide: (thread: ThreadState) => void;
}) {
  const [tick, setTick] = useState(0);
  const [failed, setFailed] = useState(false);
  // Окно может быть скрыто (kiosk/headless), но браузер и поток работают:
  // превью доступно через снимок страницы, даже когда hwnd нет.
  const active = thread.status === "running" || Boolean(thread.hwnd);
  // Скриншот заставляет Chrome перерисовываться, поэтому снимаем кадр только
  // когда окно спрятано. Открытое окно оператор и так видит.
  const polling = active && !thread.browser_visible;

  useEffect(() => {
    setFailed(false);
  }, [tick]);

  useEffect(() => {
    if (!polling) return;
    // 700 мс: курсор в превью успевает «двигаться», а не прыгать раз в 2.5 с.
    const timer = window.setInterval(() => setTick((value) => value + 1), 700);
    return () => window.clearInterval(timer);
  }, [polling]);

  if (!active) {
    return <div className="browser-preview browser-preview-empty">Браузер не запущен</div>;
  }

  if (thread.browser_visible) {
    return (
      <div
        className="browser-preview"
        onClick={() => onOpen(thread)}
        title="Показать браузер на переднем плане"
      >
        <div className="browser-preview-empty">Браузер открыт</div>
        <div className="browser-preview-bar">
          <span>Показать на переднем плане</span>
          <button
            className="preview-hide"
            onClick={(event) => {
              event.stopPropagation();
              onHide(thread);
            }}
          >
            Скрыть
          </button>
        </div>
      </div>
    );
  }

  return (
    <div
      className="browser-preview"
      onClick={() => onOpen(thread)}
      title="Открыть полноценный браузер"
    >
      {failed ? (
        <div className="browser-preview-empty">Ожидание браузера…</div>
      ) : (
        <img
          src={api.previewUrl(thread.id, tick)}
          alt={`Поток ${thread.id}`}
          draggable={false}
          onError={() => setFailed(true)}
        />
      )}
      <div className="browser-preview-bar">
        <span>Открыть браузер</span>
        {thread.browser_visible && (
          <button
            className="preview-hide"
            onClick={(event) => {
              event.stopPropagation();
              onHide(thread);
            }}
          >
            Скрыть
          </button>
        )}
      </div>
    </div>
  );
}

function formatDuration(value: number): string {
  const total = Math.max(0, Math.floor(value));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const seconds = total % 60;
  const mm = String(minutes).padStart(2, "0");
  const ss = String(seconds).padStart(2, "0");
  return hours > 0 ? `${hours}:${mm}:${ss}` : `${mm}:${ss}`;
}

const LOG_ROW = 18;

function logKind(level: string): LogKind {
  return level === "success" || level === "warn" || level === "error" ? level : "info";
}

function LogView({
  logs,
  enabled,
}: {
  logs: LogEvent[];
  enabled: Record<LogKind, boolean>;
}) {
  const boxRef = useRef<HTMLDivElement>(null);
  const [stick, setStick] = useState(true);
  const [scrollTop, setScrollTop] = useState(0);
  const [height, setHeight] = useState(320);

  const visible = logs.filter((entry) => enabled[logKind(entry.level)]);

  useEffect(() => {
    const element = boxRef.current;
    if (!element) return;
    const observer = new ResizeObserver(() => setHeight(element.clientHeight));
    observer.observe(element);
    setHeight(element.clientHeight);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    if (stick && boxRef.current) boxRef.current.scrollTop = boxRef.current.scrollHeight;
  }, [logs, stick, enabled]);

  // Окно рендера: в DOM живут только строки в видимой области + запас,
  // поэтому лог на 10k записей не тормозит.
  const start = Math.max(0, Math.floor(scrollTop / LOG_ROW) - 12);
  const end = Math.min(visible.length, start + Math.ceil(height / LOG_ROW) + 24);

  return (
    <div
      className="log"
      ref={boxRef}
      onScroll={(event) => {
        const element = event.currentTarget;
        setScrollTop(element.scrollTop);
        setStick(element.scrollHeight - element.scrollTop - element.clientHeight < 40);
      }}
    >
      {visible.length === 0 && (
        <div className="empty">
          {logs.length === 0 ? "Лог пуст" : "Нет записей выбранных типов"}
        </div>
      )}
      <div style={{ height: visible.length * LOG_ROW, position: "relative" }}>
        <div style={{ position: "absolute", top: start * LOG_ROW, left: 0, right: 0 }}>
          {visible.slice(start, end).map((entry, index) => (
            <div
              className={`log-row level-${entry.level}`}
              key={start + index}
              title={entry.msg}
              style={{ height: LOG_ROW }}
            >
              <span className="log-ts">[{entry.ts}]</span>
              <span className="log-thread">{entry.thread ? `Поток №${entry.thread}` : "Ядро"} :</span>
              <span className="log-msg">{entry.msg}</span>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
}
