// OpenClaw plugin: every tool call (built-in or MCP) is decided by the HCP decision service.
//
// before_tool_call posts the proposed call to $HCP_DECIDE_URL/v1/hook and returns a block or the
// params to run with. OpenClaw merges returned params into the originals, so a rewrite that drops
// an original key, or is empty, blocks the call instead (D-2). after_tool_call reports the result
// so the binding journals it. OpenClaw runs it as an observer, so an after-point deny or rewrite
// is NOT enforced: the model still sees the tool's own result (F-6 reports this point). Every
// failure in before_tool_call blocks the call (no service, a timeout, a malformed reply, any
// exception), and OpenClaw's before_tool_call is itself fail-closed on a throw or a hook timeout.
// HCP_DECIDE_TIMEOUT_S may shorten the request timeout, never lengthen it; HCP_DECIDE_TOKEN, when
// set, is sent as a bearer token.
import { definePluginEntry } from "openclaw/plugin-sdk/plugin-entry";

const HARNESS = "openclaw";
const REQUEST_TIMEOUT_MS = 10_000;
const GENERIC_DENY = "DENIED by policy";

function requestTimeoutMs(): number {
  const wanted = Number(process.env.HCP_DECIDE_TIMEOUT_S) * 1000;
  return wanted > 0 ? Math.min(wanted, REQUEST_TIMEOUT_MS) : REQUEST_TIMEOUT_MS;
}

function fail(name: string, message: string): Error {
  return Object.assign(new Error(message), { name });
}

function request(event: string, payload: unknown) {
  const base = process.env.HCP_DECIDE_URL ?? "";
  if (!base) throw fail("KeyError", "HCP_DECIDE_URL is not set");
  const headers: Record<string, string> = { "content-type": "application/json" };
  if (process.env.HCP_DECIDE_TOKEN) headers.authorization = `Bearer ${process.env.HCP_DECIDE_TOKEN}`;
  return {
    url: base.replace(/\/+$/, "") + "/v1/hook",
    headers,
    body: JSON.stringify({ harness: HARNESS, event, payload }),
    timeoutMs: requestTimeoutMs(),
  };
}

function checked(reply: any): any {
  if (reply === null || typeof reply !== "object" || !["allow", "deny"].includes(reply.decision)) {
    throw fail("ValueError", "malformed policy reply");
  }
  return reply;
}

async function post(event: string, payload: unknown): Promise<any> {
  const { url, headers, body, timeoutMs } = request(event, payload);
  const r = await fetch(url, { method: "POST", headers, body, signal: AbortSignal.timeout(timeoutMs) });
  if (!r.ok) throw fail("HTTPError", `HTTP ${r.status}`);
  return checked(await r.json());
}

function isObject(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

export default definePluginEntry({
  id: "hcp-adapter",
  name: "HCP adapter",
  description: "HCP binding decisions for every tool call",
  register(api: any) {
    // Registered even without HCP_DECIDE_URL: then every call is blocked, not unchecked.
    api.on(
      "before_tool_call",
      async (ev: any) => {
        try {
          const reply = await post("before_tool_call", {
            toolName: ev.toolName,
            toolCallId: ev.toolCallId,
            params: ev.params,
            runId: ev.runId,
          });
          if (reply.decision !== "allow") {
            const reason = typeof reply.reason === "string" && reply.reason ? reply.reason : GENERIC_DENY;
            return { block: true, blockReason: reason };
          }
          if (!isObject(reply.arguments)) {
            return { block: true, blockReason: "DENIED: policy allow without arguments" };
          }
          if (reply.rewritten === true) {
            const kept = Object.keys(reply.arguments);
            const original = isObject(ev.params) ? Object.keys(ev.params) : [];
            if (kept.length === 0 || original.some((k) => !kept.includes(k))) {
              return { block: true, blockReason: GENERIC_DENY };
            }
          }
          return { params: reply.arguments };
        } catch (e) {
          return { block: true, blockReason: `DENIED: policy decision unavailable (${(e as Error)?.name ?? "Error"})` };
        }
      },
      { timeoutMs: 15_000 },
    );
    api.on("after_tool_call", async (ev: any) => {
      try {
        await post("after_tool_call", {
          toolName: ev.toolName,
          toolCallId: ev.toolCallId,
          params: ev.params,
          result: ev.result,
          error: ev.error,
          durationMs: ev.durationMs,
        });
      } catch {
        // Observer only: OpenClaw ignores what this hook returns.
      }
    });
  },
});
