import { useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowDown, ArrowUp, ArrowUpDown, BriefcaseBusiness, ChevronLeft, ChevronRight, Pin, Search, Star } from 'lucide-react'
import { api, type CatalogStock, type StockFlag } from '@/lib/api'
import { QK } from '@/lib/queryKeys'
import { cn } from '@/lib/cn'
import { StockPreviewDialog } from '@/components/StockPreviewDialog'
import { WatchlistGroupBar, WatchlistGroupPicker } from '@/components/WatchlistGroups'

const input = 'h-8 rounded-md border border-border bg-base px-2 text-xs text-foreground'
const scopes = [['all', '全部'], ['watch', '自选'], ['groups', '我的分组']] as const
const venues = [['', '全部交易所'], ['SH', '上证'], ['SZ', '深证'], ['BJ', '北交所']]
const boards = [['', '全部板块'], ['主板','主板'], ['创业板','创业板'], ['科创板','科创板'], ['北交所','北交所']]
const marks = [['', '全部标记'], ['holding', '持有'], ['pinned','置顶']]
const moves = [['', '全部涨跌'], ['up','上涨'], ['down','下跌'], ['flat','平盘'], ['missing','暂无行情']]
const sortable = [['code','代码'], ['name','股票名称'], ['price','收盘价'], ['pct','涨跌幅'], ['amount','成交额'], ['turnover','换手率']] as const
const number = (v: number | null, digits=2) => v == null ? '—' : v.toLocaleString('zh-CN', {minimumFractionDigits:digits, maximumFractionDigits:digits})
const money = (v:number|null) => v == null ? '—' : v >= 1e8 ? number(v/1e8)+'亿' : number(v/1e4)+'万'

function Filter({label, items, value, change}: { label:string; items:string[][]; value:string; change:(v:string)=>void }) {
  return <label className="flex items-center gap-1.5 text-xs text-muted"><span>{label}</span>
    <select aria-label={label} className={input} value={value} onChange={e=>change(e.target.value)}>
      {items.map(([id,name])=><option key={id} value={id}>{name}</option>)}
    </select>
  </label>
}

export function StockCatalog() {
  const [params, setParams] = useSearchParams()
  const qc = useQueryClient()
  const [preview, setPreview] = useState<CatalogStock|null>(null)
  const group = params.get('group') || 'all'
  const scope = params.get('scope') || (params.has('group') ? 'groups' : 'all')
  const sort = params.get('sort') || 'code'
  const direction = params.get('direction') || 'asc'
  const query = new URLSearchParams()
  for (const key of ['keyword','board','exchange','move','flag','page','size']) {
    const value=params.get(key)
    if (value) query.set(key,value)
  }
  for (const [k,v] of Object.entries({scope,group,sort,direction})) query.set(k,v)
  const args=query.toString()
  const listing=useQuery({queryKey:['stock-catalog',args],queryFn:({signal})=>api.stockCatalog(args,signal),refetchInterval:60_000,staleTime:10_000})
  const groups=useQuery({queryKey:QK.watchlistGroups,queryFn:api.watchlistGroups})
  const data=listing.data
  function change(values:Record<string,string>, replace=false) {
    setParams(prev=>{
      const next=new URLSearchParams(prev)
      next.delete('page')
      for(const [key,value] of Object.entries(values)) {
        if(value) next.set(key,value)
        else next.delete(key)
      }
      return next
    }, {replace})
  }
  async function refresh() {
    await Promise.all([['stock-catalog'],QK.watchlist,QK.watchlistGroups,['watchlist-enriched'],QK.watchlistQuotes]
      .map(queryKey=>qc.invalidateQueries({queryKey})))
  }
  const edit = useMutation({mutationFn:async(action:()=>Promise<unknown>)=>action(),onSuccess:refresh})
  const update=(r:CatalogStock,flag:StockFlag)=>edit.mutate(()=>api.setStockFlag(r.symbol,flag,!r[flag]))
  const listGroups=groups.data?.groups ?? []

  const header=(key:string,title:string)=>{
    const active=sort===key
    const Icon=active ? direction==='asc' ? ArrowUp : ArrowDown : ArrowUpDown
    const numeric=!['code','name'].includes(key)
    return <th key={key} aria-sort={active?(direction==='asc'?'ascending':'descending'):'none'} className={cn('px-3 py-2.5 font-medium',numeric?'text-right':'text-left')}>
      <button className={cn('inline-flex items-center gap-1 whitespace-nowrap hover:text-foreground',active&&'text-accent')}
        onClick={()=>change({sort:key,direction:active?(direction==='asc'?'desc':'asc'):(numeric?'desc':'asc')})}>
        {title}<Icon size={12}/>
      </button>
    </th>
  }
  function flagButton(r:CatalogStock,flag:StockFlag){
    const [name,Icon]=flag==='watchlisted'?['自选',Star] as const:flag==='pinned'?['置顶',Pin] as const:['持有',BriefcaseBusiness] as const
    const title=(r[flag]?'取消':'标记')+name
    return <button type="button" aria-label={r.code+' '+title} title={title} aria-pressed={r[flag]} disabled={edit.isPending}
      className={cn('inline-flex h-7 w-7 items-center justify-center rounded hover:bg-elevated disabled:opacity-50',
        r[flag]?(flag==='watchlisted'?'text-amber-400':flag==='holding'?'text-blue-400':'text-accent'):'text-muted')}
      onClick={()=>update(r,flag)}><Icon size={15} fill={r[flag]&&flag==='watchlisted'?'currentColor':'none'}/></button>
  }
  return <main className="mx-auto max-w-[1760px] space-y-3 p-3 sm:p-5">
    <header className="flex flex-wrap items-center justify-between gap-3">
      <div><h1 className="text-lg font-semibold text-foreground">股票列表</h1>
        <p className="mt-1 text-xs text-muted">{data?.date ? '收盘行情 · '+data.date : '收盘行情'}</p></div>
      <Link className="rounded-md border border-border px-3 py-1.5 text-xs text-secondary hover:text-accent" to="/watchlist?view=quotes">自选行情与导入 →</Link>
    </header>
    <section aria-label="股票筛选" className="space-y-3 rounded-card border border-border bg-surface p-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <nav aria-label="股票范围" className="inline-flex rounded-lg border border-border bg-base p-0.5">
          {scopes.map(([id,label])=><button key={id} aria-pressed={scope===id} className={cn('rounded-md px-4 py-1.5 text-sm',
            scope===id?'bg-accent text-white':'text-secondary hover:text-foreground')} onClick={()=>change({scope:id,group:''})}>{label}</button>)}
        </nav>
        <label className="flex h-8 w-full items-center gap-2 rounded-md border border-border bg-base px-2 sm:w-64"><Search size={14} className="text-muted"/>
          <input aria-label="搜索股票" placeholder="代码、名称或行业" className="min-w-0 flex-1 bg-transparent text-xs outline-none" maxLength={80}
            value={params.get('keyword')||''} onChange={e=>change({keyword:e.target.value},true)}/></label>
      </div>
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
        {[['交易所','exchange',venues],['板块','board',boards],['标记','flag',marks],['涨跌','move',moves]].map(entry=>{
          const [label,key,items]=entry as [string,string,string[][]]
          return <Filter key={key} label={label} items={items} value={params.get(key)||''} change={v=>change({[key]:v})}/>
        })}
      </div>
    </section>
    {scope==='groups' && <WatchlistGroupBar groups={listGroups} selected={group} counts={data?.counts||{}} total={data?.grouped||0}
      onSelect={g=>change({scope:'groups',group:g})}
      onCreate={async(name,color)=>{const r=await api.watchlistGroupCreate(name,color); change({scope:'groups',group:r.group.id});await refresh()}}
      onRename={async(id,name,color)=>{await api.watchlistGroupRename(id,name,color);await refresh()}}
      onDelete={async id=>{await api.watchlistGroupDelete(id); if(group===id)change({scope:'groups',group:'all'});await refresh()}}
      onReorder={async ids=>{await api.watchlistGroupReorder(ids);await refresh()}}
      onClearGroup={async id=>{await api.watchlistGroupClear(id);await refresh()}}/>}
    <section className="overflow-hidden rounded-card border border-border bg-surface" aria-label="股票列表">
      <div className="flex items-center justify-between border-b border-border px-3 py-2 text-xs text-muted">
        <span>{data ? '共 '+data.total.toLocaleString('zh-CN')+' 只' : '正在读取…'}</span><span>置顶优先</span>
      </div>
      <div className="overflow-x-auto"><table className="w-full whitespace-nowrap text-xs">
        <thead className="bg-elevated/45 text-muted"><tr>
          {sortable.slice(0,2).map(([k,v])=>header(k,v))}
          <th className="px-3 text-left font-medium">市场 / 板块</th><th className="px-3 text-left font-medium">行业</th>
          {sortable.slice(2).map(([k,v])=>header(k,v))}
          <th className="px-3 text-center font-medium">自选 · 置顶 · 持有</th><th className="px-3 text-center font-medium">分组</th>
        </tr></thead>
        <tbody>{(data?.rows||[]).map(r=><tr key={r.symbol} className="border-t border-border/60 hover:bg-elevated/35">
          <td className="px-3 py-2 font-mono text-secondary">{r.code}</td>
          <td className="px-3"><button className="font-medium text-foreground hover:text-accent" onClick={()=>setPreview(r)}>{r.name}</button>
            {!r.listed && <span className="ml-2 text-[10px] text-muted" title="当前 A 股上市名单未收录">目录外</span>}</td>
          <td className="px-3 text-secondary">{r.exchange==='SH'?'上证':r.exchange==='SZ'?'深证':'北证'}<span className="ml-1.5 text-muted">{r.board}</span></td>
          <td className="max-w-44 truncate px-3 text-secondary" title={r.industry??''}>{r.industry||'—'}</td>
          <td className="px-3 text-right font-mono">{number(r.price)}</td>
          <td className={cn('px-3 text-right font-mono',r.pct==null?'text-muted':r.pct>0?'text-bull':r.pct<0?'text-bear':'text-secondary')}>{r.pct==null?'—':(r.pct>0?'+':'')+number(r.pct)+'%'}</td>
          <td className="px-3 text-right font-mono">{money(r.amount)}</td>
          <td className="px-3 text-right font-mono">{r.turnover==null?'—':number(r.turnover)+'%'}</td>
          <td className="px-3 text-center">{flagButton(r,'watchlisted')}{flagButton(r,'pinned')}{flagButton(r,'holding')}</td>
          <td className="px-3 text-center"><WatchlistGroupPicker groups={listGroups} groupIds={r.groups} symbol={r.symbol} disabled={edit.isPending}
            onToggleMember={(symbol,id,add)=>edit.mutate(()=>add
              ? (r.watchlisted ? api.watchlistGroupAddMember(id,symbol) : api.watchlistAdd(symbol,'',id))
              : api.watchlistGroupRemoveMember(id,symbol))}/></td>
        </tr>)}</tbody>
      </table></div>
      {listing.isError ? <button className="w-full p-8 text-sm text-accent" onClick={()=>listing.refetch()}>股票列表读取失败，重试</button> :
        !data?.rows.length && <div className="p-8 text-center text-sm text-muted">{listing.isPending?'正在读取行情…':'当前筛选条件下没有股票'}</div>}
      <footer className="flex flex-wrap items-center justify-end gap-3 border-t border-border px-3 py-2 text-xs text-secondary">
        <select aria-label="每页数量" className={input} value={params.get('size')||'30'} onChange={e=>change({size:e.target.value})}>
          {[20,30,50,100].map(n=><option key={n} value={n}>每页 {n} 只</option>)}</select>
        <button aria-label="上一页" disabled={!data||data.page<=1} className="rounded p-1 hover:bg-elevated disabled:opacity-30" onClick={()=>change({page:String(data!.page-1)})}><ChevronLeft size={17}/></button>
        <span>{data?.page||1} / {data?.pages||1}</span>
        <button aria-label="下一页" disabled={!data||data.page>=data.pages} className="rounded p-1 hover:bg-elevated disabled:opacity-30" onClick={()=>change({page:String(data!.page+1)})}><ChevronRight size={17}/></button>
      </footer>
    </section>
    {preview && <StockPreviewDialog symbol={preview.symbol} name={preview.name} onClose={()=>setPreview(null)}/>}
  </main>
}
