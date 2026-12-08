import {
  createAgentSession,
  DefaultResourceLoader,
  type ExtensionAPI,
  getAgentDir,
  SessionManager,
  SettingsManager,
} from "@earendil-works/pi-coding-agent";
import { Text } from "@earendil-works/pi-tui";
import { Type } from "typebox";

export default function (pi: ExtensionAPI) {
  pi.registerTool({
    name: "subagent",
    label: "subagent",
    description:
      "Delegate tasks to specialized subagents with isolated context.",
    promptSnippet:
      "Delegate tasks to specialized subagents with isolated context.",
    promptGuidelines:
      "Use subagent to delegate self-contained tasks that benefit from an isolated context window.",
    parameters: Type.Object({
      task: Type.String({
        description:
          "Purpose of spawning the subagent, under 20 words, for the human.",
      }),
      prompt: Type.String({
        description:
          "Fulll prompt given to the subagent. Plain task description. The subagent does not expand slash commands, skills or templates.",
      }),
      allowEmptyOutput: Type.Boolean({
        description:
          "Whether it is okay if subagent does not generate any output.",
      }),
      systemPrompt: Type.Optional(
        Type.String({
          description: "Replaces the subagent's discovered system prompt.",
        }),
      ),
    }),
    async execute(_toolCallId, params, signal, onUpdate, ctx) {
      if (!ctx.model) throw new Error("No model selected");

      const base = SettingsManager.create(ctx.cwd, getAgentDir(), {
        projectTrusted: ctx.isProjectTrusted(),
      });
      const settingsManager: SettingsManager = new Proxy(base, {
        get(target, prop) {
          if (prop === "getCompactionEnabled") return () => false;
          const value = Reflect.get(target, prop, target);
          return typeof value === "function"
            ? value.bind(settingsManager)
            : value;
        },
      });
      let resourceLoader;
      if (params.systemPrompt) {
        const loader = new DefaultResourceLoader({
          cwd: ctx.cwd,
          agentDir: getAgentDir(),
          settingsManager,
          systemPromptOverride: () => params.systemPrompt,
        });
        await loader.reload();
        resourceLoader = loader;
      }
      const sessionManager = SessionManager.inMemory(ctx.cwd);

      const { session } = await createAgentSession({
        cwd: ctx.cwd,
        model: ctx.model,
        thinkingLevel: pi.getThinkingLevel(),
        settingsManager,
        resourceLoader,
        sessionManager,
        excludeTools: ["subagent"],
      });
      if (signal?.aborted) {
        session.dispose();
        throw new Error("subagent aborted before start");
      }

      let transcript = "";
      let output = "";
      let stopReason = "";
      let errorMessage: string | undefined;

      const unsubscribe = session.subscribe((event) => {
        if (event.type !== "message_end") return;
        const message = event.message;
        if (message.role === "assistant") {
          output = "";
          for (const part of message.content) {
            if (part.type === "thinking") {
              transcript += `\nthinking | ${part.thinking}`;
            } else if (part.type === "text") {
              transcript += `\noutput | ${part.text}`;
              output += part.text;
            } else {
              transcript += `\ntool call | ${part.name} ${JSON.stringify(part.arguments)}`;
            }
          }
          stopReason = message.stopReason;
          errorMessage = message.errorMessage;
        } else if (message.role === "toolResult") {
          const text = message.content
            .filter((part) => part.type === "text")
            .map((part) => part.text)
            .join("\n");
          transcript += `\ntool result | ${text}`;
        }
        const preview = output.split(/\s+/).slice(0, 20).join(" ");
        onUpdate?.({
          content: [{ type: "text" as const, text: preview }],
          details: { transcript, output },
        });
      });

      let abortTimer: ReturnType<typeof setInterval> | undefined;
      const onAbort = () => {
        void session.abort();
        abortTimer = setInterval(() => void session.abort(), 20);
      };
      signal?.addEventListener("abort", onAbort);
      try {
        await session.bindExtensions({
          onError: (err) => {
            console.error(
              `subagent extension error (${err.extensionPath}): ${err.error}`,
            );
          },
        });
        if (signal?.aborted) throw new Error("subagent aborted before start");
        await session.prompt(params.prompt, { expandPromptTemplates: false });
      } finally {
        if (abortTimer) clearInterval(abortTimer);
        signal?.removeEventListener("abort", onAbort);
        unsubscribe();
        await session.extensionRunner.emit({
          type: "session_shutdown",
          reason: "quit",
        });
        session.dispose();
      }

      if (stopReason === "error" || stopReason === "aborted") {
        throw new Error(
          `subagent ${stopReason}: ${errorMessage ?? "unknown error"}`,
        );
      }
      if (stopReason === "toolUse")
        throw new Error(
          "subagent ended on a tool call without a final text reply; its last viable output may be incomplete",
        );
      if (stopReason === "deferred")
        throw new Error(
          "subagent response was deferred by the provider and it is not available; retry the task",
        );
      if (stopReason === "length")
        throw new Error(
          "subagent hit its output length limit before finishing; its reply is truncated and was discarded; retry with a smaller task and/or a more concise instruction",
        );
      if (stopReason === "")
        throw new Error(
          "subagent ran no model turn; its prompt was consumed as a command or handled without a model call",
        );
      if (!output.trim() && !params.allowEmptyOutput)
        throw new Error(
          "subagent replied with an empty output; if an empty reply is valid for this task, retry with allowEmptyOutput set to true; otherwise, retry with a more explicit prompt",
        );
      if (signal?.aborted)
        throw new Error(
          "Operation aborted: the user interrupted this subagent after its run had already started and its result was discarded",
        );
      return {
        content: [{ type: "text" as const, text: output }],
        details: { transcript, output },
      };
    },
    renderCall(args, theme) {
      return new Text(
        theme.fg("toolTitle", theme.bold("subagent ")) + (args.task ?? ""),
        0,
        0,
      );
    },
    renderResult(result, { expanded }, theme, context) {
      const details = result.details as
        { transcript?: string; output?: string } | undefined;
      const text = result.content
        .filter((part) => part.type === "text")
        .map((part) => part.text)
        .join("\n");
      if (context.isError) return new Text(theme.fg("toolOutput", text), 0, 0);
      if (expanded)
        return new Text(
          theme.fg("toolOutput", details?.transcript ?? text),
          0,
          0,
        );
      const source = details?.output || text;
      const preview = source.split(/\s+/).slice(0, 20).join(" ");
      return new Text(theme.fg("toolOutput", preview || "(no output)"), 0, 0);
    },
  });
}
