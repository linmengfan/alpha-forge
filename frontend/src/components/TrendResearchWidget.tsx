import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { ArrowUpRight } from 'lucide-react'
import { trendRequest } from '@/lib/trendApi'
import { pct, type ReviewOverview } from '@/lib/trendReview'

export function TrendResearchWidget({compact=false}:{compact?:boolean}){
  const query=useQuery({queryKey:['trend-review-overview'],queryFn:()=>trendRequest<ReviewOverview>('/research-overview'),staleTime:30000,refetchInterval:()=>document.hidden?false:60000})
  const d=query.data,m=d?.metrics,latest=d?.latest_batch,lm=latest?.metrics
  const count=(v:number|undefined)=>v??'—'
  return <section aria-label="智能问答表现" className={'min-w-0 rounded-card border border-border '+(compact?'bg-surface/80 p-1.5 shadow-[0_1px_2px_hsl(var(--border)/0.4)] backdrop-blur-sm':'bg-surface p-4')}>
    <header className="mb-3 flex items-baseline justify-between gap-3">
      <h2 className={(compact?'text-xs':'text-sm')+' font-semibold text-foreground'}>研究效果与复盘</h2>
      <Link to="/trend-records" className="text-accent text-[11px] flex gap-1 items-center">详情<ArrowUpRight size={12}/></Link>
    </header>
    {query.error?<p role="alert" className="text-xs text-danger">研究统计读取失败：{query.error.message}</p>:query.isLoading?<p className="text-xs text-muted">正在读取研究统计…</p>:<>
      <div className="grid grid-cols-2 sm:grid-cols-3 gap-x-5 gap-y-3">
        <div><p className="text-xs text-secondary">总体方向命中率</p><p data-testid="trend-overall-rate" className="mt-1.5 text-[24px] leading-7 font-medium text-foreground tabular-nums">{pct(m?.direction_match_rate,false)}</p><p className="mt-1 text-[11px] text-muted">有效评估 {count(m?.eligible)} 条</p></div>
        <div><p className="text-xs text-secondary">最新研究命中率</p><p data-testid="trend-latest-rate" className="mt-1.5 text-[24px] leading-7 font-medium text-foreground tabular-nums">{pct(lm?.direction_match_rate,false)}</p><p className="mt-1 text-[11px] text-muted">{latest?<Link to={`/trend-records?job=${latest.id}`} className="hover:text-accent">{lm?.total?`已核对 ${lm.reviewed} / ${lm.total} 条`:'等待研究留档'} →</Link>:'暂无研究'}</p></div>
        <div className="col-span-2 sm:col-span-1 self-center text-xs leading-6 text-secondary">
          <p>共 <span className="text-foreground font-medium">{count(m?.total)}</span> 条 · 已核对 <span className="text-foreground font-medium">{count(m?.reviewed)}</span> 条</p>
          <p>剩余未核对 <span data-testid="trend-remaining" className="text-accent font-semibold">{m?m.total-m.reviewed:'—'}</span> 条</p>
          <p className="text-[11px] text-muted">命中 {count(m?.matched)} · 未命中 {m?m.eligible-m.matched:'—'} · 待核验 {count(m?.unavailable)}</p>
        </div>
      </div>
      <details className="mt-3 border-t border-border pt-2 text-[11px] text-secondary"><summary className="cursor-pointer w-fit hover:text-foreground">统计口径与数据提示</summary><div className="pt-2 text-muted leading-5 space-y-1">
        <p>总体取最近 200 次对话；最新研究仅取最近一次对话，不用更早结果替代。命中率 = 方向一致数 ÷ 已核对的有效事前方向样本，无有效样本时显示“—”。</p>
        <p>剩余未核对包括待收盘、待行情及待核验项。历史回看、追问、盘中观察和口径异常不计入命中率；命中率不代表盈利概率。</p>
        <p>交易日收盘后自动核对已有数据。<Link to="/trend-records" className="text-accent">查看逐股涨幅、策略与复盘记录 →</Link></p>
      </div></details>
    </>}
  </section>
}
