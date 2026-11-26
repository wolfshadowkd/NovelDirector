import { useCallback, useEffect, useMemo, useState } from "react";
import { api } from "./api";
import type {
  Chapter,
  Genre,
  Platform,
  ProjectDetail,
  ShelfBook,
  StateView,
} from "./types";
import { Bookshelf } from "./components/Bookshelf";
import { ContractPanel } from "./components/ContractPanel";
import { CreateProject } from "./components/CreateProject";
import { DirectorDesk } from "./components/DirectorDesk";
import { ExportModal } from "./components/ExportModal";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { ForeshadowBoardModal } from "./components/ForeshadowBoardModal";
import { ArchitecturePanel } from "./components/ArchitecturePanel";
import { GenesisPanel } from "./components/GenesisPanel";
import { LogViewerModal } from "./components/LogViewerModal";
import { TaskPanel } from "./components/TaskPanel";
import { Manuscript } from "./components/Manuscript";
import { ModelConfigModal } from "./components/ModelConfigModal";
import { ArchitectureV2Panel, ValidationHistoryPanel } from "./components/ArchitectureV2Panel";
import { CanonPanel, UnknownPanel, SignalPanel } from "./components/FoundationV2Panels";
import { OnboardingV2Page } from "./components/OnboardingV2Page";
import { OpeningPanel } from "./components/OpeningPanel";
import { RollbackPanel } from "./components/RollbackPanel";
import { StatePanel } from "./components/StatePanel";
import { Badge, Empty, errorText, Spinner, statusTone } from "./components/ui";

type Tab =
  | "state"
  | "contract"
  | "opening"
  | "genesis"
  | "architecture"
  | "pipeline"
  | "canon"
  | "unknown"
  | "signals"
  | "director"
  | "manuscript"
  | "rollback";
type View = "shelf" | "workspace";

const TAB_LABEL: Record<Tab, string> = {
  state: "圣经与状态",
  // 契约与圣经分两栏：圣经是「世界长什么样」，契约是「哪些不许违反」。
  // 合成一栏时，作者会以为契约只是设定的一部分，改设定顺手就把尺子改了。
  contract: "叙事契约",
  // 开局条件单独一栏：它回答的是「从哪一刻开始」，既不是设定也不是规则，
  // 而 Genesis 就按它冻结——藏进圣经里，作者就找不到「这本书为什么这样开局」。
  opening: "开局条件",
  // Genesis 与开局条件同样要分开：那一栏是「从哪一刻开始」，这一栏是
  // 「那一刻是什么样」。合成一栏时，作者会把「未来才会发生的事」读成初始状态。
  genesis: "初始状态",
  // 架构再单独一栏：它是「故事怎么走完」，是设计而不是状态。
  // 和 Genesis 合并的话，作者会以为改架构等于改初始状态——两者一个可重做、
  // 一个冻结，混在一起就分不清哪些改动会波及已经写好的章节。
  architecture: "叙事架构",
  // 创作流水线是「这一章现在走到哪」：细纲、事实草案、正文、正典四段。
  // 它替代的是原来「一键生成」的黑箱，所以单独一栏而不是藏进导演台。
  pipeline: "创作流水线",
  // 正典与依赖：事实层的只读视图 + 上游改动影响。
  canon: "正典与依赖",
  // 未决与叙事信号都是派生索引：可以重建，永远不阻断提交。
  unknown: "未决问题",
  signals: "叙事信号",
  director: "导演台",
  manuscript: "正文与校审",
  rollback: "回滚与分支",
};

const CHAPTER_STATUS_LABEL: Record<string, string> = {
  outlined: "已大纲",
  directing: "导演中",
  ready_to_render: "可渲染",
  rendered: "已渲染",
  reviewing: "校审中",
  fixing: "待修复",
  finalized: "已定稿",
  published: "已发布",
  invalidated: "已失效",
};

const STORAGE_KEY = "noveldirector.project";
const ACTIVE_DRAFT_KEY = "noveldirector.draft";

type OnboardingRoute = { open: boolean; id: string | null };

/**
 * 建书向导是一个**页面**而不是弹窗：`#/onboarding/{id}` 可以被刷新、收藏、
 * 后退，也可以直接发给别人。`new` 表示还没建行，第一次改动时才落库。
 */
function readOnboardingRoute(): OnboardingRoute {
  const hash = window.location.hash.replace(/^#/, "");
  if (!hash.startsWith("/onboarding")) return { open: false, id: null };
  const id = hash.split("/")[2]?.split("?")[0] ?? "";
  return { open: true, id: id && id !== "new" ? id : null };
}

export default function App() {
  const [health, setHealth] = useState<{ ok: boolean; detail: string } | null>(null);
  const [genres, setGenres] = useState<Genre[]>([]);
  const [platforms, setPlatforms] = useState<Platform[]>([]);
  const [projects, setProjects] = useState<ShelfBook[]>([]);
  // PRD v1.3 §15.2: entering the product lands on the bookshelf, never
  // straight into a book.
  const [view, setView] = useState<View>("shelf");
  const [projectId, setProjectId] = useState<string | null>(() =>
    localStorage.getItem(STORAGE_KEY),
  );
  const [detail, setDetail] = useState<ProjectDetail | null>(null);
  const [chapters, setChapters] = useState<Chapter[]>([]);
  const [state, setState] = useState<StateView | null>(null);
  const [chapterId, setChapterId] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>("state");
  const [refreshKey, setRefreshKey] = useState(0);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [showCreate, setShowCreate] = useState(false);
  const [onboarding, setOnboarding] = useState<OnboardingRoute>(readOnboardingRoute);
  const [showForeshadowBoard, setShowForeshadowBoard] = useState(false);
  const [showExportModal, setShowExportModal] = useState(false);
  const [showModelConfig, setShowModelConfig] = useState(false);
  const [showLogViewer, setShowLogViewer] = useState(false);

  useEffect(() => {
    api
      .health()
      .then((result) =>
        setHealth({ ok: result.status === "ok", detail: String(result.pgvector ?? "unknown") }),
      )
      .catch((err) => setHealth({ ok: false, detail: errorText(err) }));
    Promise.all([api.genres(), api.platforms(), api.listProjects()])
      .then(([genreRows, platformRows, projectRows]) => {
        setGenres(genreRows);
        setPlatforms(platformRows);
        setProjects(projectRows);
      })
      .catch((err) => setError(errorText(err)));
  }, []);

  useEffect(() => {
    const onHashChange = () => setOnboarding(readOnboardingRoute());
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, []);

  /** 进 / 出建书页都走 hash，刷新与浏览器后退才成立。 */
  const openOnboarding = useCallback((id: string | null) => {
    const hash = id ? `#/onboarding/${id}` : "#/onboarding/new";
    setOnboarding({ open: true, id });
    if (window.location.hash !== hash) window.location.hash = hash;
  }, []);

  const closeOnboarding = useCallback(() => {
    setOnboarding({ open: false, id: null });
    if (window.location.hash.startsWith("#/onboarding")) window.location.hash = "#/";
  }, []);

  const reloadProjects = useCallback(() => {
    api
      .listProjects()
      .then(setProjects)
      .catch(() => undefined);
  }, []);

  const loadWorkspace = useCallback(async (id: string) => {
    setError("");
    const [projectDetail, chapterRows, stateData] = await Promise.all([
      api.getProject(id),
      api.getChapters(id),
      api.getState(id),
    ]);
    setDetail(projectDetail);
    setChapters(chapterRows);
    setState(stateData);
    setChapterId((current) =>
      current && chapterRows.some((c) => c.id === current)
        ? current
        : chapterRows[0]?.id ?? null,
    );
  }, []);

  useEffect(() => {
    if (view !== "workspace" || !projectId) return;
    localStorage.setItem(STORAGE_KEY, projectId);
    let cancelled = false;
    setLoading(true);
    loadWorkspace(projectId)
      .catch((err) => {
        if (!cancelled) setError(errorText(err));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [projectId, view, loadWorkspace]);

  const refresh = useCallback(() => {
    if (!projectId) return;
    loadWorkspace(projectId)
      .then(() => setRefreshKey((value) => value + 1))
      .catch((err) => setError(errorText(err)));
    reloadProjects();
  }, [projectId, loadWorkspace, reloadProjects]);

  const chapter = useMemo(
    () => chapters.find((c) => c.id === chapterId) ?? chapters[0] ?? null,
    [chapters, chapterId],
  );

  function openProject(id: string, targetChapterId?: string | null) {
    if (id !== projectId) {
      setDetail(null);
      setChapters([]);
      setState(null);
      setChapterId(null);
    }
    if (targetChapterId) setChapterId(targetChapterId);
    setProjectId(id);
    setView("workspace");
    setTab("state");
  }

  /** §15.4 主操作：继续写作 / 继续建书. */
  async function continueBook(book: ShelfBook) {
    try {
      const target = await api.resumeProject(book.id);
      if (target.kind === "wizard") {
        openOnboarding(book.id);
        return;
      }
      if (book.id !== projectId) {
        setDetail(null);
        setChapters([]);
        setState(null);
      }
      setChapterId(target.chapter_id);
      setProjectId(book.id);
      setView("workspace");
      setTab("director");
    } catch (err) {
      setError(errorText(err));
    }
  }

  function backToShelf() {
    setView("shelf");
    reloadProjects();
  }

  async function handleCreated(project: { id: string }) {
    setShowCreate(false);
    reloadProjects();
    openProject(project.id);
  }

  const activeBooks = projects.filter((project) => project.status !== "archived");

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <span className="brand-mark">N</span>
          <div>
            <b>NovelDirector</b>
            <span className="muted small">状态优先的 AI 网文共创台</span>
          </div>
        </div>

        <div className="topbar-center">
          {onboarding.open ? null : view === "workspace" ? (
            <>
              <button className="ghost" onClick={backToShelf} title="回到书架">
                ← 书架
              </button>
              {activeBooks.length > 0 && (
                <select
                  className="project-select"
                  value={projectId ?? ""}
                  onChange={(event) => openProject(event.target.value)}
                >
                  {activeBooks.map((project) => (
                    <option key={project.id} value={project.id}>
                      {project.title} · v{project.state_version}
                    </option>
                  ))}
                </select>
              )}
            </>
          ) : (
            <>
              <button
                className="primary"
                onClick={() => {
                  // 有没做完的立项时先问一句：静默新建会让人以为上次的
                  // 进度没了，而这正是以前的默认行为。
                  const saved = localStorage.getItem(ACTIVE_DRAFT_KEY);
                  if (
                    saved &&
                    window.confirm("有一份没做完的立项，继续上次吗？\n\n选「取消」会新建一份。")
                  ) {
                    openOnboarding(saved);
                  } else {
                    openOnboarding(null);
                  }
                }}
                style={{ fontSize: 13 }}
                title="四步立项：创意 → 对标 → 圣经 → 黄金三章，随时可以离开再回来"
              >
                ✨ AI建书向导
              </button>
              <button className="ghost" onClick={() => setShowCreate(true)} style={{ fontSize: 13 }}>
                + 快速立项
              </button>
            </>
          )}
        </div>

        <div className="topbar-right">
          {view === "workspace" && projectId && (
            <>
              <button
                className="ghost"
                onClick={() => setShowForeshadowBoard(true)}
                style={{ fontSize: 13, display: "flex", alignItems: "center", gap: 4 }}
                title="查看暗线伏笔在全书各章节的埋设与回收生命周期"
              >
                🕸️ 伏笔看板
              </button>
              <button
                className="ghost"
                onClick={() => setShowExportModal(true)}
                style={{ fontSize: 13, display: "flex", alignItems: "center", gap: 4 }}
                title="按网络小说出版规范排版并导出全书TXT或Markdown"
              >
                📥 全书导出
              </button>
            </>
          )}
          <button
            className="ghost"
            onClick={() => setShowModelConfig(true)}
            style={{ fontSize: 13, display: "flex", alignItems: "center", gap: 4 }}
            title="配置本地大模型(Ollama/vLLM)或OpenAI兼容端点"
          >
            ⚙️ 模型配置
          </button>
          <button
            className="ghost"
            onClick={() => setShowLogViewer(true)}
            style={{ fontSize: 13, display: "flex", alignItems: "center", gap: 4 }}
            title="查看每一次模型调用任务的执行状态、输入输出，并可直接终止"
          >
            📋 任务日志
          </button>
          <span className={`health ${health?.ok ? "health-ok" : "health-bad"}`}>
            <i />
            {health?.ok ? `pgvector ${health.detail}` : "后端未连接"}
          </span>
          {view === "workspace" && detail && (
            <Badge tone="accent">
              v{detail.project.state_version} · 分支 #{detail.project.current_branch}
            </Badge>
          )}
        </div>
      </header>

      {error && (
        <div className="global-error">
          <span>{error}</span>
          <button className="icon-btn" onClick={() => setError("")}>
            ×
          </button>
        </div>
      )}

      {onboarding.open ? (
        <ErrorBoundary label="开书流程" key={onboarding.id ?? "new"}>
          <OnboardingV2Page
            key={onboarding.id ?? "new"}
            projectId={onboarding.id}
            onClose={() => {
              closeOnboarding();
              reloadProjects();
            }}
            onCreated={(newProjectId, firstChapterId) => {
              setDetail(null);
              setChapters([]);
              setState(null);
              setChapterId(firstChapterId);
              setProjectId(newProjectId);
              closeOnboarding();
              reloadProjects();
              setView("workspace");
              setTab("director");
            }}
          />
        </ErrorBoundary>
      ) : view === "shelf" || !projectId || !detail || detail.project.id !== projectId ? (
        <Bookshelf
          genres={genres}
          onOpen={(book) => openProject(book.id)}
          onContinue={continueBook}
          onCreate={() => setShowCreate(true)}
          onStartWizard={(book) => openOnboarding(book?.id ?? null)}
          onExport={(id) => {
            setProjectId(id);
            setShowExportModal(true);
          }}
          onError={setError}
        />
      ) : (
        <div className="workspace">
          <aside className="sidebar">
            <div className="project-summary">
              <span className="eyebrow">{detail.project.genre_primary ?? "未分类"}</span>
              <h2>{detail.project.title}</h2>
              <p className="muted small">{detail.project.seed_idea}</p>
              <div className="summary-stats">
                <span>
                  <b>{detail.counts.chapters}</b> 章
                </span>
                <span>
                  <b>{detail.counts.deltas}</b> Delta
                </span>
                <span>
                  <b>{detail.counts.versions}</b> 正文版本
                </span>
              </div>
            </div>

            <nav className="chapter-nav">
              <span className="eyebrow">章节</span>
              {chapters.map((item) => (
                <button
                  key={item.id}
                  className={`chapter-item ${item.id === chapter?.id ? "chapter-active" : ""}`}
                  onClick={() => setChapterId(item.id)}
                >
                  <span>
                    <b>第 {item.chapter_no} 章</b>
                    <em>{item.title}</em>
                  </span>
                  <Badge tone={statusTone(item.status)}>
                    {CHAPTER_STATUS_LABEL[item.status] ?? item.status}
                  </Badge>
                </button>
              ))}
              {chapters.length === 0 && <Empty>还没有章节。</Empty>}
            </nav>

            <div className="sidebar-foot">
              <span className="muted small">
                {detail.project.status} · 当前计划{" "}
                {detail.project.current_plan_version_id ? "已锁定" : "未生成"}
              </span>
            </div>
          </aside>

          <main className="main">
            <nav className="tabs">
              {(Object.keys(TAB_LABEL) as Tab[]).map((key) => (
                <button
                  key={key}
                  className={tab === key ? "tab tab-active" : "tab"}
                  onClick={() => setTab(key)}
                  // 契约、开局、初始状态、架构都属于全书，不挂在某一章上：
                  // 没有章节时它们照样该能打开。
                  disabled={
                    key !== "state" &&
                    key !== "contract" &&
                    key !== "opening" &&
                    key !== "genesis" &&
                    key !== "architecture" &&
                    key !== "canon" &&
                    key !== "unknown" &&
                    key !== "signals" &&
                    key !== "rollback" &&
                    !chapter
                  }
                >
                  {TAB_LABEL[key]}
                </button>
              ))}
            </nav>

            {loading && (
              <div className="inline-loading">
                <Spinner label="刷新中…" />
              </div>
            )}

            {/* 按 tab 挂边界：一块面板的渲染异常不该让整个工作区消失，
                切换 tab 时也会自动重挂，不必刷新整页。 */}
            <ErrorBoundary key={tab} label={TAB_LABEL[tab]}>
            {tab === "state" && (
              <StatePanel projectId={detail.project.id} refreshKey={refreshKey} />
            )}

            {tab === "contract" && (
              <ContractPanel projectId={detail.project.id} refreshKey={refreshKey} />
            )}

            {tab === "opening" && (
              <OpeningPanel projectId={detail.project.id} refreshKey={refreshKey} />
            )}

            {tab === "genesis" && (
              <GenesisPanel projectId={detail.project.id} refreshKey={refreshKey} />
            )}

            {tab === "architecture" && (
              <ArchitecturePanel projectId={detail.project.id} refreshKey={refreshKey} />
            )}

            {tab === "pipeline" && (
              <div style={{ display: "grid", gap: 12 }}>
                <ArchitectureV2Panel projectId={detail.project.id} refreshKey={refreshKey} />
                <ValidationHistoryPanel projectId={detail.project.id} />
              </div>
            )}

            {tab === "canon" && (
              <CanonPanel projectId={detail.project.id} refreshKey={refreshKey} />
            )}

            {tab === "unknown" && (
              <UnknownPanel projectId={detail.project.id} refreshKey={refreshKey} />
            )}

            {tab === "signals" && (
              <SignalPanel
                projectId={detail.project.id}
                refreshKey={refreshKey}
                chapterId={chapterId}
              />
            )}

            {tab === "director" &&
              (chapter ? (
                <DirectorDesk
                  projectId={detail.project.id}
                  chapter={chapter}
                  stateVersion={detail.project.state_version}
                  onChanged={refresh}
                  onOpenManuscript={() => setTab("manuscript")}
                />
              ) : (
                <Empty>还没有章节可以导演。</Empty>
              ))}

            {tab === "manuscript" &&
              (chapter ? (
                <Manuscript
                  projectId={detail.project.id}
                  chapter={chapter}
                  refreshKey={refreshKey}
                  onChanged={refresh}
                  onOpenRollback={() => setTab("rollback")}
                />
              ) : (
                <Empty>还没有章节。</Empty>
              ))}

            {tab === "rollback" &&
              (state ? (
                <RollbackPanel
                  projectId={detail.project.id}
                  state={state}
                  refreshKey={refreshKey}
                  onChanged={refresh}
                />
              ) : (
                <Empty>正在加载状态…</Empty>
              ))}
            </ErrorBoundary>
          </main>
        </div>
      )}

      {showCreate && (
        <CreateProject
          genres={genres}
          platforms={platforms}
          onCreated={handleCreated}
          onClose={() => setShowCreate(false)}
        />
      )}

      {projectId && (
        <>
          <ForeshadowBoardModal
            isOpen={showForeshadowBoard}
            onClose={() => setShowForeshadowBoard(false)}
            projectId={projectId}
          />

          <ExportModal
            isOpen={showExportModal}
            onClose={() => setShowExportModal(false)}
            projectId={projectId}
          />
        </>
      )}

      <ModelConfigModal
        open={showModelConfig}
        onClose={() => setShowModelConfig(false)}
        onSaved={() => {
          api.health().then((result) =>
            setHealth({ ok: result.status === "ok", detail: String(result.pgvector ?? "unknown") })
          );
        }}
      />

      <LogViewerModal
        open={showLogViewer}
        onClose={() => setShowLogViewer(false)}
        projectId={view === "workspace" ? projectId : null}
      />

      {/* 长任务的「看见 + 终止」。放在最外层，切页面时不中断轮询。 */}
      <TaskPanel />
    </div>
  );
}
