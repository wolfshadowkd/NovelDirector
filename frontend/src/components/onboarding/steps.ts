/**
 * 开书向导的步骤元数据：**只在这里定义一次**。
 *
 * 为什么不用数字给步骤编号：开书流程本身还在变（补充步骤可加可删、主流程
 * 可能重排）。数字一旦写进标题、阶段代码或正文引用，改一次顺序就要全仓库
 * 对号，而且总有一两处会漏。这里保留 `gate` 作为**内部**状态号（`setup_state.step`
 * 存的就是它，不能随手改），但作者看到的只有名称与状态圆点。
 */

export type Gate = 1 | 2 | 3 | 4 | 5 | 6 | 7;

export interface SetupStep {
  /** 内部 gate 号：与 `setup_state.step`、后端校验一一对应，不展示给作者。 */
  gate: Gate;
  /** 稳定标识：逻辑判断用，不展示。 */
  key:
    | "setup"
    | "kernel"
    | "opening"
    | "bible"
    | "expansion"
    | "contract"
    | "plan";
  title: string;
  hint: string;
  /** 标题栏上的文档图标：只有存在可审计文档版本的步骤才配。 */
  icon?: string;
  heading: string;
  desc: string;
  /** 主线步骤 vs 可选的补充入口。 */
  kind: "main" | "optional";
}

export const STEPS: SetupStep[] = [
  {
    gate: 1,
    key: "setup",
    title: "小说设定",
    hint: "创意与控制配置",
    heading: "小说设定（基础创意与创作控制）",
    desc: "设定故事脑洞创意、创作硬约束、投放平台、题材类型以及人称视角、体量规划与开局切入偏好。",
    kind: "main",
  },
  {
    gate: 2,
    key: "kernel",
    title: "故事内核",
    hint: "这本书是谁",
    icon: "🧬",
    heading: "故事内核 (Story Kernel)",
    desc: "基于小说设定提炼全书核心事实、主角行动目标与动机、核心矛盾、叙事引擎、读者承诺与戏剧回报。确认后进入小说圣经。",
    kind: "main",
  },
  {
    gate: 3,
    key: "opening",
    title: "开局设计",
    hint: "切入点",
    heading: "开局设计（从哪一刻开始）",
    desc: "按已确认的内核给出三个节奏不同的切入方式：只写从哪一刻开始、第一眼看到什么。选中一个再按开始，一次铺开故事圣经骨架与初始状态；不满意可以换一批，也可以自己写一句。看过结果点下一步，这版圣经即被确认，直接进入创作契约。",
    kind: "main",
  },
  {
    gate: 4,
    key: "bible",
    title: "故事圣经",
    hint: "复核骨架",
    icon: "📖",
    heading: "故事圣经复核 (Story Bible)",
    desc: "补充步骤：按选定的开局核对 t=0 在场的人物、开局地点与初始状态是否自洽。开局设计已经展示过同一份数据，这里只在你想逐条核对、重新生成初始状态时进来。",
    kind: "optional",
  },
  {
    gate: 5,
    key: "expansion",
    title: "圣经扩写",
    hint: "补齐细节",
    icon: "🌍",
    heading: "圣经扩写与终审 (Bible Expansion)",
    desc: "补充步骤：基于故事内核、t=0 骨架与初始状态，并发补齐世界规则与能力体系、外貌声线、势力场景、道具细节、三层揭示路径与常识基线。不跑也能建书——但契约与正文的硬门禁会薄很多。",
    kind: "optional",
  },
  {
    gate: 6,
    key: "contract",
    title: "创作契约",
    hint: "硬门禁与防OOC",
    heading: "创作契约（Story Contract v2.0）",
    desc: "将完整小说圣经与初始状态编译为时间线禁区、剧透锁与规则上限等硬约束，并提炼角色防 OOC 红线与文风防线。",
    kind: "main",
  },
  {
    gate: 7,
    key: "plan",
    title: "规划与建书",
    hint: "战略架构与章节路标",
    heading: "战略架构、章节路标与建书",
    desc: "推演全书因果链、单元剧情弧，以及每章里真实存在的岔口（Blueprint v3.0）。规划完成后自动受控增量同步圣经，并确定性初始化运行时状态机进入导演台。",
    kind: "main",
  },
];

/** 导航栏的主流程：设定 → 内核 → 开局设计 → 创作契约 → 规划建书。 */
export const RAIL_STEPS = STEPS.filter((step) => step.kind === "main");

/** 主线之外的补充入口：可选，不挡流程。 */
export const OPTIONAL_STEPS = STEPS.filter((step) => step.kind === "optional");

const TITLE_BY_GATE = new Map<number, string>(
  STEPS.map((step) => [step.gate, step.title]),
);

/**
 * 内部 gate 号 → 作者看得懂的名称。
 *
 * 书架、标题栏都只该显示这个值：`setup_state.step` 是内部号，直接印在界面上
 * 会和左侧只有 5 个主流程项的导航对不上。
 */
export function stepTitle(gate: number | null | undefined): string | null {
  if (!gate) return null;
  return TITLE_BY_GATE.get(gate) ?? null;
}
