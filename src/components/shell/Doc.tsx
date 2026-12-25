import type { ReactNode } from 'react';
import type { LucideIcon } from 'lucide-react';

// The reading pages (Architecture, Methodology): one column of flat cards and quiet headings.

export const DocPage = ({ title, intro, footer, children }: { title: string; intro: ReactNode; footer: string; children: ReactNode }) => (
  <div className="flex-1 min-h-0 overflow-y-auto custom-scrollbar">
    <div className="max-w-[860px] mx-auto px-4 sm:px-6 pt-6 pb-14">
      <h2 className="text-[22px] font-semibold tracking-[-0.02em]">{title}</h2>
      <div className="mt-2 text-[13.5px] leading-relaxed text-oracle-muted max-w-[680px]">{intro}</div>
      {children}
      <p className="mt-12 text-[11.5px] text-[var(--v-faint)]">{footer}</p>
    </div>
  </div>
);

export const Section = ({ id, title, eyebrow, icon: Icon, children }: { id: string; title: string; eyebrow?: string; icon: LucideIcon; children: ReactNode }) => (
  <section id={id} className="mt-11 scroll-mt-6">
    <div className="flex items-center gap-2.5 mb-3">
      <Icon size={15} strokeWidth={1.8} className="text-[var(--v-dim)] flex-none" />
      <h3 className="text-[15px] font-semibold tracking-[-0.01em]">{title}</h3>
      {eyebrow && <span className="text-[11.5px] text-[var(--v-faint)] truncate">{eyebrow}</span>}
    </div>
    <div className="space-y-3.5 text-[13px] leading-[1.65] text-oracle-muted">{children}</div>
  </section>
);

export const DocCard = ({ title, children }: { title: ReactNode; children: ReactNode }) => (
  <div className="rounded-[10px] bg-[var(--v-s1)] p-4">
    <h4 className="text-[13px] font-semibold text-oracle-text mb-1.5">{title}</h4>
    <div className="text-[12.5px] leading-[1.6] text-oracle-muted space-y-2">{children}</div>
  </div>
);

export const CodeBlock = ({ children }: { children: ReactNode }) => (
  <pre className="rounded-[10px] bg-[var(--v-s1)] p-4 overflow-x-auto custom-scrollbar font-mono text-[11.5px] leading-[1.65] text-oracle-text"><code>{children}</code></pre>
);

export const Tag = ({ children }: { children: ReactNode }) => (
  <span className="inline-block px-1.5 rounded-[4px] bg-white/[0.07] font-mono text-[11px] leading-[17px] text-oracle-text">{children}</span>
);
