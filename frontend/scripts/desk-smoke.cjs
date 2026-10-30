// Headless-Chrome CDP smoke test for the Director Desk.
// No dependencies: Node 22 has global fetch + WebSocket.
const { spawn } = require("node:child_process");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");

const CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome";
const PORT = 9333;
const URL = process.argv[2] || "http://localhost:5173";
const OUT = process.argv[3] || path.join(os.tmpdir(), "desk.png");

const profile = fs.mkdtempSync(path.join(os.tmpdir(), "cdp-profile-"));
const chrome = spawn(
  CHROME,
  [
    "--headless=new",
    `--remote-debugging-port=${PORT}`,
    `--user-data-dir=${profile}`,
    "--no-first-run",
    "--no-default-browser-check",
    "--disable-gpu",
    "--hide-scrollbars",
    "--window-size=1680,1400",
    "about:blank",
  ],
  { stdio: "ignore" },
);

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function waitForDevtools() {
  for (let i = 0; i < 60; i += 1) {
    try {
      const res = await fetch(`http://127.0.0.1:${PORT}/json/version`);
      if (res.ok) return;
    } catch {
      /* not up yet */
    }
    await sleep(250);
  }
  throw new Error("devtools never came up");
}

class Cdp {
  constructor(ws) {
    this.ws = ws;
    this.id = 0;
    this.pending = new Map();
    this.events = [];
    ws.addEventListener("message", (event) => {
      const msg = JSON.parse(event.data);
      if (msg.id && this.pending.has(msg.id)) {
        const { resolve, reject } = this.pending.get(msg.id);
        this.pending.delete(msg.id);
        if (msg.error) reject(new Error(JSON.stringify(msg.error)));
        else resolve(msg.result);
      } else if (msg.method) {
        this.events.push(msg);
      }
    });
  }

  send(method, params = {}) {
    const id = ++this.id;
    return new Promise((resolve, reject) => {
      this.pending.set(id, { resolve, reject });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }

  async eval(expression) {
    const result = await this.send("Runtime.evaluate", {
      expression,
      awaitPromise: true,
      returnByValue: true,
    });
    if (result.exceptionDetails) {
      throw new Error(
        result.exceptionDetails.exception?.description ||
          JSON.stringify(result.exceptionDetails),
      );
    }
    return result.result.value;
  }
}

(async () => {
  let code = 0;
  try {
    await waitForDevtools();
    const target = await (
      await fetch(`http://127.0.0.1:${PORT}/json/new?${encodeURIComponent(URL)}`, {
        method: "PUT",
      })
    ).json();
    const ws = new WebSocket(target.webSocketDebuggerUrl);
    await new Promise((resolve, reject) => {
      ws.addEventListener("open", resolve);
      ws.addEventListener("error", reject);
    });
    const cdp = new Cdp(ws);
    await cdp.send("Page.enable");
    await cdp.send("Runtime.enable");
    await cdp.send("Log.enable");
    await cdp.send("Emulation.setDeviceMetricsOverride", {
      width: 1680,
      height: 1400,
      deviceScaleFactor: 1,
      mobile: false,
    });

    // Collect console errors — a runtime crash is exactly what we want to catch.
    const errors = [];
    ws.addEventListener("message", (event) => {
      const msg = JSON.parse(event.data);
      if (msg.method === "Runtime.exceptionThrown") {
        errors.push(msg.params.exceptionDetails?.exception?.description ?? "exception");
      }
      if (msg.method === "Log.entryAdded" && msg.params.entry.level === "error") {
        errors.push(msg.params.entry.text);
      }
    });

    await sleep(2500);

    // 1. open the only project on the shelf
    const opened = await cdp.eval(`
      (() => {
        const cards = [...document.querySelectorAll('[class*="shelf"], article, .card')];
        const target = cards.find((el) => /末世|试作/.test(el.textContent || ''));
        if (!target) return 'no-project-card';
        target.click();
        return 'clicked';
      })()
    `);
    console.log("open project:", opened);
    await sleep(2500);

    // 2. switch to the director tab
    const tabbed = await cdp.eval(`
      (() => {
        const tab = [...document.querySelectorAll('button.tab')]
          .find((el) => (el.textContent || '').includes('导演台'));
        if (!tab) return 'no-director-tab';
        if (tab.disabled) return 'director-tab-disabled';
        tab.click();
        return 'clicked';
      })()
    `);
    console.log("open director tab:", tabbed);
    await sleep(4000);

    const summary = await cdp.eval(`
      (() => {
        const text = (sel) => (document.querySelector(sel)?.textContent || '').trim().slice(0, 120);
        return {
          columns: document.querySelectorAll('.desk-col').length,
          optionCards: document.querySelectorAll('.option-card').length,
          customCard: Boolean(document.querySelector('.custom-card')),
          goalTree: document.querySelectorAll('.goal-tree li').length,
          scriptScenes: document.querySelectorAll('.script-scene').length,
          roundBadge: text('.card-actions .badge'),
          sessionBar: text('.session-bar'),
          emptyStates: [...document.querySelectorAll('.empty')].map((el) => el.textContent.trim().slice(0, 60)),
          errorBoxes: [...document.querySelectorAll('.error-box')].map((el) => el.textContent.trim().slice(0, 160)),
          title: document.title,
        };
      })()
    `);
    console.log(JSON.stringify(summary, null, 2));
    if (errors.length) {
      console.log("CONSOLE ERRORS:", errors.slice(0, 5));
      code = 2;
    }

    const shot = await cdp.send("Page.captureScreenshot", {
      format: "png",
      captureBeyondViewport: true,
    });
    fs.writeFileSync(OUT, Buffer.from(shot.data, "base64"));
    console.log("screenshot:", OUT);
  } catch (err) {
    console.error("FAILED:", err.message);
    code = 1;
  } finally {
    chrome.kill("SIGKILL");
    await sleep(300);
    // Let Node flush stdout naturally instead of process.exit (which truncates pipes).
    process.exitCode = code;
  }
})();
