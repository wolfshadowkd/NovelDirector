import { useCallback, useEffect, useMemo, useState } from "react";
import { api } from "../api";
import type { Genre, ShelfBook, ShelfSort, ShelfStatus, ShelfView } from "../types";
import { Badge, Empty, Spinner, errorText, formatTime } from "./ui";
import { stepTitle } from "./onboarding/steps";

const STATUS_OPTIONS: { value: "" | ShelfStatus; label: string }[] = [
  { value: "", label: "全部状态" },
  { value: "planning", label: "立项中" },
  { value: "serializing", label: "连载中" },
  { value: "paused", label: "已暂停" },
  { value: "finished", label: "已完结" },
  { value: "archived", label: "已归档" },
];

const SORT_OPTIONS: { value: ShelfSort; label: string }[] = [
  { value: "updated", label: "最后编辑" },
  { value: "created", label: "创建时间" },
  { value: "words", label: "字数" },
];

type Tone = "neutral" | "good" | "warn" | "bad" | "accent";

function shelfTone(status: string): Tone {
  if (status === "serializing") return "accent";
  if (status === "finished") return "good";
  if (status === "paused") return "warn";
  if (status === "archived") return "bad";
  return "neutral";
}

interface Props {
  genres: Genre[];
  onOpen: (book: ShelfBook) => void;
  onContinue: (book: ShelfBook) => void;
  onCreate: () => void;
  onStartWizard: (book?: ShelfBook) => void;
  onExport: (projectId: string) => void;
  onError: (message: string) => void;
}

export function Bookshelf({
  genres,
  onOpen,
  onContinue,
  onCreate,
  onStartWizard,
  onExport,
  onError,
}: Props) {
  const [books, setBooks] = useState<ShelfBook[]>([]);
  const [loading, setLoading] = useState(true);
  const [status, setStatus] = useState<"" | ShelfStatus>("");
  const [genre, setGenre] = useState("");
  const [query, setQuery] = useState("");
  const [sort, setSort] = useState<ShelfSort>("updated");
  const [view, setView] = useState<ShelfView>(
    () => (localStorage.getItem("noveldirector.shelfView") as ShelfView) || "cards",
  );
  const [menuFor, setMenuFor] = useState<string | null>(null);
  const [renaming, setRenaming] = useState<ShelfBook | null>(null);
  const [renameValue, setRenameValue] = useState("");
  const [archiving, setArchiving] = useState<ShelfBook | null>(null);
  const [purging, setPurging] = useState<ShelfBook | null>(null);
  const [purgeInput, setPurgeInput] = useState("");
  const [purgeBusy, setPurgeBusy] = useState(false);
  const [purgingAll, setPurgingAll] = useState(false);
  const [purgeAllInput, setPurgeAllInput] = useState("");
  const [purgeAllBusy, setPurgeAllBusy] = useState(false);
  const [purgeNotice, setPurgeNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const rows = await api.listProjects({
        status: status || undefined,
        genre: genre || undefined,
        q: query.trim() || undefined,
        sort,
        include_archived: status === "archived",
      });
      setBooks(rows);
    } catch (err) {
      onError(errorText(err));
    } finally {
      setLoading(false);
    }
  }, [status, genre, query, sort, onError]);

  useEffect(() => {
    const timer = window.setTimeout(load, query ? 220 : 0);
    return () => window.clearTimeout(timer);
  }, [load, query]);

  useEffect(() => {
    localStorage.setItem("noveldirector.shelfView", view);
  }, [view]);

  // Close the card menu on an outside click. A backdrop element cannot be used
  // here: `.shelf-card:hover` creates a stacking context, so the menu would be
  // painted *under* a fixed backdrop and every click would be swallowed.
  useEffect(() => {
    if (!menuFor) return;
    const onPointerDown = (event: MouseEvent) => {
      const target = event.target as HTMLElement | null;
      if (target?.closest(".shelf-menu-wrap")) return;
      setMenuFor(null);
    };
    document.addEventListener("mousedown", onPointerDown);
    return () => document.removeEventListener("mousedown", onPointerDown);
  }, [menuFor]);

  const active = useMemo(() => books.filter((b) => b.status !== "archived"), [books]);
  const archived = useMemo(() => books.filter((b) => b.status === "archived"), [books]);
  const showArchivedSection = status === "" || status === "archived";

  async function act(book: ShelfBook, key: string, fn: () => Promise<unknown>) {
    setBusy(`${key}:${book.id}`);
    setMenuFor(null);
    try {
      await fn();
      await load();
    } catch (err) {
      onError(errorText(err));
    } finally {
      setBusy(null);
    }
  }

  function startRename(book: ShelfBook) {
    setMenuFor(null);
    setRenaming(book);
    setRenameValue(book.title);
  }

  async function submitRename() {
    if (!renaming) return;
    const title = renameValue.trim();
    if (!title) {
      onError("书名不能为空");
      return;
    }
    await act(renaming, "rename", () => api.updateProject(renaming.id, { title }));
    setRenaming(null);
  }

  async function confirmArchive() {
    if (!archiving) return;
    await act(archiving, "archive", () =>
      api.updateProject(archiving.id, { status: "archived" }),
    );
    setArchiving(null);
  }

  function startPurge(book: ShelfBook) {
    setMenuFor(null);
    setPurgeNotice(null);
    setPurgeInput("");
    setPurging(book);
  }

  /** 书名必须原样打对，按钮才会亮——这是界面上唯一一道不可撤销的闸门。 */
  const purgeReady =
    !!purging && purgeInput.trim() === purging.title.trim() && !purgeBusy;

  async function confirmPurge() {
    if (!purging || !purgeReady) return;
    setPurgeBusy(true);
    try {
      const result = await api.purgeProject(purging.id, purgeInput.trim());
      const d = result.deleted;
      const parts = [
        `${d.chapters} 章`,
        `${d.scenes} 场`,
        `${d.beats} 拍`,
        `${d.deltas} 条状态变化`,
        `${d.characters} 个角色`,
      ];
      setPurgeNotice(`已彻底删除《${result.title}》：${parts.join(" · ")}。`);
      setPurging(null);
      setPurgeInput("");
      await load();
    } catch (err) {
      // 409（没归档）与 422（书名不符）都不会删掉任何东西，原样告诉作者。
      onError(errorText(err));
    } finally {
      setPurgeBusy(false);
    }
  }

  function startPurgeAll() {
    setMenuFor(null);
    setPurgeNotice(null);
    setPurgeAllInput("");
    setPurgingAll(true);
  }

  const purgeAllReady =
    purgeAllInput.trim() === "确认删除全部书籍" && !purgeAllBusy;

  async function confirmPurgeAll() {
    if (!purgeAllReady) return;
    setPurgeAllBusy(true);
    try {
      const result = await api.purgeAllArchivedProjects(purgeAllInput.trim());
      setPurgeNotice(`已彻底清除全部 ${result.purged_count} 本已归档书籍。`);
      setPurgingAll(false);
      setPurgeAllInput("");
      await load();
    } catch (err) {
      onError(errorText(err));
    } finally {
      setPurgeAllBusy(false);
    }
  }

  const totalWords = active.reduce((sum, book) => sum + book.word_count, 0);

  return (
    <div className="shelf">
      <header className="shelf-head">
        <div>
          <span className="eyebrow">BOOKSHELF</span>
          <h1 className="shelf-title">书架</h1>
          <p className="muted small">
            {loading
              ? "正在加载…"
              : `${active.length} 本书 · 累计 ${totalWords.toLocaleString()} 字${
                  archived.length ? ` · 已归档 ${archived.length} 本` : ""
                }`}
          </p>
        </div>
        <div className="shelf-head-actions">
          <button className="primary" onClick={() => onStartWizard()}>
            ✨ AI 建书向导
          </button>
          <button className="ghost" onClick={onCreate}>
            + 快速立项
          </button>
        </div>
      </header>

      <div className="shelf-tools">
        <input
          className="shelf-search"
          placeholder="搜索书名…"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
        />
        <select value={status} onChange={(event) => setStatus(event.target.value as "" | ShelfStatus)}>
          {STATUS_OPTIONS.map((option) => (
            <option key={option.value} value={option.value}>
              {option.label}
            </option>
          ))}
        </select>
        <select value={genre} onChange={(event) => setGenre(event.target.value)}>
          <option value="">全部题材</option>
          {genres
            .filter((item) => item.dimension === "world")
            .map((item) => (
              <option key={item.code} value={item.code}>
                {item.name}
              </option>
            ))}
        </select>
        <select value={sort} onChange={(event) => setSort(event.target.value as ShelfSort)}>
          {SORT_OPTIONS.map((option) => (
            <option key={option.value} value={option.value}>
              按{option.label}
            </option>
          ))}
        </select>
        <div className="shelf-view-toggle">
          <button
            className={view === "cards" ? "active" : ""}
            onClick={() => setView("cards")}
            title="卡片视图"
          >
            ▦ 卡片
          </button>
          <button
            className={view === "table" ? "active" : ""}
            onClick={() => setView("table")}
            title="表格视图"
          >
            ☰ 表格
          </button>
        </div>
      </div>

      {purgeNotice && (
        <div className="check-banner check-good shelf-notice">
          <span>{purgeNotice}</span>
          <button
            className="ghost icon-btn"
            title="关闭"
            onClick={() => setPurgeNotice(null)}
          >
            ×
          </button>
        </div>
      )}

      {loading && books.length === 0 ? (
        <Empty>
          <Spinner label="正在加载书架…" />
        </Empty>
      ) : books.length === 0 ? (
        <div className="shelf-empty">
          <h3>写下你的第一个想法</h3>
          <p className="muted">
            一句话就够。向导会把它拆成卖点、圣经、角色与前 30 章规划，随时可以中断再回来。
          </p>
          <button className="primary big" onClick={() => onStartWizard()}>
            开始建书
          </button>
        </div>
      ) : view === "cards" ? (
        <>
          {active.length > 0 && (
            <div className="shelf-grid">
              {active.map((book) => (
                <BookCard
                  key={book.id}
                  book={book}
                  busy={busy}
                  menuOpen={menuFor === book.id}
                  onToggleMenu={() => setMenuFor(menuFor === book.id ? null : book.id)}
                  onOpen={() => onOpen(book)}
                  onContinue={() => onContinue(book)}
                  onRename={() => startRename(book)}
                  onExport={() => onExport(book.id)}
                  onStatus={(next) =>
                    act(book, `status:${next}`, () => api.updateProject(book.id, { status: next }))
                  }
                  onArchive={() => {
                    setMenuFor(null);
                    setArchiving(book);
                  }}
                />
              ))}
            </div>
          )}

          {showArchivedSection && archived.length > 0 && (
            <section className="shelf-archived">
              <div className="shelf-section-head">
                <div className="shelf-section-title-wrap">
                  <h2>已归档</h2>
                  <span className="muted small">
                    归档可随时恢复；确认不再需要时，可在卡片菜单里彻底删除（不可撤销）
                  </span>
                </div>
                <button
                  type="button"
                  className="ghost danger-text small shelf-purge-all-btn"
                  onClick={startPurgeAll}
                >
                  🗑️ 一键清除全部已归档
                </button>
              </div>
              <div className="shelf-grid">
                {archived.map((book) => (
                  <BookCard
                    key={book.id}
                    book={book}
                    busy={busy}
                    menuOpen={menuFor === book.id}
                    onToggleMenu={() => setMenuFor(menuFor === book.id ? null : book.id)}
                    onOpen={() => onOpen(book)}
                    onContinue={() => onContinue(book)}
                    onRename={() => startRename(book)}
                    onExport={() => onExport(book.id)}
                    onStatus={() => undefined}
                    onArchive={() => undefined}
                    onRestore={() =>
                      act(book, "restore", () => api.restoreProject(book.id))
                    }
                    onPurge={() => startPurge(book)}
                  />
                ))}
              </div>
            </section>
          )}

          {active.length === 0 && archived.length === 0 && (
            <Empty>没有匹配的书，试试放宽筛选。</Empty>
          )}
        </>
      ) : (
        <div className="shelf-table-wrapper">
          {status === "archived" && archived.length > 0 && (
            <div className="shelf-table-batch-bar">
              <span className="muted small">当前显示 {archived.length} 本已归档书籍</span>
              <button
                type="button"
                className="ghost danger-text small shelf-purge-all-btn"
                onClick={startPurgeAll}
              >
                🗑️ 一键清除全部已归档
              </button>
            </div>
          )}
          <table className="shelf-table">
          <thead>
            <tr>
              <th>书名</th>
              <th>状态</th>
              <th>当前章</th>
              <th className="num">字数</th>
              <th>版本</th>
              <th>最后编辑</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {books.map((book) => (
              <tr key={book.id}>
                <td>
                  <button className="shelf-link" onClick={() => onOpen(book)}>
                    {book.title}
                  </button>
                  <div className="muted small shelf-cell-sub">{book.one_liner}</div>
                </td>
                <td>
                  <Badge tone={shelfTone(book.status)}>{book.status_label}</Badge>
                </td>
                <td>
                  {book.current_chapter_no
                    ? `第 ${book.current_chapter_no} 章 ${book.current_chapter_title ?? ""}`
                    : "—"}
                </td>
                <td className="num">{book.word_count.toLocaleString()}</td>
                <td className="muted small">
                  v{book.state_version} · #{book.current_branch}
                </td>
                <td className="muted small">{formatTime(book.updated_at)}</td>
                <td>
                  {book.status === "archived" ? (
                    <div className="shelf-row-actions">
                      <button
                        className="ghost"
                        onClick={() => act(book, "restore", () => api.restoreProject(book.id))}
                        disabled={busy === `restore:${book.id}`}
                      >
                        恢复
                      </button>
                      <button
                        className="ghost danger-text"
                        onClick={() => startPurge(book)}
                      >
                        彻底删除
                      </button>
                    </div>
                  ) : (
                    <button
                      className="ghost"
                      onClick={() => onContinue(book)}
                      disabled={busy === `continue:${book.id}`}
                    >
                      继续写作
                    </button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
        </div>
      )}

      {renaming && (
        <div className="modal-backdrop" onClick={() => setRenaming(null)}>
          <div className="modal shelf-dialog" onClick={(event) => event.stopPropagation()}>
            <h3>重命名</h3>
            <p className="muted small">只改书名，不动任何内容、状态或版本。</p>
            <input
              autoFocus
              value={renameValue}
              maxLength={200}
              onChange={(event) => setRenameValue(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter") submitRename();
                if (event.key === "Escape") setRenaming(null);
              }}
            />
            <div className="shelf-dialog-actions">
              <button className="ghost" onClick={() => setRenaming(null)}>
                取消
              </button>
              <button className="primary" onClick={submitRename}>
                保存
              </button>
            </div>
          </div>
        </div>
      )}

      {archiving && (
        <div className="modal-backdrop" onClick={() => setArchiving(null)}>
          <div className="modal shelf-dialog" onClick={(event) => event.stopPropagation()}>
            <h3>归档《{archiving.title}》</h3>
            <ul className="shelf-impact">
              <li>本书从书架主列表移入「已归档」分区</li>
              <li>工作台入口关闭，已产生的 Delta、正文版本与审计链全部保留</li>
              <li>可随时「从归档恢复」，恢复到{archiving.current_plan_version_id ? "连载中" : "立项中"}</li>
            </ul>
            <p className="muted small">
              归档只是移出主列表，随时可以恢复。若确认这本书再也不会用到，归档后可在
              「已归档」分区里彻底删除——那一步不可撤销，需要回填书名确认。
            </p>
            <div className="shelf-dialog-actions">
              <button className="ghost" onClick={() => setArchiving(null)}>
                取消
              </button>
              <button className="primary" onClick={confirmArchive}>
                归档
              </button>
            </div>
          </div>
        </div>
      )}
      {purging && (
        <div
          className="modal-backdrop"
          onClick={() => {
            if (!purgeBusy) setPurging(null);
          }}
        >
          <div
            className="modal shelf-dialog shelf-purge"
            onClick={(event) => event.stopPropagation()}
          >
            <h3>彻底删除《{purging.title}》</h3>

            <div className="check-banner check-bad">
              <strong>这一步不可撤销。</strong>
              <span>
                没有回收站，也没有二次恢复入口。正文、状态链、版本与全部计划会一起消失。
              </span>
            </div>

            <ul className="shelf-impact">
              <li>
                {purging.chapter_count} 章正文 · 约 {purging.word_count.toLocaleString()} 字
              </li>
              <li>当前状态链 v{purging.state_version}，含全部 Delta 与快照</li>
              <li>场景与拍的规划、角色、小说圣经、伏笔与时间线</li>
              <li className="shelf-impact-keep">
                模型成本账与产品埋点会保留，但不再关联这本书
              </li>
            </ul>

            <label className="muted small" htmlFor="purge-confirm">
              请输入书名确认：
              <code className="shelf-purge-title">{purging.title}</code>
            </label>
            <input
              id="purge-confirm"
              autoFocus
              value={purgeInput}
              placeholder={purging.title}
              disabled={purgeBusy}
              onChange={(event) => setPurgeInput(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter") confirmPurge();
                if (event.key === "Escape" && !purgeBusy) setPurging(null);
              }}
            />
            {purgeInput.trim() !== "" && purgeInput.trim() !== purging.title.trim() && (
              <p className="muted small shelf-purge-hint">书名不一致，按钮保持禁用。</p>
            )}

            <div className="shelf-dialog-actions">
              <button
                className="ghost"
                onClick={() => setPurging(null)}
                disabled={purgeBusy}
              >
                取消
              </button>
              <button
                className="primary danger-btn"
                onClick={confirmPurge}
                disabled={!purgeReady}
              >
                {purgeBusy ? <Spinner label="正在删除…" /> : "确认彻底删除"}
              </button>
            </div>
          </div>
        </div>
      )}
      {purgingAll && (
        <div
          className="modal-backdrop"
          onClick={() => {
            if (!purgeAllBusy) setPurgingAll(false);
          }}
        >
          <div
            className="modal shelf-dialog shelf-purge"
            onClick={(event) => event.stopPropagation()}
          >
            <h3>彻底清除全部已归档书籍（共 {archived.length} 本）</h3>

            <div className="check-banner check-bad">
              <strong>这一步不可撤销。</strong>
              <span>
                没有回收站，也没有二次恢复入口。这 {archived.length} 本书的所有正文、状态链、版本与全部计划会一起彻底消失。
              </span>
            </div>

            <div className="shelf-purge-all-booklist">
              <div className="muted small">将删除的书籍清单：</div>
              <ul>
                {archived.map((b) => (
                  <li key={b.id}>
                    《{b.title}》· {b.chapter_count} 章 · 约 {b.word_count.toLocaleString()} 字
                  </li>
                ))}
              </ul>
            </div>

            <label className="muted small" htmlFor="purge-all-confirm">
              请在下方完整输入：
              <code className="shelf-purge-title">确认删除全部书籍</code>
            </label>
            <input
              id="purge-all-confirm"
              autoFocus
              value={purgeAllInput}
              placeholder="确认删除全部书籍"
              disabled={purgeAllBusy}
              onChange={(event) => setPurgeAllInput(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Enter") void confirmPurgeAll();
                if (event.key === "Escape" && !purgeAllBusy) setPurgingAll(false);
              }}
            />
            {purgeAllInput.trim() !== "" &&
              purgeAllInput.trim() !== "确认删除全部书籍" && (
                <p className="muted small shelf-purge-hint">
                  文字不一致，按钮保持禁用。
                </p>
              )}

            <div className="shelf-dialog-actions">
              <button
                type="button"
                className="ghost"
                onClick={() => setPurgingAll(false)}
                disabled={purgeAllBusy}
              >
                取消
              </button>
              <button
                type="button"
                className="primary danger-btn"
                onClick={confirmPurgeAll}
                disabled={!purgeAllReady}
              >
                {purgeAllBusy ? (
                  <Spinner label="正在清空…" />
                ) : (
                  "确认彻底清除全部已归档书籍"
                )}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

function BookCard({
  book,
  busy,
  menuOpen,
  onToggleMenu,
  onOpen,
  onContinue,
  onRename,
  onExport,
  onStatus,
  onArchive,
  onRestore,
  onPurge,
}: {
  book: ShelfBook;
  busy: string | null;
  menuOpen: boolean;
  onToggleMenu: () => void;
  onOpen: () => void;
  onContinue: () => void;
  onRename: () => void;
  onExport: () => void;
  onStatus: (next: "paused" | "serializing" | "finished") => void;
  onArchive: () => void;
  onRestore?: () => void;
  onPurge?: () => void;
}) {
  const archived = book.status === "archived";
  const planning = book.status === "planning";
  const working = busy?.endsWith(book.id) ?? false;

  return (
    <article className={`shelf-card ${archived ? "shelf-card-archived" : ""}`}>
      <div className="shelf-card-top">
        <div className="shelf-tags">
          <span className="shelf-tag">{book.genre_name ?? book.genre_primary ?? "未分类"}</span>
          {book.platform_name && <span className="shelf-tag">{book.platform_name}</span>}
        </div>
        <Badge tone={shelfTone(book.status)}>
          {planning && book.setup_step
            ? `立项中 · ${stepTitle(book.setup_step) ?? "小说设定"}`
            : book.status_label}
        </Badge>
      </div>

      <button
        className="shelf-card-title"
        onClick={planning ? onContinue : onOpen}
        title={planning ? "继续建书" : "打开工作台"}
      >
        {book.title}
      </button>
      <p className="shelf-card-line">{book.one_liner}</p>

      <div className="shelf-card-meta">
        <span>
          {book.current_chapter_no
            ? `第 ${book.current_chapter_no} 章 · ${book.current_chapter_title ?? "未命名"}`
            : "尚无章节"}
        </span>
        <span>{book.word_count.toLocaleString()} 字</span>
      </div>
      <div className="shelf-card-meta">
        <span>
          v{book.state_version} · 分支 #{book.current_branch}
        </span>
        <span>{formatTime(book.updated_at)}</span>
      </div>

      {book.overdue_foreshadows > 0 && (
        <div className="shelf-health" title="超过承诺回收章节仍未回收的伏笔">
          {book.overdue_foreshadows} 条伏笔逾期
        </div>
      )}

      <div className="shelf-card-actions">
        {archived ? (
          <button className="ghost" onClick={onRestore} disabled={working}>
            从归档恢复
          </button>
        ) : (
          <button className="primary" onClick={onContinue} disabled={working}>
            {planning
              ? `继续建书 · ${stepTitle(book.setup_step) ?? "小说设定"}`
              : "继续写作"}
          </button>
        )}
        <div className="shelf-menu-wrap">
          <button className="ghost icon-btn" onClick={onToggleMenu} title="更多操作">
            ⋯
          </button>
          {menuOpen && (
            <div className="shelf-menu">
              <button onClick={planning ? onContinue : onOpen}>
                {planning ? "继续建书" : "打开"}
              </button>
              {!archived && <button onClick={onRename}>重命名</button>}
              <button onClick={onExport}>导出</button>
              {!archived && book.status === "serializing" && (
                <button onClick={() => onStatus("paused")}>暂停连载</button>
              )}
              {!archived && book.status === "paused" && (
                <button onClick={() => onStatus("serializing")}>恢复连载</button>
              )}
              {!archived && (book.status === "serializing" || book.status === "paused") && (
                <button onClick={() => onStatus("finished")}>标记完结</button>
              )}
              {!archived && <button onClick={onArchive}>归档</button>}
              {archived && onRestore && <button onClick={onRestore}>从归档恢复</button>}
              {archived && onPurge && (
                <button className="shelf-menu-danger" onClick={onPurge}>
                  彻底删除…
                </button>
              )}
            </div>
          )}
        </div>
      </div>
    </article>
  );
}
