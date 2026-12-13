type RuleAudit = { observations:number; days:number; r?:number; win?:number; excessPp?:number; block95Pp?:number[]|null }
export type Catalog = { strategies: Record<string,string>; industries: string[]; modelConfigured: boolean; evaluation:{sampleUniverse:number;folds:{holdout:{start:string;end:string;rules:Record<string,RuleAudit>}}} }
export type Report = {
  asOf: string; version: string; observations: number; warnings: string[]
  strategies: { name: string; matched: boolean | null; rule: string }[]
  metrics: { key: string; name: string; value: number | null; unit: string }[]
}
export type StockReport = { symbol: string; name: string; report: Report }
export type ScreenResult = {
  asOf: string; page: number; scanned: number; matched: number; universe: number; insufficient: number; hasNext: boolean
  items: { stock: { code: string; name: string; industry?: string }; report: Report }[]
}
export type Interpretation = { status:string; model:string; message?:string; items?:{symbol:string;facts:string[];risk:string;assessment:string;reason:string;watch:string}[] }
export type Summary = {id:string;title:string;createdAt:string;asOf:string;version:string;matched:number;scanned:number}
export type Snapshot = Summary & {stocks:StockReport[];digest:string;validation:string;interpretation?:Interpretation}
export async function research<T>(path:string, signal?:AbortSignal, body?:object):Promise<T>{
  const response=await fetch('/api/stock-research/'+path,{signal,cache:'no-store',method:body?'POST':'GET',
    headers:body?{'Content-Type':'application/json'}:undefined,body:body?JSON.stringify(body):undefined})
  const data=await response.json()
  if(!response.ok)throw new Error(typeof data.detail==='string'?data.detail:'研究请求未完成')
  return data as T
}
export function stockSymbol(code:string){
  if(/^(60|68)\d{4}$/.test(code))return code+'.SH'
  if(/^(00|30)\d{4}$/.test(code))return code+'.SZ'
  if(/^(?:[48]\d{5}|920\d{3})$/.test(code))return code+'.BJ'
  return null
}
export function requestId(){
  const bytes=crypto.getRandomValues(new Uint8Array(16))
  bytes[6]=(bytes[6]&15)|64;bytes[8]=(bytes[8]&63)|128
  const hex=Array.from(bytes,b=>b.toString(16).padStart(2,'0')).join('')
  return [hex.slice(0,8),hex.slice(8,12),hex.slice(12,16),hex.slice(16,20),hex.slice(20)].join('-')
}

