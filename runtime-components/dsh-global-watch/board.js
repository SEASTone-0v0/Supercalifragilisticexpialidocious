import fs from "node:fs";
import path from "node:path";

export function boardGate(name,args,home,cfg) {
  const native=name==="team_task_update";
  if(!native && !/^task_board_((?:create|update|move)(?:_task|_card)?|(?:update|set)(?:_task)?_status|complete(?:_task)?)$/.test(name)) return;
  const change={...args,...args.patch};
  const complete=value=>value==="done" || value==="completed";
  if(!(native && change.action==="complete" || complete(change.status) || complete(change.column) ||
       /_complete(?:_task)?$/.test(name))) return;
  const id=change.id ?? change.taskId ?? change.task_id;
  let prior;
  if(id!=null) {
    try {
      const data=JSON.parse(fs.readFileSync(path.resolve(home,cfg.board.snapshotPath ?? "board-snapshot.json"),"utf8").replace(/^\uFEFF/, ""));
      prior=(data.tasks ?? data.cards ?? data).find(card=>card?.id!=null && String(card.id)===String(id));
    } catch {}
  }
  const card={...prior,...change};
  if(card.parentId || card.parent_id || card.parentTaskId || card.parent_task_id || card.kind==="subtask") return;
  if(!prior && !("parentId" in card || "parent_id" in card || "parentTaskId" in card || "parent_task_id" in card ||
       card.kind==="parent" || Array.isArray(card.tags))) return;
  if(card.tags!==undefined && (!Array.isArray(card.tags) || !card.tags.every(t=>typeof t==="string"))) return;
  const tags=card.tags ?? [];
  const labels=cfg.board.acceptanceTags?.length ? cfg.board.acceptanceTags : ["待验收","返工","待决策","已验收"];
  const accepted=labels.includes("已验收") ? "已验收" : labels.at(-1);
  if(tags.some(tag=>tag!==accepted && labels.includes(tag))) return "请先移除阻塞标签，再将父卡置为 done。";
  const receipt=card.acceptanceReceipt ?? card.acceptance_receipt ?? card.receipt ?? card.acceptanceSummary ?? card.acceptance_summary;
  if(!tags.includes(accepted) || typeof receipt!=="string" || !receipt.trim())
    return `请先给父卡添加${accepted}标签并填写验收回执。`;
}
