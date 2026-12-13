import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react'
import { createPortal } from 'react-dom'

export type FlowNode = {
  key: string
  name: string
  status: string
  expected: number
  valid: number
  coveragePct: number
  netYuan: number | null
  amountYuan?: number | null
  medianChangePct?: number | null
  inflowStocks?: number
  outflowStocks?: number
}

export const flowMoney = (value: number | null | undefined) =>
  value == null ? '—' : `${value > 0 ? '+' : ''}${(value / 1e8).toLocaleString('zh-CN', { maximumFractionDigits: 2 })}亿`

const directional = (n: FlowNode) => n.coveragePct >= 80 && n.netYuan != null && n.netYuan !== 0

export function SectorFundNetwork({ nodes, onSelect }: { nodes: FlowNode[]; onSelect: (node: FlowNode) => void }) {
  const id = useId().replace(/:/g, '')
  const viewport = useRef<HTMLDivElement>(null)
  const fullButton = useRef<HTMLButtonElement>(null)
  const [limit, setLimit] = useState(0)
  const [fullscreen, setFullscreen] = useState(false)
  const [zoom, setZoom] = useState<number | null>(null)
  const [size, setSize] = useState({ width: 1000, height: 650 })

  useEffect(() => {
    const el = viewport.current
    if (!el) return
    const observer = new ResizeObserver(([entry]) => setSize({ width: entry.contentRect.width, height: entry.contentRect.height }))
    observer.observe(el)
    return () => observer.disconnect()
  }, [fullscreen, nodes.length])

  useEffect(() => {
    if (!fullscreen) return
    const old = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    const escape = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setFullscreen(false)
    }
    window.addEventListener('keydown', escape, true)
    fullButton.current?.focus()
    return () => {
      document.body.style.overflow = old
      window.removeEventListener('keydown', escape, true)
    }
  }, [fullscreen])

  const sorted = [...nodes].sort((a, b) => Math.abs(b.netYuan ?? 0) - Math.abs(a.netYuan ?? 0) || a.name.localeCompare(b.name, 'zh-CN'))
  const visible = limit ? sorted.slice(0, limit) : sorted
  const out = visible.filter(n => directional(n) && n.netYuan! < 0)
  const incoming = visible.filter(n => directional(n) && n.netYuan! > 0)
  const other = visible.filter(n => !directional(n))
  const rows = 12
  const leftWidth = Math.max(1, Math.ceil(out.length / rows)) * 180
  const rightWidth = Math.max(1, Math.ceil(incoming.length / rows)) * 180
  const width = Math.max(1000, leftWidth + rightWidth + 240)
  const center = leftWidth + 120
  const rightStart = center + 120
  const directionHeight = Math.max(280, Math.min(rows, Math.max(out.length, incoming.length)) * 76 + 80)
  const middle = directionHeight / 2
  const otherCols = Math.floor(width / 180)
  const height = directionHeight + (other.length ? 60 + Math.ceil(other.length / otherCols) * 76 : 0)
  const max = Math.max(1, ...visible.filter(directional).map(n => Math.abs(n.netYuan!)))
  const fit = Math.max(0.03, Math.min((size.width - 16) / width, (size.height - 16) / height, 1))
  const scale = zoom ?? fit
  const liveScale = useRef(scale)
  const anchor = useRef<{ x: number; y: number; cursorX: number; cursorY: number }>()
  const drag = useRef<{ x: number; y: number; left: number; top: number }>()
  liveScale.current = scale

  useEffect(() => {
    const el = viewport.current
    if (!el) return
    const wheel = (e: WheelEvent) => {
      const svg = el.querySelector('svg')
      if (!svg || !e.deltaY) return
      e.preventDefault()
      const delta = e.deltaY * (e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? el.clientHeight : 1)
      const next = Math.max(0.03, Math.min(3, liveScale.current * Math.exp(-Math.max(-200, Math.min(200, delta)) * 0.002)))
      if (next === liveScale.current) {
        anchor.current = undefined
        return
      }
      const bounds = svg.getBoundingClientRect()
      const view = el.getBoundingClientRect()
      anchor.current = {
        x: (e.clientX - bounds.left) / liveScale.current,
        y: (e.clientY - bounds.top) / liveScale.current,
        cursorX: e.clientX - view.left,
        cursorY: e.clientY - view.top,
      }
      setZoom(next)
    }
    el.addEventListener('wheel', wheel, { passive: false })
    return () => el.removeEventListener('wheel', wheel)
  }, [fullscreen])

  useLayoutEffect(() => {
    const el = viewport.current
    const a = anchor.current
    if (!el || !a) return
    el.scrollLeft = Math.max(0, (el.clientWidth - width * scale) / 2) + a.x * scale - a.cursorX
    el.scrollTop = a.y * scale - a.cursorY
    anchor.current = undefined
  }, [scale, width, fullscreen])

  const points = [
    ...out.map((n, i) => ({ n, x: 90 + Math.floor(i / rows) * 180, y: 70 + (i % rows) * 76, kind: 'out' as const })),
    ...incoming.map((n, i) => ({ n, x: rightStart + 90 + Math.floor(i / rows) * 180, y: 70 + (i % rows) * 76, kind: 'in' as const })),
    ...other.map((n, i) => ({ n, x: 90 + (i % otherCols) * 180, y: directionHeight + 70 + Math.floor(i / otherCols) * 76, kind: 'other' as const })),
  ]
  const color = (kind: string) => (kind === 'in' ? '#f06474' : kind === 'out' ? '#20bea3' : '#9caec9')
  const label = (n: FlowNode, kind: string) =>
    kind === 'in' ? '净流入' : kind === 'out' ? '净流出' : n.netYuan == null ? '暂无可比资金' : n.coveragePct < 80 ? '覆盖不足' : '净额为零'

  const toolbar = (
    <div className="mb-3 flex flex-wrap items-center gap-2 text-xs">
      <select
        aria-label="显示行业数量"
        className="rounded-btn border border-border bg-elevated px-2 py-1"
        value={limit}
        onChange={e => {
          setLimit(Number(e.target.value))
          setZoom(null)
        }}
      >
        <option value={0}>全部行业</option>
        {[10, 20, 40].map(n => (
          <option key={n} value={n}>
            前{n}个行业
          </option>
        ))}
      </select>
      <button ref={fullButton} className="rounded-btn border border-border px-2 py-1 hover:text-accent" onClick={() => { setFullscreen(v => !v); setZoom(null) }}>
        {fullscreen ? '退出全屏' : '全屏'}
      </button>
      <button className="rounded-btn border border-border px-2 py-1 hover:text-accent" onClick={() => { setZoom(null); viewport.current?.scrollTo(0, 0) }}>
        适应窗口
      </button>
      <button className="rounded-btn border border-border px-2 py-1" aria-label="缩小网图" onClick={() => setZoom(Math.max(0.03, scale / 1.25))}>−</button>
      <span className="text-muted">{Math.round(scale * 100)}%</span>
      <button className="rounded-btn border border-border px-2 py-1" aria-label="放大网图" onClick={() => setZoom(Math.min(3, scale * 1.25))}>＋</button>
      <button className="rounded-btn border border-border px-2 py-1" onClick={() => setZoom(1)}>原始大小</button>
    </div>
  )

  const content = (
    <div className={fullscreen ? 'fixed inset-0 z-[1100] flex flex-col gap-3 bg-base p-4' : 'w-full min-w-0'}>
      {toolbar}
      <p className="mb-2 text-xs text-muted">
        已显示 {visible.length} / {nodes.length} 个行业：净流出 {out.length}、净流入 {incoming.length}、零净额或数据不足 {other.length}。连线仅表示净额方向。滚轮缩放，拖动平移，点击行业看明细。
      </p>
      <div
        ref={viewport}
        className="overflow-auto rounded-card border border-border bg-[#101c2f]"
        style={{ height: fullscreen ? undefined : 'min(72vh,760px)', flex: fullscreen ? 1 : undefined, minHeight: fullscreen ? 0 : undefined, cursor: 'grab', touchAction: 'none', userSelect: 'none' }}
        onPointerDown={e => {
          if (e.button !== 0 || (e.target as Element).closest('[role="button"]')) return
          drag.current = { x: e.clientX, y: e.clientY, left: e.currentTarget.scrollLeft, top: e.currentTarget.scrollTop }
          e.currentTarget.setPointerCapture(e.pointerId)
          e.preventDefault()
        }}
        onPointerMove={e => {
          if (!drag.current) return
          e.currentTarget.scrollLeft = drag.current.left + drag.current.x - e.clientX
          e.currentTarget.scrollTop = drag.current.top + drag.current.y - e.clientY
        }}
        onPointerUp={e => {
          drag.current = undefined
          if (e.currentTarget.hasPointerCapture(e.pointerId)) e.currentTarget.releasePointerCapture(e.pointerId)
        }}
        onPointerCancel={() => { drag.current = undefined }}
      >
        {!visible.length ? (
          <p className="p-8 text-center text-sm text-muted">所选数据尚无已保存的行业记录</p>
        ) : (
          <svg role="group" aria-label="板块资金流向网图" viewBox={`0 0 ${width} ${height}`} style={{ width: width * scale, height: height * scale, display: 'block', margin: '0 auto' }}>
            <defs>
              {([['in', '#f06474'], ['out', '#20bea3']] as const).map(([type, c]) => (
                <marker key={type} id={`${id}-${type}`} markerUnits="userSpaceOnUse" markerWidth="9" markerHeight="9" refX="8" refY="4.5" orient="auto">
                  <path d="M0 0 L9 4.5 L0 9 Z" fill={c} />
                </marker>
              ))}
            </defs>
            <text x={leftWidth / 2} y={24} fill="#20bea3" textAnchor="middle" fontSize={16}>净流出行业</text>
            <text x={rightStart + rightWidth / 2} y={24} fill="#f06474" textAnchor="middle" fontSize={16}>净流入行业</text>
            {points.filter(p => p.kind !== 'other').map(({ n, x, y, kind }) => (
              <path
                key={n.key}
                d={kind === 'in' ? `M ${center + 49} ${middle} C ${center + 85} ${middle}, ${x - 100} ${y}, ${x - 78} ${y}` : `M ${x + 78} ${y} C ${x + 100} ${y}, ${center - 85} ${middle}, ${center - 49} ${middle}`}
                fill="none"
                stroke={color(kind)}
                strokeOpacity={0.45}
                strokeWidth={1.5 + 6 * Math.sqrt(Math.abs(n.netYuan!) / max)}
                markerEnd={`url(#${id}-${kind})`}
              />
            ))}
            <circle cx={center} cy={middle} r={49} fill="#223354" stroke="#859fff" strokeWidth={2} />
            <text x={center} y={middle - 5} fill="#e6edf7" textAnchor="middle" fontSize={15}>板块资金</text>
            <text x={center} y={middle + 17} fill="#aabbda" textAnchor="middle" fontSize={13}>净额方向</text>
            {other.length > 0 && <text x={16} y={directionHeight + 22} fill="#9caec9" fontSize={16}>零净额 / 数据不足</text>}
            {points.map(({ n, x, y, kind }) => (
              <g
                key={n.key}
                role="button"
                tabIndex={0}
                aria-label={`${n.name} ${label(n, kind)} ${flowMoney(n.netYuan)}`}
                style={{ cursor: 'pointer' }}
                onClick={() => onSelect(n)}
                onKeyDown={e => {
                  if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault()
                    onSelect(n)
                  }
                }}
              >
                <rect x={x - 78} y={y - 29} width={156} height={58} rx={10} fill="#18253c" stroke={color(kind)} />
                <text x={x} y={y - 7} fill="#e6edf7" textAnchor="middle" fontSize={14}>{n.name.length > 10 ? n.name.slice(0, 10) + '…' : n.name}</text>
                <text x={x} y={y + 16} fill={color(kind)} textAnchor="middle" fontSize={12}>{kind === 'other' ? label(n, kind) : flowMoney(n.netYuan)}</text>
                <title>{`${n.name}；${label(n, kind)}；主力净额 ${flowMoney(n.netYuan)}；覆盖 ${n.valid}/${n.expected}`}</title>
              </g>
            ))}
          </svg>
        )}
      </div>
    </div>
  )

  return fullscreen ? createPortal(content, document.body) : content
}
