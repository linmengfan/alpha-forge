import { useEffect, useRef, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { MessageSquare, ArrowUp, ArrowUpRight, Loader2, Plus, BookOpen, Square, RotateCcw, BrainCircuit, Zap, SlidersHorizontal, Clock3, Layers3, ShieldCheck, PanelLeftOpen, PanelLeftClose, Maximize2, Minimize2, X, GitBranch, Gauge } from 'lucide-react'
import { trendRequest, requestUuid, jobLabels, type TrendJob, type SkillEntry, type AgentEvent, type ModelMode, type ResearchModel } from '@/lib/trendApi'
import { ResearchRecords } from './ResearchRecords'

const input='rounded-xl border border-border bg-base px-3 py-3 text-sm text-foreground outline-none focus:border-accent'
const button='rounded-xl border border-border px-4 py-2.5 text-sm hover:bg-elevated disabled:opacity-40 transition-colors'
const poll=()=>document.hidden?false:3000

export function TrendChat(){
  const [params,setParams]=useSearchParams(), id=params.get('job')||''
  const recordsView=params.get('view')==='records'
  const qc=useQueryClient()
  const [message,setMessage]=useState(''),[symbols,setSymbols]=useState(''),[scope,setScope]=useState('explicit'),[profile,setProfile]=useState('daily'),[asOf,setAsOf]=useState(''),[selected,setSelected]=useState<string[]>([])
  const [modelMode,setModelMode]=useState<ModelMode>('normal')
  const [limit,setLimit]=useState(3),[strategy,setStrategy]=useState(''),[actionPending,setActionPending]=useState(false)
  const actionLock=useRef(false)
  const fresh=useRef(false)
  const [historyOpen,setHistoryOpen]=useState(false),[optionsOpen,setOptionsOpen]=useState(false),[expanded,setExpanded]=useState(false)
  const transcript=useRef<HTMLDivElement>(null)
  useEffect(()=>{transcript.current?.scrollTo({top:0});setOptionsOpen(false)},[id])
  const [parent,setParent]=useState(''),[error,setError]=useState(''),[busy,setBusy]=useState(false),[cursor,setCursor]=useState(0)
  const history=useQuery({queryKey:['trend-jobs'],queryFn:()=>trendRequest<{items:{id:string;status:string;message:string;created_at:string}[]}>('/jobs'),refetchInterval:poll})
  const skills=useQuery({queryKey:['trend-skills'],queryFn:()=>trendRequest<{items:SkillEntry[];model_configured:boolean}>('/skills')})
  const models=useQuery({queryKey:['research-models'],queryFn:()=>trendRequest<{items:ResearchModel[]}>('/models')})
  const job=useQuery({queryKey:['trend-job',id],queryFn:()=>trendRequest<TrendJob>('/jobs/'+id),enabled:!!id,refetchInterval:poll})
  const events=useQuery({queryKey:['trend-events',id,cursor],queryFn:()=>trendRequest<{items:AgentEvent[];next_cursor:number}>(`/jobs/${id}/events?after=${cursor}`),enabled:!!id,refetchInterval:poll})
  const choose=(value:string)=>{if(value)fresh.current=false;setParams(value?{job:value}:{});setCursor(0);setParent('');setError('');if(window.innerWidth<1024)setHistoryOpen(false)}
  useEffect(()=>{
    if(recordsView)return
    if(id){
      try{localStorage.setItem('trend-last-job',id)}catch{/* The page still works if storage is blocked. */}
      return
    }
    if(fresh.current)return
    let saved=''
    try{saved=localStorage.getItem('trend-last-job')||''}catch{saved=''}
    const latest=saved||history.data?.items[0]?.id||''
    if(!latest)return
    setParams(prev=>{const next=new URLSearchParams(prev);next.set('job',latest);return next},{replace:true})
  },[id,recordsView,history.data,setParams])
  async function submit(){
    setBusy(true);setError('')
    try{
      const body={message,limit,strategy,model_mode:modelMode,scope:parent?'explicit':scope,symbols:parent?[]:symbols.trim().split(/[\s,，;；]+/).filter(Boolean).map(s=>s.toUpperCase()),profile,as_of:parent?null:asOf||null,selected_skills:selected,parent_id:parent||null}
      const fingerprint=JSON.stringify(body)
      let pending: {fingerprint:string;id:string}|null=null
      try{pending=JSON.parse(sessionStorage.getItem('trend-pending')||'null')}catch{/* Retry the same user submission if its response was lost. */}
      const requestId=pending?.fingerprint===fingerprint?pending.id:requestUuid()
      sessionStorage.setItem('trend-pending',JSON.stringify({fingerprint,id:requestId}))
      const result=await trendRequest<TrendJob>('/jobs',{...body,request_id:requestId})
      sessionStorage.removeItem('trend-pending');choose(result.id);setMessage('');qc.invalidateQueries({queryKey:['trend-jobs']})
    }catch(e){setError((e as Error).message)}finally{setBusy(false)}
  }
  async function action(kind:string){
    if(actionLock.current)return
    actionLock.current=true;setActionPending(true);setError('')
    try{
      await qc.cancelQueries({queryKey:['trend-job',id]})
      const result=await trendRequest<TrendJob>(`/jobs/${id}/${kind}`,{})
      qc.setQueryData(['trend-job',id],result)
      await qc.invalidateQueries({queryKey:['trend-jobs']})
    }catch(e){setError((e as Error).message)}finally{
      actionLock.current=false;setActionPending(false)
      qc.invalidateQueries({queryKey:['trend-job',id]})
    }
  }
  const data=job.data,p=data?.payload,active=data&&['QUEUED','RUNNING'].includes(data.status)
  const chosenModel=models.data?.items.find(m=>m.mode===modelMode)
  const skillTitles:Record<string,string>={'trend-evidence':'趋势证据','six-dimension-review':'六维研判','intraday-observation':'盘中观察','fund-flow-explanation':'资金解读','risk-evidence-review':'风险核验'}
  const starters=[
    {icon:GitBranch,title:'今天资金去哪了',hint:'板块资金流向简报',question:'今天资金都跑哪里去了'},
    {icon:Gauge,title:'市场环境如何',hint:'情绪与涨跌结构',question:'现在市场环境怎么样'},
    {icon:Zap,title:'读懂一只股票',hint:'拆解趋势与资金证据',question:'分析000001的日线趋势，说明技术和资金缺口'},
    {icon:BookOpen,title:'看财报与基本面',hint:'财务质量与估值缺口',question:'分析600519最新财报，说明基本面与估值缺口'},
    {icon:Layers3,title:'对比不同机会',hint:'同一口径，多股比较',question:'比较600519与000001的趋势依据'},
    {icon:ShieldCheck,title:'检视我的持仓',hint:'核对持有股票的风险',question:'分析我标记持有的股票'},
  ]
  const marketMode=p?.mode==='market'||!!p?.market_report||!!p?.market_evidence?.length
  return <div className="h-full min-h-0 w-full flex flex-col overflow-hidden text-foreground" data-testid="trend-workspace">
    <header className="shrink-0 min-h-16 flex flex-wrap items-center justify-between gap-2 border-b border-border px-4 lg:px-6 py-3">
      <div className="flex items-center gap-3 min-w-0"><button aria-label={historyOpen?'收起研究历史':'展开研究历史'} aria-expanded={historyOpen} onClick={()=>setHistoryOpen(!historyOpen)} className="p-2 rounded-lg hover:bg-elevated text-secondary">{historyOpen?<PanelLeftClose size={20}/>:<PanelLeftOpen size={20}/>}</button><MessageSquare className="text-accent hidden sm:block" size={21}/><h1 className="text-lg font-semibold">智能问答</h1><span className="hidden xl:block text-xs text-muted">砺金 · A 股研究工作台</span></div>
      <div className="flex items-center gap-1 sm:gap-2 text-xs"><button className="rounded-lg px-3 py-2 hover:bg-elevated flex items-center gap-1.5" onClick={()=>{fresh.current=true;try{localStorage.removeItem('trend-last-job')}catch{/* ignore */};choose('');setMessage('')}}><Plus size={15}/><span>新对话</span></button><Link className="rounded-lg px-3 py-2 hover:bg-elevated text-secondary hidden sm:block" to="/skills">Skill 管理</Link><Link className="rounded-lg px-3 py-2 hover:bg-elevated text-secondary flex items-center gap-1" to="/settings?tab=ai">模型配置<ArrowUpRight size={14}/></Link></div>
    </header>
    <nav aria-label="研究视图" className="shrink-0 flex gap-5 border-b border-border px-5 lg:px-8 text-sm"><button onClick={()=>setParams(id?{job:id}:{})} className={`py-3 border-b-2 ${!recordsView?'border-accent text-accent':'border-transparent text-secondary'}`}>对话</button><button onClick={()=>setParams(id?{job:id,view:'records'}:{view:'records'})} className={`py-3 border-b-2 ${recordsView?'border-accent text-accent':'border-transparent text-secondary'}`}>研究记录与复盘</button></nav>
    <div className="relative flex flex-1 min-h-0 min-w-0">
      {historyOpen&&<>
        <button className="absolute inset-0 z-20 bg-black/40 lg:hidden" aria-label="关闭研究历史遮罩" onClick={()=>setHistoryOpen(false)}/>
        <aside aria-label="研究历史" className="absolute lg:static inset-y-0 left-0 z-30 lg:z-auto w-64 shrink-0 border-r border-border bg-surface flex flex-col p-4 shadow-xl lg:shadow-none">
          <div className="flex items-center justify-between mb-4"><h2 className="text-sm font-medium flex gap-2 items-center"><Clock3 size={16}/>最近研究</h2><button aria-label="关闭研究历史" onClick={()=>setHistoryOpen(false)} className="p-1.5 rounded hover:bg-elevated"><X size={15}/></button></div>
          {history.error&&<p className="text-danger text-xs">{history.error.message}</p>}
          <div className="flex-1 min-h-0 overflow-y-auto space-y-2">{history.data?.items.map(h=><button key={h.id} onClick={()=>choose(h.id)} className={`w-full rounded-xl border p-3 text-left transition-colors ${id===h.id?'border-accent/30 bg-accent/10':'border-transparent hover:bg-elevated'}`}><p className="text-sm leading-6 line-clamp-2">{h.message}</p><p className="mt-2 text-[11px] text-muted">{jobLabels[h.status]} · {new Date(h.created_at).toLocaleDateString('zh-CN')}</p></button>)}</div>
          {!history.isLoading&&!history.data?.items.length&&<p className="text-xs text-muted leading-6">研究记录将保存在这里。</p>}
          <p className="mt-4 pt-4 border-t border-border text-[11px] leading-5 text-muted">离开页面后，研究仍会继续。<br/>报告与依据会一并保留。</p>
        </aside>
      </>}
      <div className="flex flex-col flex-1 min-w-0 min-h-0">
        {recordsView?<ResearchRecords onOpen={choose}/>:<>
        <div ref={transcript} role="region" aria-label="对话内容" tabIndex={0} className="flex-1 min-h-0 overflow-y-auto overscroll-contain px-4 py-5 lg:px-8 lg:py-7 space-y-5 outline-none" data-testid="trend-transcript">
          {!id&&<section className="h-full min-h-64 flex flex-col justify-center items-center text-center py-6">
            <span className="rounded-2xl bg-accent/10 p-4 text-accent"><MessageSquare size={30}/></span>
            <h2 className="mt-6 text-2xl sm:text-3xl font-semibold tracking-tight">今天想研究什么？</h2>
            <p className="mt-3 text-sm sm:text-[16px] text-secondary leading-7">个股、筛选，或资金/板块/大盘/指数/异动等全市场问题都可以问。</p>
            <div className="flex flex-wrap justify-center gap-3 mt-7">{starters.map(q=><button key={q.title} onClick={()=>{setMessage(q.question);setParent('');setScope('explicit');setSymbols('');setAsOf('');document.getElementById('research-question')?.focus()}} className="flex items-center gap-2 rounded-xl border border-border px-4 py-3 text-sm text-secondary hover:border-accent/50 hover:text-foreground"><q.icon size={16} className="text-accent"/>{q.title}</button>)}</div>
            <p className="mt-6 text-xs text-muted">结论附带研究依据，可随时追问与核对。</p>
          </section>}
        {job.error&&<p className="text-sm text-danger">{job.error.message}</p>}
        {data&&<section className="rounded-2xl border border-border bg-surface p-5 lg:p-7 space-y-3"><div className="flex justify-between gap-3"><h2 className="font-medium text-lg leading-8 whitespace-pre-wrap break-words min-w-0">{p?.message}</h2><span className="shrink-0 text-xs text-accent">{active&&<Loader2 size={13} className="inline animate-spin mr-1"/>}{jobLabels[data.status]}</span></div>
          <div className="flex flex-wrap items-center gap-2">{active?<button className={button} disabled={actionPending} onClick={()=>action('cancel')}><Square size={12} className="inline mr-1"/>取消</button>:data.status!=='COMPLETED'&&<button className={button} disabled={actionPending} onClick={()=>action('resume')}><RotateCcw size={12} className="inline mr-1"/>{actionPending?'正在提交…':'重试未完成项'}</button>}{(!!p?.items?.length||!!p?.market_report)&&<button className={button} onClick={()=>{setParent(id);setMessage('解释这份报告的主要依据与证据缺口');document.getElementById('research-question')?.focus()}}>追问原报告</button>}<span className="text-xs text-muted">{marketMode?(p?.market_report?'市场简报已生成':active?'正在整理市场证据…':p?.market_evidence?.length?`已冻结 ${p.market_evidence.length} 类市场证据`:'正在准备市场证据'):p?.items?.length?`范围 ${p.items.length} · 已完成 ${p.items.filter(i=>i.status==='COMPLETED').length} · 未完成 ${p.items.filter(i=>i.status==='FAILED').length}`:active?'正在准备范围与证据':'尚未生成研究范围'}</span></div>
          <p className="flex flex-wrap items-center gap-2 text-xs text-secondary"><BrainCircuit size={14}/>{p?.model?.role==='deep'?'深度研究':p?.model?.role==='normal'?'普通推理':'原通用模型'}<span className="text-muted">· {p?.model?.model||'历史任务'}</span></p>
          {!active&&p?.error&&<div className="flex flex-wrap items-center gap-3"><p className="text-sm text-danger">{p.error}</p><button className="text-xs text-accent underline" onClick={()=>{const text=p.message;choose('');setMessage(text);document.getElementById('research-question')?.focus()}}>修改问题</button></div>}{p?.time_note&&<p className="text-xs text-muted">{p.time_note}</p>}
          <details className="text-xs text-muted"><summary className="cursor-pointer">本次 Skill 版本与证据指纹</summary><div className="mt-2 break-all">{p?.skills.map(s=><p key={s.name}>{s.name} · v{s.version} · {s.digest.slice(0,12)}</p>)}<p className="mt-2">证据 {p?.evidence_hash||'准备中'}</p></div></details>
        </section>}
        {p?.selection&&<section className="rounded-2xl border border-accent/20 bg-accent/5 p-5 space-y-4" aria-label="筛选候选名单">
          <div className="flex flex-wrap justify-between gap-3"><h3 className="text-lg font-medium">筛选候选 · {p.selection.selected} / {p.selection.requested??p.selection.selected} 只</h3><span className="text-xs text-secondary">行情截止 {p.selection.as_of}</span></div>
          <p className="text-sm text-secondary leading-6">范围 {p.selection.scope==='holding'?'持有股票':p.selection.scope==='watchlisted'?'自选股票':'A 股'} · 可评估 {p.selection.universe??p.selection.scanned} 只 · 符合条件 {p.selection.matched} 只</p>
          <p className="text-xs text-muted leading-6">规则：{p.selection.rule_label||p.selection.rule}。{p.selection.sort}。{p.selection.selected<(p.selection.requested??0)&&'符合条件的股票不足，不补足数量。'}</p>
          <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-5 gap-2">{p.items?.map((item,i)=><button key={item.symbol} onClick={()=>document.getElementById('trend-stock-'+item.symbol)?.scrollIntoView({block:'start',behavior:'smooth'})} className="text-left rounded-xl border border-border bg-surface p-3 hover:border-accent/40"><p className="text-sm">{i+1}. {item.name}</p><p className="text-xs text-muted mt-1">{item.symbol} · {jobLabels[item.status]}</p><p className="text-xs text-accent mt-2">评估涨跌幅 {item.rule.referenceMovePct==null?'—':(item.rule.referenceMovePct>0?'+':'')+item.rule.referenceMovePct.toFixed(2)+'%'}</p></button>)}</div>
          <p className="text-xs text-warning leading-6">{p.selection.note}</p>
        </section>}
        {data&&<div className="flex items-center gap-2 text-sm text-secondary"><MessageSquare size={17} className="text-accent"/>砺金的研究回复{active&&<span className="text-xs text-muted">正在整理证据与解释…</span>}</div>}
        {p?.market_report&&<section className="rounded-2xl border border-accent/20 bg-accent/5 p-5 lg:p-7 space-y-4" aria-label="市场研究简报">
          <div className="flex flex-wrap justify-between gap-3"><h3 className="text-lg font-medium">市场研究简报</h3><span className="text-xs text-secondary">{(p.market_topics||[]).join(' · ')||'market'}</span></div>
          <h4 className="text-xl font-semibold leading-8">{p.market_report.headline}</h4>
          <ul className="space-y-2 text-[16px] leading-7 text-foreground list-disc pl-5">{p.market_report.findings.map((f,i)=><li key={i}>{f}</li>)}</ul>
          <div className="grid md:grid-cols-3 gap-3">
            <article className="rounded-xl border border-border bg-surface p-4"><h5 className="text-xs text-muted mb-2">流向</h5><p className="text-sm leading-6 whitespace-pre-wrap">{p.market_report.flows}</p></article>
            <article className="rounded-xl border border-border bg-surface p-4"><h5 className="text-xs text-muted mb-2">风险</h5><p className="text-sm leading-6 whitespace-pre-wrap">{p.market_report.risks}</p></article>
            <article className="rounded-xl border border-border bg-surface p-4"><h5 className="text-xs text-muted mb-2">缺口</h5><p className="text-sm leading-6 whitespace-pre-wrap">{p.market_report.gaps}</p></article>
          </div>
          <p className="text-[10px] text-muted break-all">依据 {p.market_report.evidence.join('、')}</p>
          {!!p.market_evidence?.length&&<details className="text-xs"><summary className="cursor-pointer text-secondary">查看冻结市场证据</summary><div className="mt-3 space-y-2">{p.market_evidence.map(e=><div key={e.id} className="rounded-lg border border-border bg-base p-3"><p className="font-mono text-[11px] text-accent">{e.id}</p><p className="mt-1 text-secondary">{e.summary}</p></div>)}</div></details>}
        </section>}
        {p?.items?.map(item=><section id={'trend-stock-'+item.symbol} key={item.symbol} className="rounded-2xl border border-border bg-surface p-5 lg:p-7 space-y-4"><div className="flex flex-wrap justify-between gap-2"><h3 className="font-semibold">{item.name} <span className="font-mono text-xs text-muted">{item.symbol}</span></h3><span className="text-xs text-secondary">行情截止 {item.as_of} · {jobLabels[item.status]}</span></div>
          <div className="grid grid-cols-2 md:grid-cols-4 gap-3">{[['趋势',item.rule.direction],['趋势分',item.rule.score??'—'],['评估涨跌幅（参考）',item.rule.referenceMovePct==null?'—':item.rule.referenceMovePct+'%'],['研究建议',item.rule.action]].map(([k,v])=><div key={k} className="bg-base rounded-lg p-3"><div className="text-xs text-muted">{k}</div><div className="mt-1 font-mono text-[16px] text-foreground">{v}</div></div>)}</div>
          <p className="text-xs text-muted">评估幅度是公式参考值，不是上涨概率。<Link className="text-accent ml-2" to={`/trend-records?job=${data?.id}`}>查看实际涨幅与盘后总结 →</Link></p><p className="text-xs text-muted">规则 {item.rule.version} · 样本 {item.rule.observations??'—'} · 目标交易日 {item.target_date??'日历未确认'}</p>
          <div className="text-xs text-warning space-y-1">{item.rule.missing.map((m,i)=><p key={i}>{m}</p>)}</div>
          {item.error&&<p className="text-sm text-danger">{item.error}</p>}
          {item.report&&<div className="grid xl:grid-cols-2 gap-5">{["基本面","估值","行业与宏观","技术面","资金面","情绪与事件"].map(name=>[name,item.report!.sections[name]] as const).map(([name,s])=><article key={name} className="rounded-2xl border border-border p-5"><h4 className="text-sm font-medium text-accent">{name}</h4><p className="text-[16px] text-foreground leading-8 mt-3 whitespace-pre-wrap break-words">{s.finding}</p>{s.gap&&<p className="text-xs text-secondary mt-2">缺口：{s.gap}</p>}<p className="text-[10px] mt-2 text-muted break-all">依据 {s.evidence.join('、')||'尚无对应证据'}</p></article>)}</div>}
          <p className="text-xs text-secondary">已加载 Skill：{item.loaded?.join('、')||'尚未加载'}</p>
          <details className="text-xs"><summary className="cursor-pointer text-secondary">查看冻结证据</summary><pre className="mt-3 p-3 rounded bg-base whitespace-pre-wrap break-all max-h-80 overflow-auto">{JSON.stringify(item.evidence,null,2)}</pre></details>
        </section>)}
        {!!id&&<details className="rounded-xl border border-border p-4 text-xs"><summary className="cursor-pointer flex gap-2 items-center"><BookOpen size={14}/>工具过程与模型用量</summary><div className="space-y-2 mt-3">{events.data?.items.map(e=><div key={e.id} className="border-b border-border py-2"><span className="text-muted mr-2">{new Date(e.created_at).toLocaleTimeString('zh-CN')}</span>{e.payload.tool||e.kind} {e.payload.symbol} {e.payload.status}{e.payload.error&&<p className="text-danger mt-1">{e.payload.error}</p>}{e.payload.arguments&&<p className="text-muted break-all mt-1">{e.payload.arguments}</p>}{e.kind==='model_response'&&<span className="ml-2 text-secondary">Token {e.payload.usage?.total_tokens??'提供方未返回'}</span>}</div>)}{events.data?.items.length===100&&<button className={button} onClick={()=>setCursor(events.data!.next_cursor)}>后续记录</button>}{cursor>0&&<button className={button} onClick={()=>setCursor(0)}>从头查看</button>}</div></details>}
        </div>
        <section aria-label="对话输入区" className="relative shrink-0 border-t border-border bg-surface px-3 sm:px-5 lg:px-8 pt-3 pb-3" data-testid="trend-composer">
          {optionsOpen&&<div className="absolute z-20 inset-x-3 sm:inset-x-5 bottom-full mb-2 max-h-[65dvh] overflow-y-auto rounded-2xl border border-border bg-surface shadow-2xl p-5" role="region" aria-label="研究范围与 Skill">
            <div className="flex justify-between items-center mb-5"><h3 className="text-sm font-medium">研究范围与 Skill</h3><button aria-label="关闭研究选项" onClick={()=>setOptionsOpen(false)} className="p-1 hover:bg-elevated rounded"><X size={17}/></button></div>
            <div className="space-y-5">
                {!parent&&<div className="grid sm:grid-cols-2 gap-4">
                  <label className="text-xs text-secondary">股票代码<input aria-label="股票代码" value={symbols} onChange={e=>setSymbols(e.target.value)} placeholder="可留空，从问题中识别；最多十只" className={input+' w-full mt-2'}/></label>
                  <label className="text-xs text-secondary">研究范围<select aria-label="研究范围" className={input+' w-full mt-2'} value={scope} onChange={e=>setScope(e.target.value)}><option value="explicit">自动识别问题（个股 / 选股）</option><option value="holding">持有股票</option><option value="watchlisted">自选股票</option><option value="screen">全 A 股技术筛选</option></select></label>
                  <label className="text-xs text-secondary">选股数量（问题中的明确数量优先）<select aria-label="选股数量" className={input+' w-full mt-2'} value={limit} onChange={e=>setLimit(Number(e.target.value))}>{Array.from({length:10},(_,i)=>i+1).map(n=><option key={n} value={n}>{n} 只候选</option>)}</select></label>
                  <label className="text-xs text-secondary">筛选规则<select aria-label="筛选规则" className={input+' w-full mt-2'} value={strategy} onChange={e=>setStrategy(e.target.value)}><option value="">自动识别 / 综合技术条件</option><option value="bullish_alignment">均线多头</option><option value="trend_breakout">放量创新高</option><option value="volume_price_surge">放量上穿均线</option><option value="small_float">小盘观察</option><option value="small_float_strong_flow">小盘强势资金</option></select></label>
                  <label className="text-xs text-secondary">行情类型<select aria-label="研究模式" className={input+' w-full mt-2'} value={profile} onChange={e=>setProfile(e.target.value)}><option value="daily">收盘趋势</option><option value="intraday">盘中归档观察</option></select></label>
                  <label className="text-xs text-secondary">行情截止日期（留空使用最新数据）<input aria-label="行情截止日期" type="date" value={asOf} onChange={e=>setAsOf(e.target.value)} className={input+' w-full mt-2'}/></label>
                </div>}
                <div><p className="text-xs text-secondary mb-3">研究 Skill <span className="text-muted ml-2">留空由模型按需调用，也可在问题中使用 /skill-name</span></p><div className="flex flex-wrap gap-2">{skills.data?.items.filter(s=>s.enabled&&s.definition.user_invocable).map(s=><label key={s.name} title={s.definition.description} className={`cursor-pointer rounded-xl border px-3 py-2.5 flex items-center gap-2 text-xs ${selected.includes(s.name)?'border-accent/40 text-accent bg-accent/5':'border-border text-secondary'}`}><input type="checkbox" checked={selected.includes(s.name)} onChange={e=>setSelected(e.target.checked?[...selected,s.name]:selected.filter(n=>n!==s.name))}/>{skillTitles[s.name]||s.name}</label>)}</div></div>
            </div>
          </div>}
          {parent&&<p className="text-xs text-accent mb-2 flex items-center gap-2">追问原报告 · 沿用冻结证据<button onClick={()=>setParent('')} className="underline">改为新研究</button></p>}
          <div className="relative rounded-xl border border-border bg-base focus-within:border-accent/50 transition-colors">
            <textarea id="research-question" aria-label="研究问题" value={message} onChange={e=>setMessage(e.target.value)} onKeyDown={e=>{if(e.key!=='Enter'||e.shiftKey||e.nativeEvent.isComposing||e.keyCode===229)return;e.preventDefault();if(!busy&&message.trim()&&chosenModel?.configured)submit()}} placeholder={parent?'继续追问这份报告的依据、风险或缺口…':'输入研究问题，或用 /skill-name 指定 Skill…'} maxLength={2000} className={`block w-full resize-none bg-transparent px-4 py-3 pr-12 text-[16px] text-foreground leading-7 outline-none placeholder:text-muted/70 ${expanded?'h-[min(32dvh,280px)]':'h-24 sm:h-28'}`}/>
            <button aria-label={expanded?'收起输入框':'放大输入框'} aria-expanded={expanded} onClick={()=>setExpanded(!expanded)} className="absolute top-2 right-2 p-2 text-muted hover:text-foreground hover:bg-elevated rounded-lg">{expanded?<Minimize2 size={16}/>:<Maximize2 size={16}/>}</button>
          </div>
          {(error||skills.error||models.error)&&<p role="alert" className="text-sm text-danger mt-2 max-h-16 overflow-y-auto">{error||skills.error?.message||models.error?.message}</p>}
          {chosenModel&&!chosenModel.configured&&<p className="text-xs text-warning mt-2">{chosenModel.issue}。<Link className="underline" to="/settings?tab=ai">前往配置</Link></p>}
          <div className="flex flex-wrap items-center justify-between gap-2 mt-3">
            <div className="flex flex-wrap items-center gap-2 sm:gap-3">
              <div className="inline-flex rounded-lg border border-border p-0.5" role="group" aria-label="选择研究模型">{(['normal','deep'] as const).map(mode=>{const Icon=mode==='deep'?BrainCircuit:Zap;return <button key={mode} aria-pressed={modelMode===mode} onClick={()=>setModelMode(mode)} className={`flex items-center gap-1.5 rounded-md px-2.5 sm:px-3 py-2 text-xs transition-colors ${modelMode===mode?'bg-accent/15 text-accent':'text-secondary hover:bg-elevated'}`}><Icon size={15}/>{mode==='deep'?'深度研究':'普通推理'}</button>})}</div>
              <button aria-expanded={optionsOpen} onClick={()=>setOptionsOpen(!optionsOpen)} className={`flex gap-1.5 items-center rounded-lg px-2 py-2 text-xs hover:bg-elevated ${optionsOpen?'text-accent':'text-secondary'}`}><SlidersHorizontal size={15}/><span>研究选项</span>{selected.length>0&&<span className="text-accent">{selected.length}</span>}</button>
              <span className="hidden xl:inline text-[11px] text-muted">{chosenModel?.config.model||'模型未配置'}</span>
            </div>
            <button onClick={submit} disabled={busy||!message.trim()||!chosenModel?.configured} className="rounded-xl bg-accent text-white px-4 sm:px-6 py-2.5 text-sm font-medium flex items-center gap-2 hover:brightness-110 disabled:opacity-40">{busy?<Loader2 className="animate-spin" size={17}/>:<ArrowUp size={17}/>}发送</button>
          </div>
          <div className="hidden sm:flex justify-between gap-2 mt-2 text-[11px] text-muted"><span>每股最多六轮调用，仅提交研究后使用额度。</span><span>Enter 发送 · Shift + Enter 换行</span></div>
        </section>
        </>}
      </div>
    </div>
  </div>
}
