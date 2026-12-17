import type { ButtonHTMLAttributes, ReactNode } from 'react'
import { cx } from '../lib/cx'

export type Tone = 'ok' | 'warn' | 'bad' | 'info' | 'accent' | 'neutral'

const toneClasses: Record<Tone, string> = {
  ok: 'bg-ok-bg text-ok ring-ok/30',
  warn: 'bg-warn-bg text-warn ring-warn/30',
  bad: 'bg-bad-bg text-bad ring-bad/30',
  info: 'bg-info-bg text-info ring-info/30',
  accent: 'bg-accent-bg text-accent ring-accent/30',
  neutral: 'bg-raised text-muted ring-line-strong',
}

export function Badge({
  tone = 'neutral',
  children,
  className,
  title,
}: {
  tone?: Tone
  children: ReactNode
  className?: string
  title?: string
}) {
  return (
    <span
      title={title}
      className={cx(
        'inline-flex items-center gap-1 whitespace-nowrap rounded px-1.5 py-0.5 text-xs font-medium ring-1 ring-inset',
        toneClasses[tone],
        className,
      )}
    >
      {children}
    </span>
  )
}

export function Card({
  title,
  actions,
  children,
  className,
  id,
}: {
  title?: ReactNode
  actions?: ReactNode
  children: ReactNode
  className?: string
  id?: string
}) {
  return (
    <section
      id={id}
      aria-labelledby={id && title ? `${id}-title` : undefined}
      className={cx('rounded-lg border border-line bg-surface', className)}
    >
      {(title || actions) && (
        <header className="flex items-center justify-between gap-3 border-b border-line px-4 py-2.5">
          <h2 id={id ? `${id}-title` : undefined} className="text-sm font-semibold text-fg">
            {title}
          </h2>
          {actions}
        </header>
      )}
      <div className="p-4">{children}</div>
    </section>
  )
}

type Variant = 'primary' | 'danger' | 'ghost' | 'default'

const variantClasses: Record<Variant, string> = {
  primary: 'bg-ok text-on-ok hover:bg-ok/90 disabled:bg-ok/40',
  danger: 'bg-bad-bg text-bad ring-1 ring-inset ring-bad/40 hover:bg-bad/20',
  ghost: 'text-muted hover:bg-raised hover:text-fg',
  default: 'bg-raised text-fg ring-1 ring-inset ring-line-strong hover:bg-line',
}

export function Button({
  variant = 'default',
  className,
  ...props
}: ButtonHTMLAttributes<HTMLButtonElement> & { variant?: Variant }) {
  return (
    <button
      type="button"
      {...props}
      className={cx(
        'inline-flex min-h-9 cursor-pointer items-center justify-center gap-2 rounded-md px-3 text-sm font-medium transition-colors duration-150 disabled:cursor-not-allowed disabled:opacity-60',
        variantClasses[variant],
        className,
      )}
    />
  )
}

export function Mono({ children, className }: { children: ReactNode; className?: string }) {
  return <span className={cx('font-mono text-[0.8125rem]', className)}>{children}</span>
}

export function Stat({ label, value, hint }: { label: string; value: ReactNode; hint?: ReactNode }) {
  return (
    <div className="min-w-0">
      <dt className="text-xs text-faint">{label}</dt>
      <dd className="mt-0.5 truncate text-sm text-fg">{value}</dd>
      {hint && <dd className="text-xs text-faint">{hint}</dd>}
    </div>
  )
}

export function Empty({ children }: { children: ReactNode }) {
  return <p className="py-6 text-center text-sm text-faint">{children}</p>
}

export function ErrorNote({ error }: { error: unknown }) {
  const message = error instanceof Error ? error.message : String(error)
  return (
    <div role="alert" className="rounded-md border border-bad/40 bg-bad-bg px-3 py-2 text-sm text-bad">
      {message}
    </div>
  )
}

export function Skeleton({ className }: { className?: string }) {
  return <div aria-hidden className={cx('animate-pulse rounded bg-raised', className)} />
}
