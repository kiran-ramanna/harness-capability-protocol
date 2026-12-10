#!/usr/bin/env node
// Codex CLI command hook: Node port of hcp_codex_hook.py, for hosts without python3.
//
// Same protocol and decisions: stdin is the hook payload, POST {harness: "codex", event,
// payload} to $HCP_DECIDE_URL/v1/hook. Fail closed: Codex lets a call through when its hook
// crashes, times out or exits with a code other than 0 or 2, so every failure this script can
// see exits 2 (block), with an internal deadline (20 s) below the configured hook timeout. A
// deny exits 2 with the reason on stderr. Before a call, an allow exits 0, printing the
// arguments only when the service rewrote them; after a call, an allow whose content the
// service rewrote exits 2 with that content on stderr, which Codex hands the model in place of
// the result. HCP_DECIDE_TIMEOUT_S may shorten the deadline, never lengthen it; HCP_DECIDE_TOKEN,
// when set, is sent as a bearer token. If Codex cannot start this process, it runs the call.
import http from "node:http";
import https from "node:https";

const EVENTS = ["PreToolUse", "PostToolUse"];
const DEADLINE_MS = 20_000;
const REQUEST_TIMEOUT_MS = 15_000;
const wanted = Number(process.env.HCP_DECIDE_TIMEOUT_S) * 1000;
const deadlineMs = wanted > 0 ? Math.min(wanted, DEADLINE_MS) : DEADLINE_MS;

function block(reason) {
  process.stderr.write(reason + "\n", () => process.exit(2));
  setTimeout(() => process.exit(2), 1000);
}

function fail(name, message) {
  return Object.assign(new Error(message), { name });
}

setTimeout(() => block("DENIED: policy decision timed out"), deadlineMs);

function post(url, body) {
  return new Promise((resolve, reject) => {
    const u = new URL(url.replace(/\/+$/, "") + "/v1/hook");
    const data = Buffer.from(JSON.stringify(body));
    const req = (u.protocol === "https:" ? https : http).request(
      u,
      {
        method: "POST",
        headers: {
          "content-type": "application/json",
          "content-length": data.length,
          ...(process.env.HCP_DECIDE_TOKEN ? { authorization: `Bearer ${process.env.HCP_DECIDE_TOKEN}` } : {}),
        },
        timeout: Math.min(REQUEST_TIMEOUT_MS, deadlineMs),
      },
      (res) => {
        const chunks = [];
        res.on("data", (c) => chunks.push(c));
        res.on("end", () => {
          if (res.statusCode < 200 || res.statusCode >= 300) {
            return reject(fail("HTTPError", `HTTP ${res.statusCode}`));
          }
          try {
            resolve(JSON.parse(Buffer.concat(chunks).toString("utf8")));
          } catch (e) {
            reject(e);
          }
        });
        res.on("error", reject);
      },
    );
    req.on("timeout", () => req.destroy(fail("TimeoutError", "timeout")));
    req.on("error", reject);
    req.end(data);
  });
}

async function main() {
  let reply;
  let event;
  try {
    let raw = "";
    for await (const c of process.stdin) raw += c;
    const payload = JSON.parse(raw);
    if (payload === null || typeof payload !== "object" || Array.isArray(payload)) {
      throw fail("ValueError", "hook payload is not an object");
    }
    event = process.argv[2] || payload.hook_event_name;
    if (!EVENTS.includes(event)) throw fail("ValueError", "unknown hook event");
    const base = process.env.HCP_DECIDE_URL;
    if (!base) throw fail("KeyError", "HCP_DECIDE_URL is not set");
    reply = await post(base, { harness: "codex", event, payload });
    if (reply === null || typeof reply !== "object" || Array.isArray(reply)) {
      throw fail("ValueError", "malformed policy reply");
    }
  } catch (e) {
    return block(`DENIED: policy decision unavailable (${(e && e.name) || "Error"})`);
  }
  if (reply.decision !== "allow") {
    const reason = typeof reply.reason === "string" && reply.reason ? reply.reason : "DENIED by policy";
    return block(reason);
  }
  if (event === "PreToolUse") {
    const args = reply.arguments;
    if (args === null || typeof args !== "object" || Array.isArray(args)) {
      return block("DENIED: policy allow without arguments");
    }
    if (reply.rewritten === true) {
      const out = { hookEventName: "PreToolUse", permissionDecision: "allow", updatedInput: args };
      return process.stdout.write(JSON.stringify({ hookSpecificOutput: out }) + "\n", () => process.exit(0));
    }
  } else if (reply.rewritten !== false) {
    if (reply.rewritten !== true || typeof reply.content !== "string") {
      return block("DENIED: malformed policy reply");
    }
    return block(reply.content);
  }
  process.exit(0);
}

main().catch((e) => block(`DENIED: hook error (${(e && e.name) || "Error"})`));
