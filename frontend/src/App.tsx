import { useCallback, useEffect, useRef, useState } from "react";
import {
  ArrowDown,
  ArrowUp,
  ArrowUpRight,
  Check,
  ChevronRight,
  CircleAlert,
  FolderOpen,
  GitBranch,
  Layers,
  LoaderCircle,
  Menu,
  MessageSquare,
  PanelRight,
  Plus,
  Settings2,
  Sparkles,
  Square,
  Terminal,
  Trash2,
  Workflow,
  X,
  Zap,
} from "lucide-react";
import { applyEvent, request } from "./api";
import { ExecutionPanel, Markdown, ToolCard } from "./components";
import type { Health, Mode, RunEvent, Session, SessionSummary } from "./types";
import { isActive, statusLabels, verificationLabels } from "./types";

const suggestions = [
  {
    icon: FolderOpen,
    title: "了解工作目录",
    subtitle: "查看文件，梳理目录结构",
    mode: "react" as Mode,
    prompt: "请查看当前工作目录，列出文件并简要介绍目录结构。",
  },
  {
    icon: Workflow,
    title: "把目标变成步骤",
    subtitle: "制定计划，逐步完成任务",
    mode: "planning" as Mode,
    prompt:
      "请在工作目录创建一个带 README 的 Python 入门示例，编写一个简单程序，运行它并总结结果。",
  },
  {
    icon: Terminal,
    title: "检查运行环境",
    subtitle: "确认可用的开发工具",
    mode: "react" as Mode,
    prompt: "请检查当前工作环境中 Python、Node.js 和 Git 的版本，并汇总结果。",
  },
];

export default function App() {
  const [health, setHealth] = useState<Health | null>(null);
  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [session, setSession] = useState<Session | null>(null);
  const [mode, setMode] = useState<Mode>("react");
  const [draft, setDraft] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [sending, setSending] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [detailsOpen, setDetailsOpen] = useState(false);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [reconnecting, setReconnecting] = useState(false);
  const [detailRunId, setDetailRunId] = useState<string | null>(null);
  const selectedId = useRef<string | null>(null);
  const deletedIds = useRef(new Set<string>());
  const endRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const activeRun = session?.runs.find(isActive);
  const displayedRun =
    session?.runs.find((run) => run.id === detailRunId) ?? session?.runs.at(-1);

  const refreshSessions = useCallback(async () => {
    const list = await request<SessionSummary[]>("/sessions");
    const visible = list.filter((item) => !deletedIds.current.has(item.id));
    setSessions(visible);
    return visible;
  }, []);

  const openSession = useCallback(async (id: string) => {
    if (deletedIds.current.has(id)) return;
    selectedId.current = id;
    localStorage.setItem("agent.session", id);
    setError("");
    setLoading(true);
    setSidebarOpen(false);
    try {
      const next = await request<Session>(`/sessions/${id}`);
      if (selectedId.current === id) {
        setSession(next);
        setDetailRunId(null);
        setMode(next.runs.at(-1)?.mode ?? "react");
      }
    } catch (cause) {
      if (selectedId.current === id) {
        setSession(null);
        setError((cause as Error).message);
      }
    } finally {
      if (selectedId.current === id) setLoading(false);
    }
  }, []);

  useEffect(() => {
    let disposed = false;
    async function init() {
      try {
        const [state, list] = await Promise.all([
          request<Health>("/health"),
          refreshSessions(),
        ]);
        if (disposed) return;
        setHealth(state);
        const last = localStorage.getItem("agent.session");
        if (last && list.some((item) => item.id === last))
          await openSession(last);
      } catch (cause) {
        if (!disposed) setError((cause as Error).message);
      } finally {
        if (!disposed) setLoading(false);
      }
    }
    void init();
    return () => {
      disposed = true;
    };
  }, [openSession, refreshSessions]);

  const activeRunId = activeRun?.id;
  const sessionId = session?.id;
  useEffect(() => {
    if (!activeRunId || !sessionId) {
      setReconnecting(false);
      return;
    }
    const lastSeq = activeRun?.events.at(-1)?.seq ?? 0;
    const source = new EventSource(
      `/runs/${activeRunId}/events?after=${lastSeq}`,
    );
    source.onopen = () => setReconnecting(false);
    source.onerror = () => setReconnecting(true);
    source.onmessage = (event: MessageEvent<string>) => {
      const update = JSON.parse(event.data) as RunEvent;
      setSession((previous) =>
        previous?.id === sessionId
          ? applyEvent(previous, activeRunId, update)
          : previous,
      );
      if (update.type === "run_finished") {
        source.close();
        setReconnecting(false);
        void request<Session>(`/sessions/${sessionId}`)
          .then((next) => {
            if (selectedId.current === sessionId) setSession(next);
          })
          .catch((cause) => {
            if (!deletedIds.current.has(sessionId)) setError(cause.message);
          });
        void refreshSessions().catch((cause) => setError(cause.message));
      }
    };
    return () => source.close();
    // Subscribe once per run. EventSource handles replay with Last-Event-ID.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeRunId, sessionId, refreshSessions]);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [session?.messages.length]);

  useEffect(() => {
    const escape = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        setSettingsOpen(false);
        setSidebarOpen(false);
        setDetailsOpen(false);
      }
    };
    window.addEventListener("keydown", escape);
    return () => window.removeEventListener("keydown", escape);
  }, []);

  async function newSession() {
    if (sending || deletingId) return;
    try {
      const created = await request<Session>("/sessions", { method: "POST" });
      await refreshSessions();
      await openSession(created.id);
      setDraft("");
      inputRef.current?.focus();
    } catch (cause) {
      setError((cause as Error).message);
    }
  }

  async function send() {
    if (
      !draft.trim() ||
      sending ||
      deletingId ||
      activeRun ||
      loading ||
      !health?.api_key_configured
    )
      return;
    const text = draft.trim();
    setSending(true);
    setError("");
    try {
      let id = session?.id;
      if (!id) {
        const created = await request<Session>("/sessions", { method: "POST" });
        id = created.id;
        selectedId.current = id;
        setSession(created);
      }
      await request(`/sessions/${id}/message`, {
        method: "POST",
        body: JSON.stringify({ text, mode }),
      });
      setDraft("");
      await openSession(id);
      await refreshSessions();
    } catch (cause) {
      setError((cause as Error).message);
    } finally {
      setSending(false);
    }
  }

  async function cancel() {
    if (!activeRun || cancelling) return;
    setCancelling(true);
    try {
      await request(`/runs/${activeRun.id}/cancel`, { method: "POST" });
      if (session) await openSession(session.id);
    } catch (cause) {
      setError((cause as Error).message);
    } finally {
      setCancelling(false);
    }
  }

  async function deleteSession(item: SessionSummary) {
    if (deletingId || sending || loading) return;
    if (item.active_run_id || (session?.id === item.id && activeRun)) {
      setError("此对话仍有任务正在运行，请先停止任务，再删除对话。");
      return;
    }
    if (!window.confirm(`确定永久删除对话“${item.title}”吗？\n\n对话和保存在本机的历史记录文件将一并删除，无法撤销。工作区中的生成文件会保留。`))
      return;
    setDeletingId(item.id);
    setError("");
    try {
      await request<{ deleted: boolean; session_id: string }>(`/sessions/${item.id}`, { method: "DELETE" });
      deletedIds.current.add(item.id);
      setSessions((previous) => previous.filter((entry) => entry.id !== item.id));
      if (localStorage.getItem("agent.session") === item.id)
        localStorage.removeItem("agent.session");
      if (selectedId.current === item.id) {
        selectedId.current = null;
        setSession(null);
        setDetailRunId(null);
        setDetailsOpen(false);
        setReconnecting(false);
        setDraft("");
        setLoading(false);
      }
    } catch (cause) {
      setError(`删除对话失败：${(cause as Error).message}`);
    } finally {
      setDeletingId(null);
    }
  }

  const welcome = !session?.messages.length;
  const keyMissing = health && !health.api_key_configured;
  return (
    <div className="app-shell">
      {(sidebarOpen || detailsOpen) && (
        <button
          className="drawer-backdrop"
          aria-label="关闭侧栏"
          onClick={() => {
            setSidebarOpen(false);
            setDetailsOpen(false);
          }}
        />
      )}
      <aside className={`sidebar ${sidebarOpen ? "drawer-open" : ""}`}>
        <button
          className="icon-button mobile-only sidebar-close"
          aria-label="关闭会话列表"
          onClick={() => setSidebarOpen(false)}
        >
          <X size={18} />
        </button>
        <a href="/" className="brand">
          <span className="brand-mark">
            <Layers size={23} strokeWidth={1.7} />
          </span>
          <span>
            <span className="brand-sub">AGENT WORKSPACE</span>
          </span>
        </a>
        <button
          className="new-chat"
          onClick={() => void newSession()}
          disabled={sending || !!deletingId}
        >
          <Plus size={17} />
          新建对话<span>＋</span>
        </button>
        <div className="sidebar-section-label">
          我的对话<span>{sessions.length.toString().padStart(2, "0")}</span>
        </div>
        <nav className="session-list" aria-label="历史会话">
          {sessions.length ? (
            sessions.map((item) => (
              <div className="session-row" key={item.id}>
                <button
                  className={`session-item ${session?.id === item.id ? "selected" : ""}`}
                  onClick={() => void openSession(item.id)}
                  disabled={sending || !!deletingId}
                  aria-current={session?.id === item.id ? "page" : undefined}
                  title={item.title}
                >
                  <MessageSquare size={15} />
                  <span>{item.title}</span>
                  {item.active_run_id ? (
                    <span className="state-dot pulsing" />
                  ) : (
                    <ChevronRight size={12} className="session-chevron" />
                  )}
                </button>
                <button
                  className="session-delete"
                  onClick={() => void deleteSession(item)}
                  disabled={sending || loading || !!deletingId || !!item.active_run_id ||
                    (session?.id === item.id && !!activeRun)}
                  aria-label={`删除对话：${item.title}`}
                  title={item.active_run_id || (session?.id === item.id && activeRun)
                    ? "请先停止正在运行的任务" : "永久删除对话及本地历史记录"}
                >
                  {deletingId === item.id ? <LoaderCircle size={16} className="spin" /> : <Trash2 size={16} />}
                </button>
              </div>
            ))
          ) : (
            <p className="sidebar-empty">新的想法，从一次对话开始。</p>
          )}
        </nav>
        <div className="sidebar-bottom">
          <div className="workspace-card">
            <FolderOpen size={17} />
            <div>
              <strong>本地工作区</strong>
              <span title={health?.workspace}>
                {health?.workspace.split(/[\\/]/).at(-1) ?? "workspace"}
              </span>
            </div>
            <span className="local-badge">LOCAL</span>
          </div>
          <button
            className="settings-button"
            onClick={() => setSettingsOpen(true)}
          >
            <Settings2 size={16} />
            连接与配置
            <span className={`state-dot ${keyMissing ? "amber" : ""}`} />
          </button>
          <div className="sidebar-footnote">让想法落地，让过程可见。</div>
        </div>
      </aside>

      <main className="main-panel">
        <header className="topbar">
          <button
            className="icon-button mobile-only"
            aria-label="打开会话列表"
            onClick={() => setSidebarOpen(true)}
          >
            <Menu size={20} />
          </button>
          <div className="breadcrumb">
            <span>工作台</span>
            <ChevronRight size={13} />
            <strong>{session?.title ?? "新对话"}</strong>
          </div>
          <div className="topbar-actions">
            <span className="connection-badge">
              <span className={`state-dot ${keyMissing ? "amber" : ""}`} />
              {loading && !health
                ? "连接中"
                : keyMissing
                ? "待配置密钥"
                : health
                ? "本地已连接"
                : "服务未连接"}
            </span>
            <button
              className="icon-button details-toggle"
              aria-label="打开执行详情"
              onClick={() => setDetailsOpen(true)}
            >
              <PanelRight size={19} />
            </button>
          </div>
        </header>
        {health?.test_environment && (
          <div className="test-banner">
            隔离测试环境 · 当前结果由测试模型提供
          </div>
        )}
        {keyMissing && (
          <div className="config-banner">
            <CircleAlert size={16} />
            <span>连接 DeepSeek，开始你的第一个任务。</span>
            <button onClick={() => setSettingsOpen(true)}>
              配置指南
              <ArrowUpRight size={14} />
            </button>
          </div>
        )}
        {health && !health.bash_available && (
          <div className="config-banner">
            <CircleAlert size={16} />
            <span>
              未找到 Bash，工具执行前请安装 Git Bash 或设置 BASH_PATH。
            </span>
          </div>
        )}
        {health?.storage_warnings.map((warning) => (
          <div className="error-banner" key={warning}>
            {warning}
          </div>
        ))}
        {error && (
          <div className="error-banner" role="alert">
            <CircleAlert size={16} />
            <span>{error}</span>
            <button
              className="icon-button"
              onClick={() => setError("")}
              aria-label="关闭错误提示"
            >
              <X size={14} />
            </button>
          </div>
        )}
        {reconnecting && (
          <div className="config-banner" role="status">
            <LoaderCircle size={14} className="spin" />
            连接已断开，正在重连并恢复执行记录…
          </div>
        )}
        <div className={`conversation ${welcome ? "welcome-container" : ""}`}>
          {loading ? (
            <div className="loading-state">
              <LoaderCircle size={22} className="spin" />
              正在加载工作台…
            </div>
          ) : welcome ? (
            <section className="welcome">
              <div className="welcome-eyebrow">
                <span className="eyebrow-line" />
                YOUR LOCAL INTELLIGENCE
              </div>
              <div className="welcome-symbol">
                <Sparkles size={31} strokeWidth={1.35} />
                <span className="orbit-point" />
              </div>
              <h1>
                从一个目标开始<span>。</span>
              </h1>
              <p className="welcome-description">
                交给 Agent 去探索、规划和执行。
                <br />
                你专注于目标，每一步进展都清晰可见。
              </p>
              <div className="suggestions">
                {suggestions.map((item) => (
                  <button
                    key={item.title}
                    className="suggestion-card"
                    onClick={() => {
                      setDraft(item.prompt);
                      setMode(item.mode);
                      inputRef.current?.focus();
                    }}
                  >
                    <item.icon size={20} strokeWidth={1.5} />
                    <strong>{item.title}</strong>
                    <span>{item.subtitle}</span>
                    <ArrowUpRight className="suggestion-arrow" size={16} />
                  </button>
                ))}
              </div>
              <div className="welcome-note">
                <Check size={13} />
                两种工作模式<span>·</span>
                <Check size={13} />
                独立工具审核<span>·</span>
                <Check size={13} />
                会话本地保存
              </div>
            </section>
          ) : (
            <div className="message-list">
              {session?.messages
                .filter((message) => message.type !== "tool")
                .map((message) => {
                  const run = session.runs.find(
                    (item) => item.id === message.run_id,
                  );
                  return (
                    <article
                      key={message.id}
                      className={`message message-${message.type}`}
                    >
                      <div className="message-avatar">
                        {message.type === "user" ? "你" : <Layers size={16} />}
                      </div>
                      <div className="message-content">
                        <div className="message-heading">
                          <strong>
                            {message.type === "user" ? "你" : "Agent"}
                          </strong>
                          {message.type === "assistant" && (
                            <span>
                              {message.step_id
                                ? "步骤执行"
                                : message.is_final
                                ? "任务结果"
                                : "Agent"}
                            </span>
                          )}
                          <time>
                            {new Date(message.created_at).toLocaleTimeString(
                              "zh-CN",
                              {
                                hour: "2-digit",
                                minute: "2-digit",
                                hour12: false,
                              },
                            )}
                          </time>
                        </div>
                        {message.text && (message.is_final && run?.task?.code_only
                          ? <div className="markdown"><pre><code>{message.text}</code></pre></div> : <Markdown text={message.text} />)}
                        {message.tool_calls?.map((call) => (
                          <ToolCard
                            key={call.id}
                            call={call}
                            run={run}
                            result={session.messages.find(
                              (item) =>
                                item.type === "tool" &&
                                item.tool_call_id === call.id,
                            )}
                          />
                        ))}
                        {message.is_final && run && (
                          <button
                            className="result-details"
                            onClick={() => {
                              setDetailRunId(run.id);
                              setDetailsOpen(true);
                            }}
                          >
                            {run.verification?.status === 'passed' ? <Check size={12} /> : <CircleAlert size={12} />}
                            {run.status === 'partial' ? '部分完成 · ' : ''}{verificationLabels[run.verification?.status ?? 'unverified']} ·
                            {run.mode === "planning" ? "Planning" : "ReAct"}
                            <span>·</span>
                            {run.model_calls} 次模型调用
                            <ChevronRight size={12} />
                          </button>
                        )}
                      </div>
                    </article>
                  );
                })}
              {activeRun && (
                <div className="working-indicator" role="status">
                  <LoaderCircle size={16} className="spin" />
                  <span>
                    {activeRun.mode === "planning" && !activeRun.plans.length
                      ? "正在将目标拆解为计划…"
                      : "Agent 正在处理任务…"}
                  </span>
                  <span className="working-dots">•••</span>
                </div>
              )}
              {!activeRun && session?.runs.at(-1)?.error && (
                <div className="inline-run-error">
                  <CircleAlert size={17} />
                  <div>
                    <strong>{statusLabels[session.runs.at(-1)!.status]}</strong>
                    <p>{session.runs.at(-1)!.error}</p>
                  </div>
                </div>
              )}
              <div ref={endRef} />
            </div>
          )}
        </div>
        <div className="composer-area">
          <div className={`composer ${activeRun ? "composer-working" : ""}`}>
            <div className="composer-top">
              <div className="mode-switch" role="group" aria-label="工作模式">
                <button
                  className={mode === "react" ? "active" : ""}
                  disabled={!!activeRun || sending}
                  onClick={() => setMode("react")}
                  aria-pressed={mode === "react"}
                >
                  <Zap size={14} />
                  ReAct
                </button>
                <button
                  className={mode === "planning" ? "active" : ""}
                  disabled={!!activeRun || sending}
                  onClick={() => setMode("planning")}
                  aria-pressed={mode === "planning"}
                >
                  <GitBranch size={14} />
                  Planning
                </button>
              </div>
              <span className="mode-description">
                {mode === "react" ? "边探索，边执行" : "先规划，再逐步执行"}
              </span>
            </div>
            <textarea
              ref={inputRef}
              value={draft}
              onChange={(event) => setDraft(event.target.value)}
              aria-label="任务输入"
              placeholder={
                mode === "react"
                  ? "描述你想完成的任务…"
                  : "描述目标，Agent 将制定计划并自动执行…"
              }
              rows={3}
              maxLength={32000}
              disabled={sending || !!activeRun || !!deletingId}
              onKeyDown={(event) => {
                if (
                  event.key === "Enter" &&
                  !event.shiftKey &&
                  !event.nativeEvent.isComposing
                ) {
                  event.preventDefault();
                  void send();
                }
              }}
            />
            <div className="composer-bottom">
              <span className="model-label">
                <span className="model-dot" />
                {health?.assistant_model ?? "DeepSeek"}
                <ChevronRight size={11} />
              </span>
              <div className="send-controls">
                <span className="keyboard-hint">
                  Enter 发送 · Shift Enter 换行
                </span>
                {activeRun ? (
                  <button
                    className="cancel-button"
                    onClick={() => void cancel()}
                    disabled={cancelling}
                  >
                    {cancelling ? (
                      <LoaderCircle size={14} className="spin" />
                    ) : (
                      <Square size={12} fill="currentColor" />
                    )}
                    {cancelling ? "停止中" : "停止"}
                  </button>
                ) : (
                  <button
                    className="send-button"
                    onClick={() => void send()}
                    disabled={
                      !draft.trim() ||
                      sending ||
                      !!deletingId ||
                      loading ||
                      !health?.api_key_configured
                    }
                    aria-label="发送任务"
                  >
                    {sending ? (
                      <LoaderCircle size={18} className="spin" />
                    ) : (
                      <ArrowUp size={19} />
                    )}
                  </button>
                )}
              </div>
            </div>
          </div>
          <p className="composer-footnote">
            工具在本地工作目录执行<span>·</span>请核对重要结果
            <button
              onClick={() =>
                endRef.current?.scrollIntoView({ behavior: "smooth" })
              }
              aria-label="滚动到底部"
            >
              <ArrowDown size={12} />
            </button>
          </p>
        </div>
      </main>

      <aside className={`execution-panel ${detailsOpen ? "drawer-open" : ""}`}>
        <ExecutionPanel
          run={displayedRun}
          onClose={() => setDetailsOpen(false)}
        />
      </aside>
      {settingsOpen && (
        <div className="modal-backdrop" onClick={() => setSettingsOpen(false)}>
          <section
            className="settings-modal"
            role="dialog"
            aria-modal="true"
            aria-labelledby="settings-title"
            onClick={(event) => event.stopPropagation()}
          >
            <div className="modal-header">
              <div>
                <div className="micro-label">CONNECTION</div>
                <h2 id="settings-title">连接与配置</h2>
              </div>
              <button
                className="icon-button"
                aria-label="关闭配置"
                onClick={() => setSettingsOpen(false)}
              >
                <X size={20} />
              </button>
            </div>
            <p>
              在项目目录中将 <code>.env.example</code> 复制为 <code>.env</code>
              ，填写密钥后重启后端。
            </p>
            <pre>DEEPSEEK_API_KEY=你的密钥</pre>
            <p className="muted small">
              密钥只保存在后端配置中，无需在页面输入。
            </p>
            <dl className="settings-list">
              <div>
                <dt>模型连接</dt>
                <dd>
                  {health?.api_key_configured
                    ? "密钥已配置（未验证余额）"
                    : "待配置 API Key"}
                </dd>
              </div>
              <div>
                <dt>执行模型</dt>
                <dd>{health?.assistant_model ?? "—"}</dd>
              </div>
              <div>
                <dt>规划模型</dt>
                <dd>
                  {health?.planner_model ?? health?.assistant_model ?? "—"}
                  {health && ` · ${health.planner_effort ?? health.assistant_effort}`}
                </dd>
              </div>
              <div>
                <dt>审核模型</dt>
                <dd>{health?.reviewer_model ?? "—"}</dd>
              </div>
              <div>
                <dt>Bash 工具</dt>
                <dd>{health?.bash_available ? "已就绪" : "未找到"}</dd>
              </div>
              <div>
                <dt>工作目录</dt>
                <dd className="path-value">{health?.workspace ?? "—"}</dd>
              </div>
            </dl>
            <button
              className="primary-button"
              onClick={() => window.location.reload()}
            >
              重新检查连接
              <ArrowUpRight size={15} />
            </button>
          </section>
        </div>
      )}
    </div>
  );
}
