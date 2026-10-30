import { useCallback, useEffect, useMemo, useState } from "react";
import { api } from "../api";
import type { Genre, ShelfBook, ShelfSort, ShelfStatus, ShelfView } from "../types";
import { Badge, Empty, Spinner, errorText, formatTime } from "./ui";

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
                <h2>已归档</h2>
                <span className="muted small">
                  归档可随时恢复；为保证创作审计链完整，本产品不提供彻底删除
                </span>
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
                    <button
                      className="ghost"
                      onClick={() => act(book, "restore", () => api.restoreProject(book.id))}
                      disabled={busy === `restore:${book.id}`}
                    >
                      恢复
                    </button>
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
              为保证创作审计链完整，本产品不提供彻底删除。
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
            ? `立项中 · 第 ${book.setup_step} 步`
            : book.status_label}
        </Badge>
      </div>

      <button className="shelf-card-title" onClick={onOpen} title="打开工作台">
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
            {planning ? `继续建书 · 第 ${book.setup_step || 1} 步` : "继续写作"}
          </button>
        )}
        <div className="shelf-menu-wrap">
          <button className="ghost icon-btn" onClick={onToggleMenu} title="更多操作">
            ⋯
          </button>
          {menuOpen && (
            <div className="shelf-menu">
              <button onClick={onOpen}>打开</button>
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
            </div>
          )}
        </div>
      </div>
    </article>
  );
}
