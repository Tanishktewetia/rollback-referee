import { Monitor, Moon, Sun } from 'lucide-react'
import { useId } from 'react'
import { cx } from '../lib/cx'
import { useTheme, type ThemePreference } from '../lib/theme'

const OPTIONS: { value: ThemePreference; label: string; Icon: typeof Sun }[] = [
  { value: 'system', label: 'System', Icon: Monitor },
  { value: 'light', label: 'Light', Icon: Sun },
  { value: 'dark', label: 'Dark', Icon: Moon },
]

/** Three-way theme control: a radio group, so arrow keys move between the options. */
export function ThemeSwitch({ className }: { className?: string }) {
  const { preference, setPreference } = useTheme()
  // One group per instance: the sidebar and the mobile drawer each render a switch.
  const name = useId()
  return (
    <fieldset className={cx('min-w-0', className)}>
      <legend className="sr-only">Theme</legend>
      <div className="grid grid-cols-3 gap-0.5 rounded-md bg-canvas p-0.5 ring-1 ring-inset ring-line">
        {OPTIONS.map(({ value, label, Icon }) => (
          <label
            key={value}
            title={label}
            className={cx(
              'flex min-h-8 cursor-pointer items-center justify-center gap-1.5 rounded text-xs transition-colors has-focus-visible:outline-2 has-focus-visible:outline-info',
              preference === value ? 'bg-raised text-fg shadow-sm' : 'text-faint hover:text-fg',
            )}
          >
            <input
              type="radio"
              name={name}
              value={value}
              checked={preference === value}
              onChange={() => setPreference(value)}
              className="sr-only"
            />
            <Icon className="size-3.5" aria-hidden />
            <span>{label}</span>
          </label>
        ))}
      </div>
    </fieldset>
  )
}
