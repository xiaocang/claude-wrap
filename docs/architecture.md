可以，约束改成：**内部只启动 `claude` 交互式 TUI，绝不调用 `claude -p`，对外模拟 `-p --output-format json|stream-json`。**

我建议的核心方案是：

```text
外部 claude-wrap -p 接口
        |
        v
Wrapper Supervisor
        |
        +-- PTY 驱动交互式 Claude TUI
        |
        +-- Hook Event Bus，机器可读控制信号
        |
        +-- Transcript Reader，最终结果真相
        |
        +-- Terminal Screen Diff，实时 delta 兜底
        |
        v
对外输出 text / json / stream-json
```

关键点：**不要只靠解析 TUI 画面。** TUI 画面用于实时 streaming，hooks 和 transcript 用于确认“提交成功、权限等待、工具调用、停止、最终回答”。Claude Code 的 hooks 可以在 `Notification`、`PermissionRequest`、`Stop` 等生命周期点触发，并把 JSON 上下文传给 hook 程序；`Stop` 事件里有 `last_assistant_message` 和 `transcript_path`，这正好可以作为最终结果的权威来源。([Claude][1])

---

## 1. 总体架构

```text
claude-wrap -p "..." --output-format stream-json
        |
        v
Request
  request_id
  cwd
  prompt
  model
  permission_policy
  output_format
        |
        v
Session Manager
  session_id -> ClaudeTuiWorker
        |
        v
ClaudeTuiWorker
  node-pty spawn("claude", ...)
  注入 wrapper settings / hooks
  通过 bracketed paste 提交 prompt
  通过 hook bus 接收机器事件
  通过 xterm-headless/pyte 解析屏幕
        |
        v
JsonStreamEncoder
  输出 NDJSON
```

每个 `ClaudeTuiWorker` 管一个真实交互式 Claude Code 进程。一个 worker 同一时间只跑一个请求。需要并发就开多个 worker，不要在同一个 TUI 里交错多个请求。

---

## 2. 启动方式

内部启动的是交互式模式：

```bash
claude \
  --settings /tmp/claude-wrap/settings.req_123.json \
  --model sonnet \
  --permission-mode default \
  --tools "Read,Grep,Glob,Bash,Edit,Write"
```

这里没有 `-p`。

`--settings` 可以传设置 JSON 文件或内联 JSON，`--permission-mode` 可以指定权限模式，`--model` 可以指定模型，`--tools` 可以限制工具集，这些都可以用于交互式 session 的启动参数。([Claude][2])

为了不污染用户项目，wrapper 每次创建临时 settings 文件，里面只挂自己的 hooks：

```json
{
  "hooks": {
    "SessionStart": [
      {
        "matcher": "startup|resume",
        "hooks": [
          {
            "type": "command",
            "command": "node /path/to/claude-wrap-hook.js session-start"
          }
        ]
      }
    ],
    "UserPromptSubmit": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "node /path/to/claude-wrap-hook.js user-prompt-submit"
          }
        ]
      }
    ],
    "Notification": [
      {
        "matcher": "permission_prompt|idle_prompt",
        "hooks": [
          {
            "type": "command",
            "command": "node /path/to/claude-wrap-hook.js notification"
          }
        ]
      }
    ],
    "PermissionRequest": [
      {
        "matcher": "*",
        "hooks": [
          {
            "type": "command",
            "command": "node /path/to/claude-wrap-hook.js permission-request"
          }
        ]
      }
    ],
    "PreToolUse": [
      {
        "matcher": "*",
        "hooks": [
          {
            "type": "command",
            "command": "node /path/to/claude-wrap-hook.js pre-tool-use"
          }
        ]
      }
    ],
    "PostToolUse": [
      {
        "matcher": "*",
        "hooks": [
          {
            "type": "command",
            "command": "node /path/to/claude-wrap-hook.js post-tool-use"
          }
        ]
      }
    ],
    "Stop": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "node /path/to/claude-wrap-hook.js stop"
          }
        ]
      }
    ],
    "StopFailure": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "node /path/to/claude-wrap-hook.js stop-failure"
          }
        ]
      }
    ]
  }
}
```

hooks 是定义在 settings JSON 中的，结构是事件名、matcher、handler 三层；hook 事件会把 JSON 输入传给你的命令，适合做机器可读的控制平面。([Claude][1])

---

## 3. 为什么要 hooks + PTY 一起用

只解析 PTY 屏幕有几个问题：

```text
1. TUI 会重绘，原始 stdout 不是 append-only。
2. spinner、状态栏、权限弹窗会污染输出。
3. 工具调用区域可能折叠、展开、重排。
4. 长输出可能滚出屏幕。
5. 版本升级后 UI 文案可能变。
```

所以分工应该是：

```text
PTY screen diff:
  生成实时 text_delta，给 stream-json 用。

Hook bus:
  判断 prompt 是否提交成功。
  判断是否等待权限。
  记录工具调用。
  判断 Claude 是否停止。
  捕获 StopFailure。

Transcript / Stop hook:
  取最终 last_assistant_message，作为 result 的唯一权威文本。
```

`Notification` hook 能区分 `permission_prompt` 和 `idle_prompt`，`PermissionRequest` hook 能在权限弹窗出现时 allow/deny，`Stop` hook 能拿到最后一条 assistant message。([Claude][1])

---

## 4. 对外接口

保持类似 `claude -p`：

```bash
claude-wrap -p "解释这个项目" --output-format text

claude-wrap -p "解释这个项目" --output-format json

claude-wrap -p "解释这个项目" --output-format stream-json

cat prompt.md | claude-wrap -p --output-format stream-json
```

内部全走：

```text
node-pty spawn("claude", argsWithoutPrintMode)
```

对外 `stream-json` 建议用 NDJSON：

```jsonl
{"type":"system","subtype":"init","request_id":"req_123","session_id":"sess_abc","engine":"tui"}
{"type":"stream_event","request_id":"req_123","event":{"type":"content_block_delta","delta":{"type":"text_delta","text":"正在分析"}}}
{"type":"tool_use","request_id":"req_123","tool_name":"Read","tool_input":{"file_path":"package.json"}}
{"type":"tool_result","request_id":"req_123","tool_name":"Read","ok":true}
{"type":"result","request_id":"req_123","subtype":"success","result":"最终完整回答","duration_ms":18420}
```

为了兼容调用方，可以提供两种模式：

```text
--schema wrapper
  使用 wrapper 自己的稳定 schema。

--schema claude-compatible
  字段尽量贴近 claude -p stream-json，但明确标记 source=tui_synthesized。
```

由于 TUI 本身不是官方 JSON 协议，`claude-compatible` 只能做到“行为类似”，不能承诺事件和官方 `-p --output-format stream-json` 完全一致。

---

## 5. Prompt 注入方式

每次请求加随机 request marker：

```text
<CLAUDE_WRAP_REQUEST id="req_123">

你正在被一个 CLI wrapper 调用。
请完成用户任务。
最终回答必须包在下面两个标记之间：

<<<CLAUDE_WRAP_BEGIN:req_123>>>
...你的最终回答...
<<<CLAUDE_WRAP_END:req_123>>>

不要在正文其他位置重复这些标记。

用户任务如下：

{user_prompt}

</CLAUDE_WRAP_REQUEST>
```

随机 ID 用 UUID 或 128-bit random，防止用户 prompt 中碰撞。

PTY 写入时使用 bracketed paste：

```ts
function pasteIntoTui(pty: IPty, text: string) {
  const start = "\x1b[200~";
  const end = "\x1b[201~";
  pty.write(start + text.replace(/\r/g, "") + end + "\r");
}
```

对于超大 prompt，建议写入临时文件，再提交短 prompt：

```text
请读取这个文件作为用户任务内容：
/tmp/claude-wrap/req_123/prompt.md

然后按 wrapper 标记输出最终回答。
```

这样比把几百 KB 文本直接 paste 到 TUI 更稳定。

---

## 6. 完成检测

不要只靠 marker。完成条件建议是：

```text
Stop hook 收到当前 request 的 last_assistant_message
AND 看到 begin/end marker，或允许 marker 缺失兜底
AND PTY 最近 500ms 到 1500ms 没有新屏幕变化
```

最终结果优先级：

```text
1. Stop hook 的 last_assistant_message 中 begin/end 之间的内容。
2. transcript_path 里最后一条 assistant message。
3. 屏幕 buffer 中 begin/end 之间的内容。
4. 屏幕最近 assistant 区域全文，标记 degraded=true。
```

Stop hook 输入示例包含 `session_id`、`transcript_path`、`cwd`、`permission_mode`、`hook_event_name`、`last_assistant_message`。这比从 TUI 画面里猜“最后回答是什么”稳定很多。([Claude][1])

---

## 7. 实时 streaming 的实现

用终端仿真器解析 PTY 数据：

```text
PTY raw bytes
  -> xterm-headless / pyte
  -> virtual screen buffer
  -> extract text between BEGIN/END marker
  -> diff previous snapshot
  -> emit text_delta
```

Node 推荐：

```text
node-pty
@xterm/headless
@xterm/addon-serialize
strip-ansi，兜底
```

Python 推荐：

```text
pexpect
pyte
asyncio
```

增量算法：

```ts
class DeltaSynthesizer {
  private last = "";

  update(next: string): string | null {
    if (!next) return null;

    if (next.startsWith(this.last)) {
      const delta = next.slice(this.last.length);
      this.last = next;
      return delta || null;
    }

    // TUI 重绘、折行变化、内容回退。
    // 这里不能乱发重复 delta。
    this.last = next;
    return null;
  }
}
```

为了保证最终结果正确，stream 过程中只把 delta 当“预览”。最后 `result` 事件一定用 Stop hook 或 transcript 的最终文本覆盖。

---

## 8. 权限处理

PTY 里最容易卡住的是权限弹窗。这里不要按屏幕文案猜按钮，用 `PermissionRequest` hook 处理。

策略分三档：

```text
deny
  默认拒绝所有需要权限的工具调用。

allow_readonly
  自动允许 Read/Grep/Glob。
  Bash/Edit/Write 等发 permission_request 事件或拒绝。

policy
  根据用户配置的 allow/deny 规则决策。
```

`PermissionRequest` hook 可以返回 allow/deny 决策。官方 schema 里 `behavior: "allow"` 表示允许，`behavior: "deny"` 表示拒绝，deny 时可以带 message 和 interrupt。([Claude][1])

示例 hook 输出：

```json
{
  "hookSpecificOutput": {
    "hookEventName": "PermissionRequest",
    "decision": {
      "behavior": "deny",
      "message": "Blocked by claude-wrap permission policy",
      "interrupt": true
    }
  }
}
```

对于非交互式外部接口，建议默认不要弹给用户选择。更像 `-p` 的行为是：权限不足就输出 error event，然后结束。

---

## 9. Hook side-channel

hook 命令不能把日志乱写 stdout，因为某些 hook 的 stdout 会被 Claude Code 解释为决策 JSON。更稳的是用 side-channel：

```text
hook stdin JSON
  -> claude-wrap-hook.js
  -> Unix domain socket / named pipe / localhost HTTP
  -> Wrapper Supervisor
```

环境变量：

```bash
CLAUDE_WRAP_REQUEST_ID=req_123
CLAUDE_WRAP_SOCKET=/tmp/claude-wrap/req_123.sock
CLAUDE_WRAP_POLICY=allow_readonly
```

hook helper 伪代码：

```ts
import fs from "node:fs";
import net from "node:net";

async function readStdin(): Promise<string> {
  return await new Promise((resolve) => {
    let s = "";
    process.stdin.setEncoding("utf8");
    process.stdin.on("data", (d) => (s += d));
    process.stdin.on("end", () => resolve(s));
  });
}

function sendToSupervisor(event: any): Promise<any> {
  return new Promise((resolve, reject) => {
    const sock = process.env.CLAUDE_WRAP_SOCKET!;
    const client = net.createConnection(sock);

    let buf = "";
    client.on("connect", () => {
      client.write(JSON.stringify(event) + "\n");
    });

    client.on("data", (d) => {
      buf += d.toString("utf8");
    });

    client.on("end", () => {
      try {
        resolve(buf.trim() ? JSON.parse(buf) : {});
      } catch (e) {
        reject(e);
      }
    });

    client.on("error", reject);
  });
}

const kind = process.argv[2];
const input = JSON.parse(await readStdin());

const response = await sendToSupervisor({
  kind,
  request_id: process.env.CLAUDE_WRAP_REQUEST_ID,
  hook: input
});

if (kind === "permission-request") {
  if (response.behavior === "allow") {
    process.stdout.write(JSON.stringify({
      hookSpecificOutput: {
        hookEventName: "PermissionRequest",
        decision: {
          behavior: "allow"
        }
      }
    }));
    process.exit(0);
  }

  process.stdout.write(JSON.stringify({
    hookSpecificOutput: {
      hookEventName: "PermissionRequest",
      decision: {
        behavior: "deny",
        message: response.message ?? "Denied by wrapper policy",
        interrupt: true
      }
    }
  }));
  process.exit(0);
}

process.exit(0);
```

---

## 10. Worker 状态机

```text
STARTING
  spawn claude TUI
  等待 SessionStart hook 或 ready screen

READY
  可以提交一个 request

SUBMITTING
  paste framed prompt
  等待 UserPromptSubmit hook

RUNNING
  屏幕 diff 输出 text_delta
  hook bus 输出 tool_use/tool_result

PERMISSION_WAIT
  PermissionRequest hook 决策
  或向外部输出 permission_request

STOPPING
  收到 Stop hook
  提取 last_assistant_message
  等 terminal idle

DONE
  输出 result
  回到 READY 或退出

DIRTY
  prompt 提交失败、屏幕错乱、hook 丢失、Ctrl+C 后状态不确定

EXITED
  子进程退出
```

取消和恢复：

```text
soft cancel:
  发送 Ctrl+C

hard cancel:
  Ctrl+C 后等待几秒
  仍未停止就 kill PTY

redraw:
  发送 Ctrl+L

exit:
  发送 Ctrl+D
```

Claude Code 交互模式里 `Ctrl+C` 用于取消当前输入或生成，`Ctrl+D` 退出 session，`Ctrl+L` 强制重绘屏幕，这些都可以作为 wrapper 的恢复手段。([Claude][3])

---

## 11. Node.js 核心骨架

```ts
import pty from "node-pty";
import { randomUUID } from "node:crypto";
import { EventEmitter } from "node:events";
import net from "node:net";
import fs from "node:fs/promises";
import path from "node:path";

type OutputEvent = Record<string, unknown>;

type RunOptions = {
  cwd: string;
  model?: string;
  permissionMode?: "default" | "acceptEdits" | "plan" | "auto" | "dontAsk" | "bypassPermissions";
  tools?: string;
  outputFormat: "text" | "json" | "stream-json";
  timeoutMs?: number;
};

export class ClaudeTuiWorker extends EventEmitter {
  private proc?: pty.IPty;
  private busy = false;
  private activeRequestId?: string;
  private latestScreenText = "";
  private finalMessage?: string;
  private transcriptPath?: string;
  private server?: net.Server;

  constructor(private baseDir: string) {
    super();
  }

  async start(opts: RunOptions) {
    const requestId = randomUUID();
    this.activeRequestId = requestId;

    const runtimeDir = path.join(this.baseDir, requestId);
    await fs.mkdir(runtimeDir, { recursive: true });

    const socketPath = path.join(runtimeDir, "hook.sock");
    await this.startHookServer(socketPath);

    const settingsPath = path.join(runtimeDir, "settings.json");
    await fs.writeFile(
      settingsPath,
      JSON.stringify(makeSettings(), null, 2),
      "utf8"
    );

    const args = [
      "--settings", settingsPath
    ];

    if (opts.model) {
      args.push("--model", opts.model);
    }

    if (opts.permissionMode) {
      args.push("--permission-mode", opts.permissionMode);
    }

    if (opts.tools) {
      args.push("--tools", opts.tools);
    }

    this.proc = pty.spawn("claude", args, {
      name: "xterm-256color",
      cols: 200,
      rows: 60,
      cwd: opts.cwd,
      env: {
        ...process.env,
        TERM: "xterm-256color",
        NO_COLOR: "1",
        FORCE_COLOR: "0",
        CLAUDE_WRAP_REQUEST_ID: requestId,
        CLAUDE_WRAP_SOCKET: socketPath
      }
    });

    this.proc.onData((data) => {
      this.onPtyData(data);
    });

    this.proc.onExit(({ exitCode }) => {
      this.emitEvent({
        type: "error",
        subtype: "process_exit",
        request_id: this.activeRequestId,
        exit_code: exitCode
      });
    });

    this.emitEvent({
      type: "system",
      subtype: "init",
      request_id: requestId,
      engine: "tui"
    });

    return requestId;
  }

  async run(prompt: string, opts: RunOptions): Promise<string> {
    if (this.busy) throw new Error("worker busy");
    this.busy = true;

    const requestId = this.activeRequestId ?? await this.start(opts);

    const begin = `<<<CLAUDE_WRAP_BEGIN:${requestId}>>>`;
    const end = `<<<CLAUDE_WRAP_END:${requestId}>>>`;

    const framedPrompt = [
      `<CLAUDE_WRAP_REQUEST id="${requestId}">`,
      ``,
      `请完成用户任务。最终回答必须包在这两个标记之间：`,
      begin,
      `...最终回答...`,
      end,
      ``,
      `用户任务：`,
      prompt,
      ``,
      `</CLAUDE_WRAP_REQUEST>`
    ].join("\n");

    this.paste(framedPrompt);

    const startedAt = Date.now();

    return await new Promise((resolve, reject) => {
      const timeout = setTimeout(() => {
        this.busy = false;
        this.emitEvent({
          type: "error",
          subtype: "timeout",
          request_id: requestId
        });
        reject(new Error("Claude TUI timeout"));
      }, opts.timeoutMs ?? 10 * 60_000);

      const onStop = () => {
        clearTimeout(timeout);

        const raw = this.finalMessage ?? this.latestScreenText;
        const result = extractBetween(raw, begin, end) ?? raw;

        this.emitEvent({
          type: "result",
          subtype: "success",
          request_id: requestId,
          result,
          transcript_path: this.transcriptPath,
          duration_ms: Date.now() - startedAt
        });

        this.busy = false;
        this.off("stop", onStop);
        resolve(result);
      };

      this.on("stop", onStop);
    });
  }

  private paste(text: string) {
    if (!this.proc) throw new Error("PTY not started");

    const start = "\x1b[200~";
    const end = "\x1b[201~";
    this.proc.write(start + text.replace(/\r/g, "") + end + "\r");
  }

  private onPtyData(data: string) {
    // 生产版应该接 @xterm/headless。
    // MVP 可先 strip ANSI + buffer，但稳定性会弱。
    const plain = stripAnsiRough(data);
    this.latestScreenText += plain;

    const requestId = this.activeRequestId;
    if (!requestId) return;

    const begin = `<<<CLAUDE_WRAP_BEGIN:${requestId}>>>`;
    const end = `<<<CLAUDE_WRAP_END:${requestId}>>>`;

    const partial = extractBetween(this.latestScreenText, begin, end);
    if (partial) {
      this.emitDelta(requestId, partial);
    }
  }

  private lastDeltaText = "";

  private emitDelta(requestId: string, current: string) {
    if (current.startsWith(this.lastDeltaText)) {
      const delta = current.slice(this.lastDeltaText.length);
      this.lastDeltaText = current;

      if (delta) {
        this.emitEvent({
          type: "stream_event",
          request_id: requestId,
          event: {
            type: "content_block_delta",
            delta: {
              type: "text_delta",
              text: delta
            }
          }
        });
      }
    } else {
      this.lastDeltaText = current;
    }
  }

  private async startHookServer(socketPath: string) {
    this.server = net.createServer((conn) => {
      let buf = "";

      conn.on("data", (d) => {
        buf += d.toString("utf8");
      });

      conn.on("end", () => {
        const msg = JSON.parse(buf.trim());
        const response = this.onHookMessage(msg);
        conn.end(JSON.stringify(response ?? {}) + "\n");
      });
    });

    await new Promise<void>((resolve) => {
      this.server!.listen(socketPath, resolve);
    });
  }

  private onHookMessage(msg: any): any {
    const hook = msg.hook;
    const requestId = msg.request_id;

    switch (msg.kind) {
      case "session-start":
        this.transcriptPath = hook.transcript_path;
        this.emitEvent({
          type: "system",
          subtype: "session_start",
          request_id: requestId,
          session_id: hook.session_id,
          transcript_path: hook.transcript_path
        });
        return {};

      case "user-prompt-submit":
        this.emitEvent({
          type: "system",
          subtype: "prompt_submitted",
          request_id: requestId
        });
        return {};

      case "notification":
        this.emitEvent({
          type: "notification",
          request_id: requestId,
          notification_type: hook.notification_type,
          message: hook.message
        });
        return {};

      case "permission-request":
        this.emitEvent({
          type: "permission_request",
          request_id: requestId,
          tool_name: hook.tool_name,
          tool_input: hook.tool_input
        });

        return decidePermission(hook);

      case "pre-tool-use":
        this.emitEvent({
          type: "tool_use",
          request_id: requestId,
          tool_name: hook.tool_name,
          tool_input: hook.tool_input
        });
        return {};

      case "post-tool-use":
        this.emitEvent({
          type: "tool_result",
          request_id: requestId,
          tool_name: hook.tool_name,
          ok: true
        });
        return {};

      case "stop":
        this.finalMessage = hook.last_assistant_message;
        this.transcriptPath = hook.transcript_path;
        this.emit("stop");
        return {};

      case "stop-failure":
        this.emitEvent({
          type: "error",
          subtype: "stop_failure",
          request_id: requestId,
          error: hook.error,
          error_details: hook.error_details
        });
        return {};

      default:
        return {};
    }
  }

  private emitEvent(event: OutputEvent) {
    this.emit("event", event);
  }

  dispose() {
    this.proc?.kill();
    this.server?.close();
  }
}

function makeSettings() {
  const hook = "node /path/to/claude-wrap-hook.js";

  return {
    hooks: {
      SessionStart: [{ matcher: "startup|resume", hooks: [{ type: "command", command: `${hook} session-start` }] }],
      UserPromptSubmit: [{ hooks: [{ type: "command", command: `${hook} user-prompt-submit` }] }],
      Notification: [{ matcher: "permission_prompt|idle_prompt", hooks: [{ type: "command", command: `${hook} notification` }] }],
      PermissionRequest: [{ matcher: "*", hooks: [{ type: "command", command: `${hook} permission-request` }] }],
      PreToolUse: [{ matcher: "*", hooks: [{ type: "command", command: `${hook} pre-tool-use` }] }],
      PostToolUse: [{ matcher: "*", hooks: [{ type: "command", command: `${hook} post-tool-use` }] }],
      Stop: [{ hooks: [{ type: "command", command: `${hook} stop` }] }],
      StopFailure: [{ hooks: [{ type: "command", command: `${hook} stop-failure` }] }]
    }
  };
}

function extractBetween(text: string, begin: string, end: string): string | null {
  const i = text.indexOf(begin);
  if (i < 0) return null;

  const start = i + begin.length;
  const j = text.indexOf(end, start);

  if (j < 0) return text.slice(start);
  return text.slice(start, j);
}

function stripAnsiRough(s: string): string {
  return s.replace(/\x1B\[[0-?]*[ -/]*[@-~]/g, "");
}

function decidePermission(hook: any) {
  const readonlyTools = new Set(["Read", "Grep", "Glob", "LS"]);

  if (readonlyTools.has(hook.tool_name)) {
    return { behavior: "allow" };
  }

  return {
    behavior: "deny",
    message: `Denied by claude-wrap policy: ${hook.tool_name}`
  };
}
```

---

## 12. 对外 JSON 编码器

```ts
function writeEvent(event: any, outputFormat: "text" | "json" | "stream-json") {
  if (outputFormat === "stream-json") {
    process.stdout.write(JSON.stringify(event) + "\n");
    return;
  }

  if (outputFormat === "text") {
    if (
      event.type === "stream_event" &&
      event.event?.delta?.type === "text_delta"
    ) {
      process.stdout.write(event.event.delta.text);
    }

    return;
  }

  // json 模式只在最后输出 result。
  if (outputFormat === "json" && event.type === "result") {
    process.stdout.write(JSON.stringify(event, null, 2) + "\n");
  }
}
```

`json` 模式不要输出中间事件。`stream-json` 模式每个事件一行。`text` 模式只输出正文文本。

---

## 13. 关键工程细节

### TUI ready 检测

优先使用：

```text
SessionStart hook 收到
+
屏幕出现输入区
+
PTY 输出进入短暂静默窗口
```

单靠屏幕 prompt 文案容易受版本影响。hook 收到说明 Claude Code session 已经启动并加载 settings。
`resume` 场景下 hook 可能早于历史 transcript 渲染完成，所以 paste 前还要等 PTY quiet
interval；否则输入框尚未挂好时的 bracketed paste 可能被 TUI 吞掉。

### Prompt submit 检测

优先使用：

```text
UserPromptSubmit hook 收到当前 request marker
```

这可以判断 paste 是否真的被 Claude 接收。`UserPromptSubmit` hook 输入里包含用户提交的 prompt。([Claude][1])

### Streaming 准确性

实时 delta 来自 TUI screen diff，最终 result 来自 Stop hook。

因此最终事件建议带一个字段：

```json
{
  "type": "result",
  "result_source": "stop_hook",
  "stream_source": "tui_screen_diff"
}
```

这样调用方知道：delta 是实时预览，result 是权威结果。

### 长输出

设置终端：

```text
cols = 200
rows = 60
scrollback = 100000
```

用 headless terminal buffer 保存历史。最终结果仍然依赖 Stop hook。

### 屏幕错乱

恢复顺序：

```text
1. Ctrl+L redraw
2. 等待 screen stable
3. 仍失败则 Ctrl+C
4. 标记 worker dirty
5. kill 并重建 worker
```

### Session 复用

```text
没有 --session:
  每次请求新建 worker，用完退出。

有 --session:
  session_id -> worker 常驻。
  同一 session 串行执行。
```

### 超时

```text
submit_timeout:
  10s，等 UserPromptSubmit hook

first_token_timeout:
  60s，等第一段 TUI delta 或 tool event

overall_timeout:
  用户可配，默认 10 到 30 分钟

idle_after_stop:
  500ms 到 1500ms
```

---

## 14. MVP 落地顺序

第一版做这些就够：

```text
1. node-pty 启动 claude 交互式 TUI。
2. --settings 注入 hooks。
3. Unix socket 接收 hook 事件。
4. bracketed paste 提交 framed prompt。
5. Stop hook 拿 last_assistant_message。
6. 对外支持 text 和 json。
```

第二版加 stream：

```text
1. @xterm/headless 解析 PTY。
2. 用 begin/end marker 提取 assistant 区域。
3. diff 生成 text_delta。
4. 最终 result 用 Stop hook 覆盖。
```

第三版加权限和工具事件：

```text
1. PermissionRequest hook 实现 allow_readonly / deny / policy。
2. PreToolUse/PostToolUse 输出 tool_use/tool_result。
3. StopFailure 输出 error。
```

这个方案满足你的硬约束：**内部全程只跑交互式 Claude TUI，不调用 `claude -p`，对外仍然提供类似 `-p` 的 text/json/stream-json 接口。**

[1]: https://code.claude.com/docs/en/hooks "Hooks reference - Claude Code Docs"
[2]: https://code.claude.com/docs/zh-TW/cli-reference "CLI 參考 - Claude Code Docs"
[3]: https://code.claude.com/docs/en/interactive-mode "Interactive mode - Claude Code Docs"
