// Without this, an error while rendering unmounts everything and leaves an empty window. It's the app's last
// line of defence: say what happened and offer a reload.

import { Component, type ErrorInfo, type ReactNode } from 'react';

interface State { error: Error | null }

export class ErrorBoundary extends Component<{ children: ReactNode }, State> {
  state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error('Fermion hit an error', error, info.componentStack);
  }

  render() {
    const { error } = this.state;
    if (!error) return this.props.children;
    return (
      <div role="alert" className="h-screen grid place-items-center p-6">
        <div className="panel w-[min(480px,100%)] p-5 grid gap-3">
          <h1 className="text-[16px] font-semibold text-oracle-text">Fermion hit an error</h1>
          <p className="text-[13px] text-[var(--v-dim)]">This view couldn't be shown. Your jobs aren't affected, and reloading usually clears it.</p>
          <pre className="m-0 max-h-[140px] overflow-auto whitespace-pre-wrap break-words rounded-xl bg-[#0e0e13] p-3 font-mono text-[11.5px] text-oracle-muted">{error.message}</pre>
          <button type="button" className="justify-self-end h-8 px-4 rounded-full text-[12.5px] font-semibold bg-oracle-text text-[#0e0e13] hover:brightness-110" onClick={() => location.reload()}>Reload</button>
        </div>
      </div>
    );
  }
}
