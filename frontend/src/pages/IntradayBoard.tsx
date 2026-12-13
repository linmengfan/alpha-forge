import { EmotionRadar, type RadarAxis } from '@/components/EmotionRadar'
import { TrendResearchWidget } from '@/components/TrendResearchWidget'
import { Modal } from '@/components/Modal'
import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Activity, RefreshCw } from 'lucide-react'
import { api } from '@/lib/api'
import { StockFinancialSearch } from '@/components/financials/StockFinancialSearch'

type Quote = {symbol:string;name:string;price:number;pct:number;at:string;amount:number|null;industry?:string}
type Sector = {name:string;count:number;pct:number;up?:number;score?:number}
type LimitPick = {symbol:string;name:string;pct:number;amount:number|null;industry?:string;seal?:'sealed'|'price';limitPct?:number}
type Point = {
  day:string;phase:string;sourceFrom:string;sourceTo:string;collected:string;coverage:number;universe:number
  missing:number;invalid:number;stale:number;up:number;flat:number;down:number;strong:number;weak:number
  meanPct:number;medianPct:number;amount:number|null;amountCount:number;errors:string[]
  indices:{symbol:string;name:string;price:number|null;pct:number|null;at:string|null}[]
  distribution:{label:string;count:number}[];gainers:Quote[];losers:Quote[];active:Quote[]
  sectors?:Sector[];sectorsUp:Sector[];sectorsDown:Sector[]
  concepts?:Sector[];conceptsUp?:Sector[];conceptsDown?:Sector[]
  limitUps?:LimitPick[]
}
type LiveEmotion = { axes: (RadarAxis & { detail: string })[]; score: number | null; used: number; label: string }
type Board = {emotion:LiveEmotion|null;phase:string;phaseLabel:string;tradingDate:string;now:string;live:boolean;sample:Point|null;
  turnoverTrend:{minute:number;amount:number;count:number;asOf:string;source:string}[];
  trend:{minute:number;up:number;down:number;coverage:number;asOf:string}[];attempt:{at:string;error:string|null}|null}
type Stock = {symbol:string;name:string;at:string|null;price:number|null;pct:number|null;amount:number|null;day:string;current:boolean;phase:string}
const section='min-w-0 rounded-card border border-border bg-surface p-4'
const txt='text-xs text-muted'
const root='/api/shared-stock/intraday-board'
async function read<T>(url:string,signal?:AbortSignal):Promise<T>{
  const response=await fetch(url,{signal,cache:'no-store'})
  if(!response.ok){const body=await response.json().catch(()=>({}));throw new Error(typeof body.detail==='string'?body.detail:'行情读取失败')}
  return response.json()
}
function pct(v:number|null){return v==null?'—':(v>0?'+':'')+v.toFixed(2)+'%'}
function color(v:number|null){return v==null||v===0?'text-muted':v>0?'text-bull':'text-bear'}
function amount(v:number|null){
  if(v==null)return '—'
  if(v>=1e12)return (v/1e12).toFixed(2)+' 万亿'
  if(v>=1e8)return (v/1e8).toFixed(2)+' 亿'
  return (v/1e4).toFixed(1)+' 万'
}
const clock=(v?:string|null)=>v?.slice(11,19)||'—'
const stamp=(v?:string|null)=>v?v.slice(0,10)+' '+clock(v):'—'
const lineTitle='mb-3 flex items-baseline justify-between gap-3'
function PanelTitle({title,info}:{title:string;info?:string}){
  return <div className={lineTitle}><h2 className="text-sm font-semibold">{title}</h2>{info&&<span className={txt}>{info}</span>}</div>
}
type PlotPoint={minute:number;value:number;label:string}
function Line({points,percent=false,cumulative=false,label}:{points:PlotPoint[];percent?:boolean;cumulative?:boolean;label:string}){
  const data=points.filter(p=>Number.isFinite(p.value))
  if(!data.length)return <p className={txt+' py-8 text-center'}>暂无可核验的分时记录</p>
  const lo=Math.min(...data.map(p=>p.value)),hi=Math.max(...data.map(p=>p.value))
  const pad=Math.max((hi-lo)*0.12,Math.abs(hi)*0.0005,0.01)
  const low=percent||cumulative?0:lo-pad,high=percent?100:hi+pad
  const x=(m:number)=>42+Math.max(0,Math.min(240,m>=780?120+m-780:Math.min(120,m-570)))*1.95
  const y=(v:number)=>115-(v-low)/(high-low)*99
  const segments:PlotPoint[][]=[]
  for(const p of data){const last=segments.at(-1)?.at(-1)
    if(!last||p.minute-last.minute>3||(last.minute<780&&p.minute>=780))segments.push([])
    segments[segments.length-1].push(p)
  }
  const format=(v:number)=>v.toFixed(percent||cumulative?0:2)+(percent?'%':'')
  return <svg viewBox="0 0 545 142" role="img" aria-label={label} className="w-full">
    {[low,(high+low)/2,high].map(v=><g key={v}><line x1="42" x2="510" y1={y(v)} y2={y(v)} stroke="currentColor" className="text-border"/>
      <text x="36" y={y(v)+3} textAnchor="end" fill="currentColor" className="text-muted" fontSize="9">{format(v)}</text></g>)}
    <line x1={x(690)} x2={x(690)} y1="16" y2="115" stroke="currentColor" className="text-border" strokeDasharray="3 4"/>
    {cumulative && segments.map((s,i)=>{const prev=segments[i-1]?.at(-1),next=s[0]
      if(!prev||next.minute-prev.minute>30||(prev.minute<780&&next.minute>=780))return null
      return <line key={i} x1={x(prev.minute)} x2={x(next.minute)} y1={y(prev.value)} y2={y(next.value)} stroke="currentColor" className="text-accent" strokeDasharray="4 4"/>
    })}
    {segments.map((s,i)=><g key={i}><polyline points={s.map(p=>x(p.minute)+','+y(p.value)).join(' ')} fill="none" stroke="currentColor" strokeWidth="2" className="text-accent"/>
      {s.map(p=><circle key={p.minute} cx={x(p.minute)} cy={y(p.value)} r={s.length===1?3:2} fill="currentColor" className="text-accent"><title>{p.label} · {format(p.value)}</title></circle>)}</g>)}
    {[[42,'09:30'],[276,'11:30 / 13:00'],[510,'15:00']].map(([px,t])=><text key={t} x={px} y="134" textAnchor="middle" fill="currentColor" className="text-muted" fontSize="10">{t}</text>)}
  </svg>
}
function Ranks({title,rows,onPick,byAmount=false}:{title:string;rows:Quote[];onPick:(s:string,n:string)=>void;byAmount?:boolean}){
  return <section className={section}><PanelTitle title={title} info="前 8 只"/>
    {rows.length===0&&<p className={txt}>本次没有符合条件的股票</p>}
    <ol className="divide-y divide-border">{rows.map((r,i)=><li key={r.symbol}><button className="grid w-full grid-cols-[1.3rem_1fr_auto] items-center gap-2 py-2 text-left hover:text-accent" onClick={()=>onPick(r.symbol,r.name)}>
      <span className={txt}>{i+1}</span><span className="truncate text-sm">{r.name}<small className="ml-2 text-muted">{r.symbol}</small></span>
      <span className={'font-mono text-xs '+(byAmount?'':color(r.pct))}>{byAmount?amount(r.amount):pct(r.pct)}</span></button></li>)}</ol></section>
}
function allGroups(full:Sector[]|undefined, up:Sector[]|undefined, down:Sector[]|undefined){
  if(full?.length)return full
  const seen=new Set<string>()
  return [...(up??[]),...(down??[])].filter(row=>seen.has(row.name)?false:(seen.add(row.name),true))
}
function GroupColumn({title,rows,onOpen,onAll}:{title:string;rows:Sector[];onOpen:(name:string)=>void;onAll:()=>void}){
  const shown=rows.slice(0,12)
  return <section className={section}><PanelTitle title={title} info={rows.length?`共 ${rows.length} 个 · 点击看个股`:'成分股涨跌幅等权平均'}/>
    {shown.length===0&&<p className={txt}>本次暂无数据</p>}
    {shown.map(row=><button key={row.name} className="flex w-full items-center justify-between gap-3 border-t border-border py-1.5 text-left text-sm hover:text-accent" onClick={()=>onOpen(row.name)}>
      <span className="min-w-0 truncate">{row.name} <small className="text-muted">{row.count} 只</small></span>
      <span className="flex shrink-0 items-center gap-3 font-mono text-xs"><span className="text-muted">{row.score??'—'}分</span><span className={color(row.pct)}>{pct(row.pct)}</span></span>
    </button>)}
    {rows.length>12&&<button className="mt-2 text-xs text-accent" onClick={onAll}>查看全部</button>}
  </section>
}
function MembersDialog({kind,name,onClose,onPick}:{kind:'industry'|'concept';name:string;onClose:()=>void;onPick:(symbol:string,name:string)=>void}){
  const query=useQuery({queryKey:['board-members',kind,name],queryFn:({signal})=>read<{count:number;rows:Quote[]}>(`${root}/members?kind=${kind}&name=${encodeURIComponent(name)}`,signal)})
  return <Modal onClose={onClose} ariaLabel={name} panelClassName="max-h-[80vh] w-[min(560px,calc(100vw-2rem))] overflow-hidden rounded-card border border-border bg-surface p-4">
    <div className="mb-3 flex items-center justify-between gap-3"><h2 className="text-sm font-semibold">{name}</h2><button className="text-xs text-muted" onClick={onClose}>关闭</button></div>
    {query.isLoading&&<p className={txt}>正在读取成分股…</p>}
    {query.error&&<p className="text-xs text-amber-500">{(query.error as Error).message}</p>}
    {query.data&&<p className={txt+' mb-2'}>{query.data.count} 只 · 按涨跌幅排序 · 最多显示 80 只</p>}
    <ol className="max-h-[60vh] divide-y divide-border overflow-y-auto">{query.data?.rows.map(row=><li key={row.symbol}><button className="flex w-full items-center justify-between gap-3 py-2 text-left text-sm hover:text-accent" onClick={()=>{onPick(row.symbol,row.name);onClose()}}>
      <span className="min-w-0 truncate">{row.name}<small className="ml-2 text-muted">{row.symbol}</small></span><span className={'font-mono text-xs '+color(row.pct)}>{pct(row.pct)}</span>
    </button></li>)}</ol>
  </Modal>
}
function LimitPicks({onPick}:{onPick:(symbol:string,name:string)=>void}){
  const qc=useQueryClient()
  const [busy,setBusy]=useState(false)
  const [error,setError]=useState('')
  const query=useQuery({queryKey:['limit-up-recommendation'],queryFn:({signal})=>read<{mode:string|null;target:string|null;skill:{name:string;version:number}|null;items:{symbol:string;name:string;score:number;reason:string;already:boolean;hit?:boolean|null}[]}>('/api/shared-stock/limit-up',signal),refetchInterval:60000})
  async function refresh(){
    setBusy(true);setError('')
    try{
      const response=await fetch('/api/shared-stock/limit-up',{method:'POST'})
      const body=await response.json().catch(()=>({}))
      if(!response.ok)throw new Error(typeof body.detail==='string'?body.detail:'推荐没有完成')
      qc.setQueryData(['limit-up-recommendation'],body)
    }catch(reason){setError(reason instanceof Error?reason.message:'推荐没有完成')}
    finally{setBusy(false)}
  }
  const data=query.data
  return <section className={section}><div className="mb-2 flex items-center justify-between gap-3"><h2 className="text-sm font-semibold">涨停推荐</h2><button className="text-xs text-accent disabled:opacity-40" disabled={busy} onClick={()=>void refresh()}>{busy?'推荐中…':'按当前 Skill 推荐'}</button></div>
    <p className={txt}>{data?.skill?`策略 ${data.skill.name} 第 ${data.skill.version} 版 · ${data.mode==='agent'?'智能体从候选中选择':'规则排序'}${data.target?` · 核对 ${data.target}`:''}`:'推荐会记下当时的 Skill 版本。收盘后核对是否涨停，命中率低时自动收紧这个 Skill。'}</p>
    {error&&<p className="mt-2 text-xs text-amber-500">{error}</p>}
    {(data?.items.length??0)===0&&<p className={txt+' mt-2'}>当前没有推荐。</p>}
    <ol className="mt-1 divide-y divide-border">{data?.items.map(row=><li key={row.symbol}><button className="flex w-full items-start justify-between gap-3 py-1.5 text-left text-sm hover:text-accent" onClick={()=>onPick(row.symbol,row.name)}>
      <span className="min-w-0"><span className="block truncate">{row.name}<small className="ml-2 text-muted">{row.symbol}</small>{row.already&&<small className="ml-2 text-muted">已到涨停价</small>}</span><span className="mt-0.5 block text-xs text-muted">{row.reason}{row.hit===true?' · 收盘已涨停':row.hit===false?' · 收盘未涨停':''}</span></span>
      <span className="shrink-0 font-mono text-xs text-muted">{row.score}分</span>
    </button></li>)}</ol>
  </section>
}
function RadarPanel({board}:{board:Board}){
  const {emotion, sample}=board
  const trading=['morning','afternoon'].includes(board.phase)
  const state=trading?(board.live?'盘中':'等待新行情'):board.phaseLabel
  return <section className={section} aria-label="盘中情绪雷达">
    <PanelTitle title="情绪雷达" info={emotion ? state+' · '+emotion.label : '等待采样'}/>
    {emotion && sample ? <>
      <EmotionRadar radar={emotion.axes} score={emotion.score}/>
      <p className={txt}>源时间 {clock(sample.sourceTo)} · 有效 {emotion.used}/6 维等权计分</p>
      <details className="mt-2 border-t border-border pt-2">
        <summary className="cursor-pointer text-xs text-secondary">查看分项分数与依据</summary>
        <dl className="mt-2 space-y-2">{emotion.axes.map(axis=><div key={axis.key}>
          <dt className="text-xs font-medium">{axis.label} · {axis.value ?? '缺数据'}</dt>
          <dd className={txt}>{axis.detail}</dd></div>)}</dl>
      </details>
    </> : <p className={txt}>等待首个有效盘中快照。</p>}
  </section>
}

function StockTape({symbol,name,onPick,board}:{symbol:string;name:string;onPick:(s:string,n:string)=>void;board:Board}){
  const active=['morning','afternoon'].includes(board.phase)
  const date=board.tradingDate
  const quote=useQuery({queryKey:['board-stock',symbol,date,board.phase],queryFn:({signal})=>read<Stock>(root+'/stock/'+symbol,signal),
    retry:1,refetchInterval:active?15000:false})
  const bars=useQuery({queryKey:['board-minute',symbol,date,board.phase],queryFn:()=>api.klineMinute(symbol,date),retry:1,refetchInterval:active?60000:false})
  const q=quote.data
  const points:PlotPoint[]=[]
  for(const row of bars.data?.rows??[]){
    if(row.datetime.slice(0,10)!==date||!Number.isFinite(row.close)||row.close<=0)continue
    const m=Number(row.datetime.slice(11,13))*60+Number(row.datetime.slice(14,16))
    const nowM=Number(board.now.slice(11,13))*60+Number(board.now.slice(14,16))
    if(!((m>=570&&m<=690)||(m>=780&&m<=900))||(date===board.now.slice(0,10)&&m>nowM))continue
    points.push({minute:m,value:row.close,label:row.datetime.slice(11,16)})
  }
  points.sort((a,b)=>a.minute-b.minute)
  return <section className={section}><div className="flex flex-wrap items-center justify-between gap-2">
    <h2 className="font-semibold">个股分时</h2><div className="w-60 max-w-full"><StockFinancialSearch onSelect={onPick}/></div></div>
    <div className="mt-3 flex flex-wrap items-baseline gap-x-3 gap-y-1"><strong>{name}</strong><span className={txt}>{symbol}</span>
    <span className="font-mono text-xl">{q?.price?.toFixed(2)??'—'}</span><span className={color(q?.pct??null)}>{pct(q?.pct??null)}</span></div>
    <p className={txt+' my-2'}>{q?((active?(q.current?'盘中报价':'报价延迟'):board.phaseLabel)+' · 源时间 '+stamp(q.at)):'读取报价中…'}{quote.error&&' · 报价暂不可用'}</p>
    <Line points={points} label={name+'一分钟收盘价'}/><p className={txt}>{date} · 前复权 1 分钟线 · {points.length} 个点{points.length>0&&' · 最新 '+points.at(-1)!.label}{bars.error&&' · 分钟行情暂不可用'}</p>
  </section>
}
export function IntradayBoard(){
  const [measure,setMeasure]=useState<'amount'|'breadth'>('amount')
  const [stock,setStock]=useState({symbol:'000001.SZ',name:'平安银行'})
  const [directory,setDirectory]=useState<null|'industry'|'concept'>(null)
  const [group,setGroup]=useState<null|{kind:'industry'|'concept';name:string}>(null)
  const pick=(symbol:string,name:string)=>setStock({symbol,name})
  const qc=useQueryClient()
  const feed=useQuery({queryKey:['intraday-market-board'],queryFn:({signal})=>read<Board>(root,signal),retry:1,refetchInterval:15000,staleTime:5000})
  const v=feed.data,p=v?.sample
  const active=v&&['morning','afternoon'].includes(v.phase)
  const refresh=()=>{void feed.refetch();void qc.invalidateQueries({queryKey:['board-stock',stock.symbol]});void qc.invalidateQueries({queryKey:['board-minute',stock.symbol]})}
  const latestError=v?.attempt?.error
  return <main className="mx-auto max-w-[1720px] space-y-3 p-3 sm:p-4">
    <div className="flex flex-wrap items-center justify-between gap-2"><div className="flex flex-wrap items-center gap-3">
      <span className={'inline-flex items-center gap-1.5 rounded-full border border-border px-2 py-1 text-xs '+(v?.live?'text-emerald-500':'text-muted')}><Activity size={13}/>{v?.phaseLabel??'读取市场时段…'}{active&&(v?.live?' · 更新中':' · 等待新行情')}</span>
      <span className={txt}>沪深京 A 股 · 每分钟采样 · 北京时间</span></div>
      <button className={'inline-flex items-center gap-1 '+txt} disabled={feed.isFetching} onClick={refresh}><RefreshCw size={13} className={feed.isFetching?'animate-spin':''}/>刷新</button></div>
    {feed.error&&<p role="alert" className="text-sm text-amber-500">读取看板失败，请稍后刷新。{p?'下方保留上次观察。':''}</p>}
    {latestError&&<p role="status" className="text-xs text-amber-500">最近采样 {clock(v?.attempt?.at)} · {latestError}</p>}
    {p&&v?<><div className="flex flex-wrap justify-between gap-1 text-xs text-muted"><span>观察日期 {p.day} · 行情源时间 {clock(p.sourceFrom)}–{clock(p.sourceTo)} · 采集 {clock(p.collected)}</span>
      <span>有效覆盖 {p.coverage.toLocaleString()} / {p.universe.toLocaleString()} · 过期 {p.stale} · 无效 {p.invalid} · 缺报 {p.missing}</span></div>
      {p.errors.length>0&&<p className="text-xs text-amber-500">部分来源暂缺 · {p.errors.join('、')}</p>}
      <div className="grid grid-cols-2 gap-2 lg:grid-cols-4">{p.indices.map(i=><div className={section+' !p-3'} key={i.symbol}>
        <div className="flex justify-between"><strong className="text-sm">{i.name}</strong><span className={txt}>{i.symbol}</span></div>
        <div className="mt-1 flex items-baseline gap-2"><span className="font-mono text-xl">{i.price?.toFixed(2)??'—'}</span><span className={'font-mono text-xs '+color(i.pct)}>{pct(i.pct)}</span></div>
        <div className={txt}>{i.price==null?'本时段报价缺失':'源时间 '+clock(i.at)}</div></div>)}</div>
      <div className="grid grid-cols-2 gap-2 xl:grid-cols-4">{[
        ['上涨 / 平盘 / 下跌',<><b className="text-bull">{p.up}</b> / {p.flat} / <b className="text-bear">{p.down}</b></>,'按有效报价统计'],
        ['市场成交额',amount(p.amount),p.amountCount+' 只股票有成交额'],
        ['强势 / 弱势',<><b className="text-bull">{p.strong}</b> / <b className="text-bear">{p.weak}</b></>,'涨幅 ≥3% / 跌幅 ≥3%'],
        ['平均涨跌',<b className={color(p.meanPct)}>{pct(p.meanPct)}</b>,'中位数 '+pct(p.medianPct)]
      ].map(([label,value,note])=><section key={String(label)} className={section+' !p-3'}><div className={txt}>{label}</div><div className="my-1 font-mono text-xl font-semibold">{value}</div><div className={txt}>{note}</div></section>)}</div>
      <div className="grid gap-3 xl:grid-cols-[minmax(0,1.2fr)_minmax(0,.82fr)_minmax(0,1.2fr)]"><section className={section}><PanelTitle title="市场分时走势" info={measure==='amount'?'累计成交额 · 亿元':'上涨股票占有效报价比例'}/>
        <div className="mb-1 flex gap-3 text-xs">{([['amount','成交额'],['breadth','上涨占比']] as const).map(([k,label])=><button key={k} aria-pressed={measure===k} className={measure===k?'text-accent':'text-muted'} onClick={()=>setMeasure(k)}>{label}</button>)}</div>
        {measure==='amount'?<Line cumulative label="当日市场累计成交额" points={v.turnoverTrend.map(t=>({minute:t.minute,value:t.amount/1e8,label:clock(t.asOf)+' · '+(t.source==='archive'?'半小时归档':'分钟采样')+' · '+t.count+'只'}))}/>:
          <Line percent label="当日上涨股票占比" points={v.trend.map(t=>({minute:t.minute,value:100*t.up/t.coverage,label:clock(t.asOf)}))}/>}
        <p className={txt}>{measure==='amount'?'实际采样 '+v.turnoverTrend.length+' 个时点；虚线连接间隔较长的记录。':'有效分钟观察 '+v.trend.length+' 次'}</p>
        <div className="mt-2 border-t border-border pt-3"><PanelTitle title="涨跌幅分布" info="家数"/>
          <div className="grid grid-cols-9 gap-1">{p.distribution.map((b,i)=><div key={b.label} className="text-center font-mono text-[10px]"><div>{b.count}</div>
          <div className="flex h-14 items-end justify-center"><div className={'w-3/5 rounded-t '+(i<4?'bg-bear':i>4?'bg-bull':'bg-muted')} style={{height:(b.count/Math.max(1,...p.distribution.map(x=>x.count))*100)+'%'}}/></div><div className="mt-1 text-muted">{b.label}</div></div>)}</div></div></section>
        <RadarPanel board={v}/><StockTape key={stock.symbol} {...stock} onPick={pick} board={v}/></div>
      <div className="grid gap-3 lg:grid-cols-3"><Ranks title="涨幅榜" rows={p.gainers} onPick={pick}/><Ranks title="跌幅榜" rows={p.losers} onPick={pick}/><Ranks title="成交额榜" rows={p.active} onPick={pick} byAmount/></div>
      <div className="grid gap-3 xl:grid-cols-2">{([
        ['industry','领涨行业','领跌行业',allGroups(p.sectors,p.sectorsUp,p.sectorsDown)],
        ['concept','领涨概念','领跌概念',allGroups(p.concepts,p.conceptsUp,p.conceptsDown)],
      ] as const).map(([kind,upTitle,downTitle,rows])=>{
        const leading=rows.filter(row=>row.pct>0)
        const lagging=[...rows].reverse().filter(row=>row.pct<0)
        return <div key={kind} className="grid gap-3 sm:grid-cols-2">
          <GroupColumn title={upTitle} rows={leading} onOpen={name=>setGroup({kind,name})} onAll={()=>setDirectory(kind)}/>
          <GroupColumn title={downTitle} rows={lagging} onOpen={name=>setGroup({kind,name})} onAll={()=>setDirectory(kind)}/>
        </div>
      })}</div>
      <LimitPicks onPick={pick}/>
      {directory&&<Modal onClose={()=>setDirectory(null)} ariaLabel={directory==='industry'?'全部行业':'全部概念'} panelClassName="max-h-[80vh] w-[min(720px,calc(100vw-2rem))] overflow-hidden rounded-card border border-border bg-surface p-4">
        <div className="mb-3 flex items-center justify-between"><h2 className="text-sm font-semibold">{directory==='industry'?'全部行业':'全部概念'}</h2><button className="text-xs text-muted" onClick={()=>setDirectory(null)}>关闭</button></div>
        <ol className="max-h-[65vh] divide-y divide-border overflow-y-auto">{allGroups(directory==='industry'?p.sectors:p.concepts, directory==='industry'?p.sectorsUp:p.conceptsUp, directory==='industry'?p.sectorsDown:p.conceptsDown).map(row=><li key={row.name}><button className="flex w-full items-center justify-between gap-3 py-2 text-left text-sm hover:text-accent" onClick={()=>{setGroup({kind:directory,name:row.name});setDirectory(null)}}>
          <span className="truncate">{row.name} <small className="text-muted">{row.count} 只</small></span><span className="font-mono text-xs"><span className="mr-3 text-muted">{row.score??'—'}分</span><span className={color(row.pct)}>{pct(row.pct)}</span></span>
        </button></li>)}</ol>
      </Modal>}
      {group&&<MembersDialog kind={group.kind} name={group.name} onClose={()=>setGroup(null)} onPick={pick}/>}
    </>:v?<><p className={section}>等待首次有效市场采样。最近交易日 {v.tradingDate}。</p><RadarPanel board={v}/><StockTape {...stock} onPick={pick} board={v}/></>:<p className={txt}>正在读取盘中观察…</p>}
    <TrendResearchWidget/>
  </main>
}

