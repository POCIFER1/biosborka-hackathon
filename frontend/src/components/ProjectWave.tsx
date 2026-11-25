import { useEffect, useRef } from 'react'
import type { Role } from '../types/project'

type RGB = [number, number, number]
const colors: Record<Role, RGB> = {
  chemist: [77, 180, 255],
  patent: [244, 169, 76],
}

export default function ProjectWave({ role }: { role: Role }) {
  const canvasRef = useRef<HTMLCanvasElement>(null)
  const target = useRef<RGB>(colors[role])
  const current = useRef<RGB>([...colors[role]])

  useEffect(() => {
    target.current = colors[role]
  }, [role])

  useEffect(() => {
    const canvas = canvasRef.current
    const ctx = canvas?.getContext('2d')
    if (!canvas || !ctx) return
    const motion = window.matchMedia('(prefers-reduced-motion: reduce)')
    const start = performance.now()
    let frame = 0
    let width = 0
    let height = 0
    let last = start

    const draw = (time: number, delta: number) => {
      ctx.clearRect(0, 0, width, height)
      const mix = motion.matches ? 1 : 1 - Math.exp(-delta / 0.22)
      current.current = current.current.map((v, i) => v + (target.current[i] - v) * mix) as RGB
      const rgb = current.current.map(Math.round).join(',')
      const color = (opacity: number) => `rgba(${rgb},${opacity})`
      const t = motion.matches ? 0 : time * 0.32
      const span = Math.min(width * .90, 1120)
      const left = (width - span) / 2
      const mid = height * .50
      const amp = Math.min(height * .23, span * .12)

      // Two smooth moving curves form a soft luminous ribbon.
      const edge = (u: number, side: number) => {
        const envelope = Math.pow(Math.max(0, Math.sin(Math.PI * u)), .85)
        const center = Math.sin(u * Math.PI * 2.4 + t) * amp * .38
          + Math.sin(u * Math.PI * 4 - t * .6) * amp * .14
        const thickness = amp * (.67 + .26 * Math.sin(u * Math.PI * 3 - t))
        return mid + envelope * (center + side * thickness)
      }
      const path = (side: number) => {
        ctx.beginPath()
        for (let i = 0; i <= 100; i++) {
          const u = i / 100
          const x = left + span * u
          const y = edge(u, side)
          if (i === 0) ctx.moveTo(x, y)
          else ctx.lineTo(x, y)
        }
      }

      const halo = ctx.createRadialGradient(width / 2, mid, 0, width / 2, mid, span * .50)
      halo.addColorStop(0, color(.09))
      halo.addColorStop(.5, color(.05))
      halo.addColorStop(1, color(0))
      ctx.fillStyle = halo
      ctx.fillRect(0, 0, width, height)

      path(-1)
      for (let i = 100; i >= 0; i--) {
        const u = i / 100
        ctx.lineTo(left + span * u, edge(u, 1))
      }
      ctx.closePath()
      const fill = ctx.createLinearGradient(0, mid - amp * 1.4, 0, mid + amp * 1.4)
      fill.addColorStop(0, color(.14))
      fill.addColorStop(.45, color(.025))
      fill.addColorStop(.65, color(.055))
      fill.addColorStop(1, color(.18))
      ctx.fillStyle = fill
      ctx.fill()

      for (const side of [-1, 1]) {
        const line = ctx.createLinearGradient(left, 0, left + span, 0)
        line.addColorStop(0, color(0))
        line.addColorStop(.20, color(side === -1 ? .68 : .23))
        line.addColorStop(.48, color(.15))
        line.addColorStop(.79, color(side === 1 ? .78 : .35))
        line.addColorStop(1, color(0))
        ctx.save()
        ctx.lineCap = 'round'
        ctx.lineJoin = 'round'
        ctx.strokeStyle = line
        for (const [size, blur, opacity] of [[20, 32, .16], [8, 20, .25], [2, 12, .85]]) {
          ctx.globalAlpha = opacity
          ctx.shadowColor = color(.8)
          ctx.shadowBlur = blur
          ctx.lineWidth = size
          path(side)
          ctx.stroke()
        }
        ctx.restore()
      }
    }

    const animate = (now: number) => {
      draw((now - start) / 1000, Math.min((now - last) / 1000, .1))
      last = now
      frame = requestAnimationFrame(animate)
    }

    const resize = () => {
      const rect = canvas.getBoundingClientRect()
      width = rect.width
      height = rect.height
      if (!width || !height) return
      const scale = Math.min(window.devicePixelRatio || 1, 2)
      canvas.width = Math.round(width * scale)
      canvas.height = Math.round(height * scale)
      ctx.setTransform(scale, 0, 0, scale, 0, 0)
      cancelAnimationFrame(frame)
      last = performance.now()
      // Even with reduced motion, keep color updates; the ribbon itself stays still.
      draw((last - start) / 1000, .1)
      frame = requestAnimationFrame(animate)
    }

    const observer = new ResizeObserver(resize)
    observer.observe(canvas)
    motion.addEventListener('change', resize)
    resize()
    return () => {
      cancelAnimationFrame(frame)
      observer.disconnect()
      motion.removeEventListener('change', resize)
    }
  }, [])

  return <canvas ref={canvasRef} className="project-wave" aria-hidden="true" />
}
