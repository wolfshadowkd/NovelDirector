import React from "react";
import { createRoot } from "react-dom/client";
import { BibleCard } from "./components/BibleCard";
import type { NovelBibleV0 } from "./types";

const params = new URLSearchParams(window.location.search);
const flat = params.get("mode") === "all";
const phase = (params.get("phase") ?? "full") as "skeleton" | "full";
const projectId = params.get("edit") === "1" ? "harness" : undefined;

async function main() {
  const res = await fetch("/_harness_bible.json");
  const bible = (await res.json()) as NovelBibleV0;
  const root = createRoot(document.getElementById("root")!);
  root.render(
    <React.StrictMode>
      <BibleCard bible={bible} phase={phase} projectId={projectId} />
    </React.StrictMode>,
  );

  if (flat) {
    // 组件内部的「分页/平铺」是本地 state，没有 prop 能进来；这里点一下按钮，
    // 让截图覆盖所有分区（否则只截到「世界与法则」一页）。
    const tick = () => {
      const btn = Array.from(document.querySelectorAll("button")).find((el) =>
        (el.textContent ?? "").includes("平铺全文"),
      );
      if (btn) btn.click();
      else setTimeout(tick, 60);
    };
    setTimeout(tick, 60);
  }
}

void main();
