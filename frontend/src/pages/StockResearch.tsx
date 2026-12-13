import { useRef, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link, useSearchParams } from 'react-router-dom'
import { PageHeader } from '@/components/PageHeader'
import { StockFinancialSearch } from '@/components/financials/StockFinancialSearch'
import { research,requestId,stockSymbol,type Catalog,type Report,type StockReport,type ScreenResult,
  type Summary,type Snapshot,type Interpretation } from '@/lib/stockResearch'

const panel='rounded-card border border-border bg-surface p-4 space-y-3'
const control='rounded-btn border border-border bg-surface px-3 py-2 text-sm disabled:opacity-50'
const primary='rounded-btn bg-violet-600 px-4 py-2 text-sm text-white hover:bg-violet-700 disabled:opacity-50'
const link='text-sm text-violet-500 hover:underline'
const tabs=[['screen','规则选股'],['stock','个股分析'],['jobs','研究记录']]
const names=(r:Report)=>r.strategies.filter(s=>s.matched).map(s=>s.name).join('、')
function Err({e}:{e:Error|null}){return e?<p role="alert" className="text-sm text-red-500">{e.message}</p>:null}
function ReportBody({report}:{report:Report}){
  return <><p className="text-xs text-muted">收盘日期 {report.asOf} · 本次窗口内 {report.observations} 个有效观察日 · {report.version}</p>
    <div className="grid gap-2 sm:grid-cols-3">{report.metrics.map(m=><div key={m.key} className="border-l-2 border-border pl-2">
      <div className="text-xs text-muted">{m.name}</div><span>{m.value===null?'未知':m.value+' '+m.unit}</span></div>)}</div>
    <dl className="space-y-2">{report.strategies.map(s=><div key={s.name} className="text-sm"><dt><strong>{s.name}</strong> · {s.matched===null?'资料不足':s.matched?'命中':'未命中'}</dt><dd className="text-xs text-muted">{s.rule}</dd></div>)}</dl>
    {report.warnings.map(w=><p key={w} className="text-xs text-muted">{w}</p>)}</>
}
function Save({body,onSaved}:{body:object;onSaved:(id:string)=>void}){
  const [busy,setBusy]=useState(false),[err,setErr]=useState<Error|null>(null)
  const last=useRef<{key:string;id:string}|null>(null),lock=useRef(false)
  async function save(){
    if(lock.current)return
    lock.current=true;setBusy(true);setErr(null)
    const key=JSON.stringify(body)
    if(last.current?.key!==key)last.current={key,id:requestId()}
    try {const result=await research<Snapshot>('jobs',undefined,{...body,request_id:last.current.id});onSaved(result.id)}
    catch(e){setErr(e as Error)}finally{lock.current=false;setBusy(false)}
  }
  return <div><button className={control} onClick={save} disabled={busy}>{busy?'正在保存…':'保存研究快照'}</button><Err e={err}/></div>
}
function Screen({catalog,openStock,onSaved}:{catalog:Catalog;openStock:(symbol:string,day:string)=>void;onSaved:(id:string)=>void}){
  const [limit,setLimit]=useState(10)
  const [strategy,setStrategy]=useState('verified'),[industry,setIndustry]=useState(''),[day,setDay]=useState('')
  const [query,setQuery]=useState<{strategy:string;industry:string;as_of:string|null;page:number}|null>(null)
  const result=useQuery({queryKey:['native-screen',query],enabled:!!query,retry:false,refetchOnWindowFocus:false,
    queryFn:({signal})=>research<ScreenResult>('screen',signal,query!)})
  const rows=result.data
  const audit=catalog.evaluation.folds.holdout
  const auditKey=(query?.strategy ?? strategy) || 'technical_any'
  const metric=audit.rules[auditKey]
  return <section className={panel}><h2 className="font-medium">收盘规则筛选</h2>
    <p className="text-xs text-muted">使用沪深京当前上市目录，剔除 ST、退市标记及当日一字行情。全范围扫描后按成交额降序排列，每页 50 只。</p>
    <form className="flex flex-wrap items-end gap-3" onSubmit={e=>{e.preventDefault();const q={strategy,industry,as_of:day||null,page:1};if(JSON.stringify(q)===JSON.stringify(query))void result.refetch();else setQuery(q)}}>
      <label className="grid gap-1 text-xs">观察条件<select className={control} value={strategy} onChange={e=>setStrategy(e.target.value)}>
        <option value="verified">通过验证的推荐</option><option value="">任一技术信号（观察）</option>{Object.entries(catalog.strategies).map(([k,v])=><option key={k} value={k}>{v}</option>)}</select></label>
      <label className="grid gap-1 text-xs">行业<select className={control} value={industry} onChange={e=>setIndustry(e.target.value)}><option value="">全部行业</option>{catalog.industries.map(i=><option key={i}>{i}</option>)}</select></label>
      <label className="grid gap-1 text-xs">截止日（默认最近收盘）<input type="date" value={day} onChange={e=>setDay(e.target.value)} className={control}/></label>
      <button className={primary} disabled={result.isFetching}>{result.isFetching?'计算中…':'运行筛选'}</button></form>
    <div className="rounded-btn border border-border p-3 text-xs text-muted">
      <p>留出检验 · {audit.start} 至 {audit.end} · 固定样本 {catalog.evaluation.sampleUniverse} 只 · 五个交易日收盘收益</p>
      {metric?.r!=null ? <p>该条件日均分组收益 {metric.r}% · 相对同日样本 {metric.excessPp} 个百分点 · {metric.observations} 个股票观察样本。费用与滑点待验证。</p>:
        <p>推荐需在验证段和留出段均有正向超额证据，并通过交易成本、涨跌停及 T+1 执行核验。可手动切换条件查看研究候选。</p>}
    </div><Err e={result.error}/>
    {rows && query && <><p className="text-sm">{rows.asOf} · 目录 {rows.universe} 只 · 有效行情 {rows.scanned} 只 · 命中 {rows.matched} 只 · 条件资料不足 {rows.insufficient} 只</p>
      <div className="flex flex-wrap items-center gap-3"><label className="text-sm">保存候选上限 <select className={control} value={limit} onChange={e=>setLimit(Number(e.target.value))}>{[10,30,50].map(n=><option key={n}>{n}</option>)}</select></label>
      <Save body={{kind:'candidates',strategy:query.strategy,industry:query.industry,as_of:rows.asOf,limit}} onSaved={onSaved}/></div>
      {rows.items.length?<div className="overflow-x-auto"><table className="w-full text-left text-sm"><thead className="text-muted"><tr><th>股票</th><th>行业</th><th>命中条件</th><th>成交额（亿元）</th></tr></thead>
        <tbody>{rows.items.map(({stock,report})=><tr key={stock.code} className="border-t border-border"><td className="py-2"><button className={link} onClick={()=>{const s=stockSymbol(stock.code);if(s)openStock(s,rows.asOf)}}>{stock.name} {stock.code}</button></td><td>{stock.industry||'—'}</td><td>{names(report)}</td><td>{report.metrics.find(m=>m.key==='amount_yi')?.value}</td></tr>)}</tbody></table></div>:<p>{query.strategy==='verified'?'该截止日没有通过验证门槛的推荐。':'没有满足条件的股票。'}</p>}
      <div className="flex gap-2"><button className={control} disabled={rows.page===1||result.isFetching} onClick={()=>setQuery({...query,as_of:rows.asOf,page:rows.page-1})}>上一页</button><button className={control} disabled={!rows.hasNext||result.isFetching} onClick={()=>setQuery({...query,as_of:rows.asOf,page:rows.page+1})}>下一页</button></div></>}
  </section>
}
function Individual({symbol,day,choose,onSaved}:{symbol:string;day:string;choose:(s:string)=>void;onSaved:(id:string)=>void}){
  const query=useQuery({queryKey:['native-stock',symbol,day],enabled:!!symbol,retry:false,queryFn:({signal})=>research<StockReport>('stocks/'+encodeURIComponent(symbol)+(day?'?as_of='+encodeURIComponent(day):''),signal)})
  return <section className={panel}><h2 className="font-medium">个股证据</h2><div className="max-w-md"><StockFinancialSearch onSelect={choose}/></div>
    <Err e={query.error}/>{query.isFetching && <p>正在计算收盘指标…</p>}{query.data && <><h3>{query.data.name} · {symbol}</h3><ReportBody report={query.data.report}/>
    <Save body={{kind:'stock',symbol,as_of:query.data.report.asOf}} onSaved={onSaved}/></>}</section>
}
function Detail({id,configured}:{id:string;configured:boolean}){
  const query=useQuery({queryKey:['native-snapshot',id],queryFn:({signal})=>research<Snapshot>('jobs/'+id,signal),retry:false,
    refetchInterval:q=>q.state.data?.interpretation?.status==='running'?5000:false})
  const [busy,setBusy]=useState(false),[error,setError]=useState<Error|null>(null)
  const lock=useRef(false),retryKey=useRef('')
  const snap=query.data, ai=snap?.interpretation
  async function explain(){
    if(lock.current)return
    lock.current=true;setBusy(true);setError(null);retryKey.current ||= requestId()
    try {await research<Interpretation>('jobs/'+id+'/interpret',undefined,{request_id:retryKey.current});retryKey.current=''}
    catch(e){setError(e as Error)}finally{await query.refetch();setBusy(false);lock.current=false}
  }
  return <section className={panel}><h2 className="font-medium">研究快照</h2><Err e={query.error}/>
    {snap && <><h3>{snap.title}</h3><p className="text-xs text-muted">{snap.asOf} · 命中 {snap.matched} 只 · 本次保存 {snap.stocks.length} 只 · {snap.version}</p>
      <p className="text-xs text-muted">{snap.validation}</p>
      {snap.stocks.map(s=><details key={s.symbol} className="border-t border-border py-2"><summary className="cursor-pointer text-sm">{s.name} {s.symbol} · {names(s.report)||'无已命中条件'}</summary><div className="mt-3 space-y-3"><ReportBody report={s.report}/></div></details>)}
      <h3 className="pt-3 font-medium">模型解读</h3>
      <p className="text-xs text-muted">模型复核快照中前 5 只股票，结合证据解释信号是否一致，并给出下次收盘的观察条件。点击后使用砺金自己的模型配置。</p>
      {ai?.status==='completed'?<><p className="text-xs text-muted">{ai.model}</p>{ai.items?.map(v=><div className="space-y-1 border-t border-border pt-2 text-sm" key={v.symbol}>
        <strong>{v.symbol} · 信号{v.assessment}</strong><p>模型推论 · {v.reason}</p><p>后续观察 · {v.watch}</p>
        <p className="text-xs text-muted">引用数据 · {v.facts.join('；')}</p><p className="text-xs text-muted">局限 · {v.risk}</p></div>)}</>:
        <><button className={primary} disabled={!configured||!snap.stocks.length||busy||ai?.status==='running'} onClick={explain}>{busy||ai?.status==='running'?'解读中…':'解读这份快照'}</button> {!configured&&<Link className={link} to="/settings?tab=ai">配置模型</Link>}{ai?.message&&<p role="status">{ai.message}</p>}</>}
      <Err e={error}/></>}
  </section>
}
function History({id,catalog,view}:{id:string;catalog:Catalog;view:(s:string)=>void}){
  const history=useQuery({queryKey:['native-history',id],queryFn:({signal})=>research<Summary[]>('jobs',signal),retry:false})
  return <>{id&&<Detail key={id} id={id} configured={catalog.modelConfigured}/>}<section className={panel}><h2 className="font-medium">最近研究记录</h2><Err e={history.error}/>
    {history.data?.length===0&&<p className="text-sm text-muted">从规则选股或个股分析保存第一份快照。</p>}
    {history.data?.map(j=><button key={j.id} className="flex w-full items-center justify-between gap-2 border-t border-border py-2 text-left text-sm" onClick={()=>view(j.id)}>
      <span className={link}>{j.title}</span><time>{new Date(j.createdAt).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'})}</time></button>)}</section></>
}
export function StockResearch(){
  const [params,setParams]=useSearchParams()
  const tab=tabs.find(([k])=>k===params.get('tab'))?.[0]||'screen'
  const cat=useQuery({queryKey:['native-catalog'],queryFn:({signal})=>research<Catalog>('catalog',signal),retry:false})
  function view(id:string){setParams({tab:'jobs',job:id})}
  function openStock(symbol:string,day=''){setParams({tab:'stock',symbol,...(day?{day}:{})})}
  return <><PageHeader title="选股研究" subtitle="砺金 · Python 收盘研究" right={<Link className={link} to="/?view=live">盘中实时看板</Link>}/><main className="mx-auto max-w-6xl space-y-4 px-4 py-5 sm:px-8">
    <nav aria-label="选股研究" className="flex gap-2 border-b border-border">{tabs.map(([k,label])=><button key={k} className={'border-b-2 px-3 py-2 text-sm '+(k===tab?'border-violet-500 font-medium':'border-transparent text-muted')} onClick={()=>setParams({tab:k})}>{label}</button>)}</nav>
    <Err e={cat.error}/>{cat.isPending&&<p>正在读取研究目录…</p>}{cat.data&&(tab==='stock'?<Individual symbol={params.get('symbol')||''} day={params.get('day')||''} choose={s=>openStock(s)} onSaved={view}/>:
      tab==='jobs'?<History id={params.get('job')||''} catalog={cat.data} view={view}/>:<Screen catalog={cat.data} openStock={openStock} onSaved={view}/>)}</main></>
}

