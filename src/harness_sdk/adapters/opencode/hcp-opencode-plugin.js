// OpenCode plugin: every tool call is decided by the HCP decision service.
//
// OpenCode runs tool.execute.before before a call and tool.execute.after after it. Each
// posts {"harness": "opencode", "event", "payload": {tool, sessionID, callID, args,
// output}} to $HCP_DECIDE_URL/v1/hook. OpenCode awaits a hook with no deadline and fails
// the call when it throws, so this plugin fails closed by hand: every failure it can see
// throws (the call does not run; the model gets the message as the tool's error), and the
// request is aborted after DEADLINE_MS. Before a call, a deny throws the reason; an allow
// whose arguments the service rewrote replaces the arguments in place (OpenCode runs the
// object it handed the hook). After a call, a deny or a rewritten allow replaces the
// result the model sees. HCP_DECIDE_TIMEOUT_S may shorten the deadline, never lengthen
// it; HCP_DECIDE_TOKEN, when set, is sent as a bearer token. No dependencies.
//
// If OpenCode cannot load this plugin, it runs without it: there is no backstop for a
// plugin that never loads.

const DEADLINE_MS = 20000

function deadline() {
  const wanted = Number(process.env.HCP_DECIDE_TIMEOUT_S)
  return wanted > 0 ? Math.min(wanted * 1000, DEADLINE_MS) : DEADLINE_MS
}

async function decide(event, payload) {
  const url = process.env.HCP_DECIDE_URL || ""
  let reply
  try {
    if (!url) throw new Error("HCP_DECIDE_URL")
    const headers = { "content-type": "application/json" }
    if (process.env.HCP_DECIDE_TOKEN) headers.authorization = "Bearer " + process.env.HCP_DECIDE_TOKEN
    const response = await fetch(url.replace(/\/+$/, "") + "/v1/hook", {
      method: "POST",
      headers,
      body: JSON.stringify({ harness: "opencode", event, payload }),
      signal: AbortSignal.timeout(deadline()),
    })
    if (!response.ok) throw new Error("status " + response.status)
    reply = await response.json()
    if (!reply || typeof reply !== "object" || Array.isArray(reply)) throw new Error("malformed")
  } catch (error) {
    const kind = error && error.name === "TimeoutError" ? "timed out" : "unavailable"
    throw new Error(`DENIED: policy decision ${kind}`)
  }
  return reply
}

function reasonOf(reply) {
  return typeof reply.reason === "string" && reply.reason ? reply.reason : "DENIED by policy"
}

export const HcpAdapter = async () => ({
  "tool.execute.before": async (input, output) => {
    const payload = { tool: input.tool, sessionID: input.sessionID, callID: input.callID, args: output.args }
    const reply = await decide("tool.execute.before", payload)
    if (reply.decision !== "allow") throw new Error(reasonOf(reply))
    const args = reply.arguments
    if (!args || typeof args !== "object" || Array.isArray(args)) {
      throw new Error("DENIED: policy allow without arguments")
    }
    if (reply.rewritten === true) {
      for (const key of Object.keys(output.args)) delete output.args[key]
      Object.assign(output.args, args)
    }
  },
  "tool.execute.after": async (input, output) => {
    const payload = {
      tool: input.tool,
      sessionID: input.sessionID,
      callID: input.callID,
      args: input.args,
      output: output.output,
    }
    let reply
    try {
      reply = await decide("tool.execute.after", payload)
    } catch (error) {
      output.output = error.message
      return
    }
    if (reply.decision !== "allow") {
      output.output = reasonOf(reply)
    } else if (reply.rewritten !== false) {
      output.output =
        reply.rewritten === true && typeof reply.content === "string"
          ? reply.content
          : "DENIED: malformed policy reply"
    }
  },
})
