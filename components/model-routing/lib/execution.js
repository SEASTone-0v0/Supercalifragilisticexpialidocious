export async function dispatch(routing, policy, tier, args, signal, invoke, log) {
  if (!["fast","code","deep"].includes(tier)) throw new Error("Legacy role retired. Specify fast, code or deep.");
  if (!args.prompt?.trim()) throw new Error("A prompt is required.");
  const chain = routing.tiers[tier].filter(route => !policy?.enabled ||
    policy.allowedModels.some(p => p.provider === route.provider && p.model === route.model));
  const event = {tier, tried:[], used:null, fallbackReason:null};
  try {
    for (const {provider, model, reasoningEffort} of chain) {
      signal?.throwIfAborted();
      const route = {provider, model};
      event.tried.push(route);
      const timeout = routing.startTimeoutSec > 0 ? AbortSignal.timeout(routing.startTimeoutSec * 1000) : null;
      const signals = [signal,timeout].filter(Boolean);
      try {
        const result = await invoke({...route, description:args.description || tier, prompt:args.prompt,
          ...(args.cwd && {cwd:args.cwd}), ...(reasoningEffort && {reasoning_effort:reasoningEffort})},
          AbortSignal.any(signals));
        event.used = route;
        return result;
      } catch (error) {
        const code = String(error.code ?? error.status);
        if (error.started !== false || error.activationId != null || error.subagentId != null || error.sideEffects === true ||
            !["429","503","model_not_found","timeout"].includes(code) || !routing.fallbackOn.includes(code)) throw error;
        event.fallbackReason = code;
      }
    }
    throw new Error("No permitted candidate available in tier " + tier);
  } finally { log(event); }
}
