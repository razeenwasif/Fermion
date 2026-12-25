import type { ReactNode } from 'react';
import type { LucideIcon } from 'lucide-react';

/** Nothing to show, and why: the same quiet block on every screen (loading, empty, unreachable). */
export const EmptyState = ({ icon: Icon, title, message, spin = false, children }: {
  icon: LucideIcon; title: string; message?: ReactNode; spin?: boolean; children?: ReactNode;
}) => (
  <div className="empty-state w-full h-full min-h-[220px] grid place-items-center px-6 text-center">
    <div className="flex flex-col items-center max-w-[440px]">
      <Icon size={26} strokeWidth={1.4} className={`text-[var(--v-faint)] ${spin ? 'animate-spin' : ''}`} />
      <p className="text-[15px] font-semibold mt-3.5">{title}</p>
      {message && <div className="text-[13px] leading-relaxed text-[var(--v-dim)] mt-1.5 break-words">{message}</div>}
      {children && <div className="mt-4 flex gap-2">{children}</div>}
    </div>
  </div>
);
