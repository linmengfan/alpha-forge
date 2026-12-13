import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowUpRight, CheckCheck, ClipboardList, Clock3, Loader2, RefreshCw } from 'lucide-react'
import { trendRequest, jobLabels } from '@/lib/trendApi'
import { formatScore, scoreColor } from '@/lib/trendReview'

interface RecordRow {
  job_id: string; symbol: string; as_of: string; target_date: string|null; state: string; created_at: string; checked_at: string|null; job_status: string
  snapshot: {name: string; message: string; profile: string; model?:{role?:string;model:string}; baseline_close?:number; frozen_at?:string; rule:{direction:string;score:number|null;referenceMovePct?:number}}
  outcome: {note?:string; eligible?:boolean; actual_close?:number; actual_pct?:number; direction_match?:boolean; reference_error_pp?:number}
}
interface Records {
  items: RecordRow[]; summary: {total:number;stocks:number;reviewed:number;waiting:number;eligible:number;matched:number;mismatched:number;unavailable:number}
  summary_text: string[]; last_run?:{trigger:string;created_at:string}; policy:string
}
const states:Record<string,string>={PENDING:'待收盘',WAITING_DATA:'待行情',REVIEWED:'已核对',UNAVAILABLE:'无法核对',BASIS_MISMATCH:'口径待核验'}
const number=(v:number|undefined)=>v==null?'—':v.toFixed(2)

export function ResearchRecords({onOpen}:{onOpen:(id:string)=>void}) {
  const [offset,setOffset]=useState(0),[busy,setBusy]=useState(false),[notice,setNotice]=useState(''),[error,setError]=useState('')
  const qc=useQueryClient()
  const data=useQuery({queryKey:['research-records',offset],queryFn:()=>trendRequest<Records>(`/research-records?offset=${offset}`),refetchInterval:()=>document.hidden?false:30000})
  const s=data.data?.summary
  async function reconcile(){
    setBusy(true);setNotice('');setError('')
    try{
      const result=await trendRequest<{processed:number;reviewed:number;waiting:number;unavailable:number;busy?:boolean}>('/research-records/reconcile',{})
      setNotice(result.busy?'已有核对任务正在执行，请稍后刷新':`检查 ${result.processed} 条：完成 ${result.reviewed} 条，等待行情或收盘 ${result.waiting} 条，待核验 ${result.unavailable} 条。`)
      await Promise.all(['research-records','trend-review-overview','trend-review-batches','trend-review-batch'].map(key=>qc.invalidateQueries({queryKey:[key]})))
    }catch(e){setError((e as Error).message)}finally{setBusy(false)}
  }
  return <div className="flex-1 min-h-0 overflow-y-auto p-4 lg:p-7 space-y-5" role="region" aria-label="研究记录与盘后总结">
    <header className="flex flex-wrap items-start justify-between gap-4"><div><h2 className="text-xl font-semibold flex items-center gap-2"><ClipboardList size={22} className="text-accent"/>研究记录与盘后总结</h2><p className="text-sm text-secondary mt-2 leading-6">记录研究过的每只股票，用实际收盘行情核对当时的趋势判断。</p></div><button disabled={busy} onClick={reconcile} className="flex gap-2 items-center rounded-xl border border-accent/30 bg-accent/10 text-accent px-4 py-3 text-sm disabled:opacity-50">{busy?<Loader2 size={16} className="animate-spin"/>:<RefreshCw size={16}/>}盘后核对</button></header>
    {(error||data.error)&&<p role="alert" className="text-sm text-danger">{error||data.error?.message}</p>}
    {notice&&<p role="status" className="text-sm text-accent">{notice}</p>}
    <div className="grid grid-cols-2 xl:grid-cols-4 gap-3">{[['研究留档',s?.total,'条 · '+(s?.stocks??0)+' 只股票'],['完成核对',s?.reviewed,'条'],['方向一致 / 偏差',s?`${s.matched} / ${s.mismatched}`:'—','仅统计盘前留档且方向明确项'],['等待 / 待核验',s?`${s.waiting} / ${s.unavailable}`:'—','缺失行情不会算作零涨跌']].map(([label,value,hint])=><div key={label} className="rounded-2xl border border-border bg-surface p-4 sm:p-5"><p className="text-xs text-secondary">{label}</p><p className="text-2xl text-foreground font-semibold mt-3 tabular-nums">{value??'—'}</p><p className="text-[11px] text-muted mt-2">{hint}</p></div>)}</div>
    <section className="rounded-2xl border border-border bg-surface p-5 sm:p-6"><h3 className="font-medium flex items-center gap-2"><CheckCheck size={19} className="text-accent"/>盘后总结</h3><div className="mt-4 space-y-2 text-sm leading-7 text-secondary">{data.data?.summary_text.map(line=><p key={line}>{line}</p>)}{!s&&<p>正在读取留档与核对结果…</p>}</div><p className="mt-4 pt-4 border-t border-border text-xs leading-6 text-muted">{data.data?.policy}<br/>核对与本页总结均使用已有行情和固定规则，不调用大模型。{data.data?.last_run&&` 最近${data.data.last_run.trigger==='automatic'?'自动':'手动'}核对：${new Date(data.data.last_run.created_at).toLocaleString('zh-CN')}`}</p></section>
    <section className="rounded-2xl border border-border bg-surface overflow-hidden"><div className="px-5 py-4 border-b border-border flex justify-between items-center"><h3 className="font-medium">股票研究台账</h3><span className="text-xs text-muted">{s?.total?`${offset+1}–${Math.min(offset+100,s.total)} / ${s.total}`:'暂无记录'}</span></div>
      <div className="overflow-x-auto"><table className="w-full min-w-[1120px] text-sm"><thead className="text-xs text-muted border-b border-border text-left"><tr>{['股票 / 研究时间','原判断 / 模型','评估分数','行情基准 → 核对日','基准价 → 实际收盘','评估涨跌','实际涨跌','核对结论','报告'].map(t=><th key={t} className="px-4 py-4 font-normal">{t}</th>)}</tr></thead><tbody>{data.data?.items.map(r=><tr key={r.job_id+r.symbol} className="border-b border-border/60 align-top hover:bg-elevated/30"><td className="px-4 py-4"><p className="font-medium">{r.snapshot.name} <span className="text-xs text-muted">{r.symbol}</span></p><p className="text-[11px] text-muted mt-2">{new Date(r.snapshot.frozen_at||r.created_at).toLocaleString('zh-CN')}</p><p className="text-[11px] text-secondary mt-1">{jobLabels[r.job_status]}</p></td><td className="px-4 py-4"><p>{r.snapshot.rule.direction}</p><p className="text-[11px] text-muted mt-2">{r.snapshot.model?.role==='deep'?'深度研究':r.snapshot.model?.role==='normal'?'普通推理':'原通用模型'}</p></td><td className={`px-4 py-4 font-mono whitespace-nowrap ${scoreColor(r.snapshot.rule.score)}`}>{formatScore(r.snapshot.rule.score)}</td><td className="px-4 py-4 text-xs leading-6"><p>{r.as_of}</p><p className="text-muted">→ {r.target_date||'日历未确认'}</p></td><td className="px-4 py-4 font-mono text-xs leading-6"><p>{number(r.snapshot.baseline_close)}</p><p className="text-secondary">→ {number(r.outcome.actual_close)}</p></td><td className="px-4 py-4 font-mono">{r.snapshot.rule.referenceMovePct==null?'—':`${r.snapshot.rule.referenceMovePct>0?'+':''}${r.snapshot.rule.referenceMovePct.toFixed(2)}%`}</td><td className="px-4 py-4 font-mono"><span className={r.outcome.actual_pct==null?'text-muted':r.outcome.actual_pct>0?'text-bull':r.outcome.actual_pct<0?'text-bear':'text-secondary'}>{r.outcome.actual_pct==null?'—':`${r.outcome.actual_pct>0?'+':''}${r.outcome.actual_pct.toFixed(2)}%`}</span></td><td className="px-4 py-4 max-w-80"><p className={`text-xs ${r.outcome.eligible?(r.outcome.direction_match?'text-accent':'text-warning'):'text-secondary'}`}>{r.outcome.eligible?(r.outcome.direction_match?'方向一致':'出现偏差'):states[r.state]||r.state}</p><p className="text-xs text-muted mt-2 leading-5">{r.outcome.note||'等待目标交易日收盘及核验数据'}</p>{r.outcome.reference_error_pp!=null&&<p className="text-[11px] text-muted mt-1">较公式参考幅度差 {r.outcome.reference_error_pp.toFixed(2)} 个百分点</p>}</td><td className="px-4 py-4"><button aria-label={`查看${r.snapshot.name}研究报告`} onClick={()=>onOpen(r.job_id)} className="text-accent inline-flex items-center gap-1 text-xs whitespace-nowrap">查看<ArrowUpRight size={14}/></button></td></tr>)}</tbody></table></div>
      {!data.isLoading&&!data.data?.items.length&&<div className="p-12 text-center text-sm text-muted"><Clock3 size={25} className="mx-auto mb-4"/>提交研究并冻结股票证据后，这里会自动生成记录。</div>}
      {!!s&&s.total>100&&<div className="flex justify-end gap-4 p-4 text-xs"><button disabled={!offset} onClick={()=>setOffset(Math.max(0,offset-100))} className="disabled:opacity-30">上一页</button><button disabled={offset+100>=s.total} onClick={()=>setOffset(offset+100)} className="disabled:opacity-30">下一页</button></div>}
    </section>
  </div>
}
