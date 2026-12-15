import { useQuery } from '@tanstack/react-query'
import { api } from '@/lib/api'

const labels: Record<string, string> = {
  running: '进行中', succeeded: '已同步', unchanged: '已核对，无变化',
  partial: '部分完成', failed: '失败', skipped: '已跳过',
}
const format = (iso: string) => new Intl.DateTimeFormat('zh-CN', {
  timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hour12: false,
}).format(new Date(iso))

export function HalfHourHistory() {
  const query = useQuery({ queryKey: ['ashare-half-hour'], queryFn: api.halfHourHistory, refetchInterval: 30_000 })
  return (
    <section className="rounded-card border border-border bg-surface p-4">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <h2 className="text-sm font-semibold">A 股半小时同步记录</h2>
        <span className="text-xs text-secondary">{query.data?.next_run ? '下次 ' + format(query.data.next_run) + '（北京时间）' : '仅交易日整点、半点同步'}</span>
      </div>
      {query.data?.paused && <p role="status" className="mt-2 text-xs text-warning">{query.data.pause_reason}。休市期间保留已有数据，自动任务不拉取行情或补查历史。</p>}
      {query.isError ? <p className="mt-2 text-xs text-danger">读取同步记录失败</p> :
        !query.data?.runs.length ? <p className="mt-2 text-xs text-secondary">{query.isLoading ? '正在读取记录…' : '等待首次同步'}</p> :
        <div className="mt-3 overflow-x-auto"><table className="w-full text-left text-xs whitespace-nowrap">
          <thead className="text-muted"><tr>{['计划时段', '数据日期', '类型', '结果', '读取', '写入', '未取得'].map(col => <th key={col} className="py-1 pr-3 font-normal">{col}</th>)}</tr></thead>
          <tbody>{query.data.runs.map(row => <tr key={row.slot + row.started_at} className="border-t border-border">
            <td className="py-2 pr-3">{format(row.slot)}</td><td className="pr-3">{row.data_date ?? '—'}</td>
            <td className="pr-3">{row.mode === 'intraday' ? '盘中报价' : row.mode === 'close' ? '收盘日线' : '—'}</td>
            <td className="pr-3">{labels[row.status] ?? row.status}{row.detail && <span className="ml-2 text-muted">{row.detail}</span>}</td>
            <td>{row.received.toLocaleString()}</td><td>{row.changed.toLocaleString()}</td><td>{row.mode ? row.missing : '—'}</td>
          </tr>)}</tbody></table></div>}
    </section>
  )
}

