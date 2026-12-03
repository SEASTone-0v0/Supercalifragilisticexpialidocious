export async function dispatch(routing, policy, tier, args, signal, invoke, log) {
  if (!["fast","code","deep"].includes(tier)) throw new Error("Legacy role retired. Specify fast, code or deep.");
  if (!args.prompt?.trim()) throw new Error("A prompt is required.");
  const chain = routing.tiers[tier].filter(route => !policy?.enabled ||
    policy.allowedModels.some(p => p.provider === route.provider && p.model === route.model));
  const event = {tier, tried:[], used:null, fallbackReason:null};
  try {
    signal?.throwIfAborted();
    for (const {provider, model, reasoningEffort} of chain) {
      signal?.throwIfAborted();
      const route = {provider, model};
      event.tried.push(route);
      const deadline = new AbortController();
      const timer = routing.startTimeoutSec > 0 ? setTimeout(() =>
        deadline.abort(new DOMException("Start timed out","TimeoutError")), routing.startTimeoutSec * 1000) : undefined;
      const signals = [signal,deadline.signal].filter(Boolean);
      try {
        const result = await invoke({...route, description:args.description || tier, prompt:args.prompt,
          ...(args.cwd && {cwd:args.cwd}), ...(reasoningEffort && {reasoning_effort:reasoningEffort})},
          AbortSignal.any(signals));
        signal?.throwIfAborted();
        event.used = route;
        return result;
      } catch (error) {
        signal?.throwIfAborted();
        if (error.activationId != null || error.subagentId != null || error.sideEffects === true) throw error;
        const message = [error.code,error.status,error.name,error.message].join(" ");
        const match = message.match(/\b(429|503|model_not_found|timeout(?:error)?|timed out|not allowed for this Session)\b/i);
        if (!match) throw error;
        const code = /timeout|timed out/i.test(match[0]) ? "timeout" : match[0].toLowerCase();
        if (code !== "not allowed for this session" && !routing.fallbackOn.includes(code)) throw error;
        event.fallbackReason = code;
      } finally {
        clearTimeout(timer);
      }
    }
    throw new Error("No permitted candidate available in tier " + tier);
  } finally { log(event); }
}
