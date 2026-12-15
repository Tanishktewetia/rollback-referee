import { Component, type ErrorInfo, type ReactNode } from 'react'

interface State {
  error: Error | null
}

/** Keeps one bad payload from blanking the whole app: the screen shows what broke. */
export class ErrorBoundary extends Component<{ children: ReactNode }, State> {
  state: State = { error: null }

  static getDerivedStateFromError(error: Error): State {
    return { error }
  }

  componentDidCatch(error: Error, info: ErrorInfo): void {
    console.error('screen crashed', error, info.componentStack)
  }

  render() {
    if (!this.state.error) return this.props.children
    return (
      <div role="alert" className="space-y-3 rounded-lg border border-bad/40 bg-bad-bg p-5">
        <h1 className="font-semibold text-bad">This screen couldn't be shown</h1>
        <p className="font-mono text-sm text-fg">{this.state.error.message}</p>
        <button
          type="button"
          onClick={() => this.setState({ error: null })}
          className="min-h-9 cursor-pointer rounded-md bg-raised px-3 text-sm text-fg ring-1 ring-inset ring-line-strong hover:bg-line"
        >
          Try again
        </button>
      </div>
    )
  }
}
