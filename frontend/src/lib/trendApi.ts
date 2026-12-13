export interface SkillDefinition { name: string; description: string; body: string; model_invocable: boolean; user_invocable: boolean; resources: Record<string,string> }
export interface SkillEntry { name: string; enabled: boolean; version: number; digest: string; definition: SkillDefinition }
export interface TrendItem {
  symbol: string; name: string; as_of: string; target_date: string|null; status: string; error?: string; calls?: number; loaded?: string[]
  rule: {version: string; score: number|null; direction: string; action: string; observations?: number; referenceMovePct?: number; scenarioPct?: number[]; missing: string[]}
  evidence: {id: string; source: string; [key:string]: unknown}[]
  report?: {sections: Record<string,{finding:string; evidence:string[]; gap:string}>}
}
export interface MarketBrief {
  headline:string; findings:string[]; flows:string; risks:string; gaps:string; evidence:string[]
}
export interface TrendJob { id:string; status:string; created_at:string; payload: {
  message:string; profile:string; parent_id?:string; error?:string; time_note?:string; evidence_hash?:string; frozen_at?:string
  mode?: 'stock'|'screen'|'market'|'clarify'
  market_topics?: string[]
  market_evidence?: {id:string; kind?:string; source?:string; summary?:string; as_of?:string; data?:unknown}[]
  market_gaps?: string[]
  market_report?: MarketBrief
  model_mode?: ModelMode; model?: {role?: ModelMode; model: string; thinking?: string; reasoning_effort?: string}
  coverage?:{total:number; completed:number; failed:number; mode?:string}; selection?:{scanned:number;matched:number;unknown:number;selected:number;requested?:number;universe?:number;scope?:string;rule:string;rule_label?:string;sort?:string;as_of?:string;note?:string}; items?:TrendItem[]
  skills:{name:string;version:number;digest:string}[]
} }
export type ModelMode = 'normal'|'deep'
export interface ResearchModelConfig {
  base_url: string; model: string; protocol: 'compatible'|'deepseek'; thinking: 'default'|'disabled'|'enabled'
  reasoning_effort: 'default'|'low'|'medium'|'high'|'max'; key_source: 'shared'|'independent'; max_output_tokens: number; context_window: number
}
export interface ResearchModel {mode: ModelMode; label: string; config: ResearchModelConfig; revision: number; configured: boolean; issue: string; inherited: boolean; has_independent_key: boolean; api_key_masked: string}
export interface AgentEvent { id:number; kind:string; created_at:string; payload:{tool?:string;symbol?:string;status?:string;error?:string;arguments?:string;usage?:{total_tokens?:number};[key:string]:unknown} }
export async function trendRequest<T>(path:string, body?:unknown, method=body===undefined?'GET':'POST'):Promise<T> {
  const r=await fetch('/api/trend-agent'+path,{method,credentials:'same-origin',headers:{'Content-Type':'application/json'},body:body===undefined?undefined:JSON.stringify(body)})
  const data=await r.json()
  if(!r.ok) throw new Error(typeof data.detail==='string'?data.detail:JSON.stringify(data.detail??'请求失败'))
  return data
}
export const jobLabels:Record<string,string>={QUEUED:'排队中',RUNNING:'分析中',COMPLETED:'解释已完成',PARTIAL:'部分完成',FAILED:'未完成',INTERRUPTED:'已中断',CANCELLED:'已取消',PENDING:'待处理'}
export function requestUuid(){
  const bytes=crypto.getRandomValues(new Uint8Array(16));bytes[6]=(bytes[6]&15)|64;bytes[8]=(bytes[8]&63)|128
  const h=Array.from(bytes,b=>b.toString(16).padStart(2,'0')).join('')
  return `${h.slice(0,8)}-${h.slice(8,12)}-${h.slice(12,16)}-${h.slice(16,20)}-${h.slice(20)}`
}
