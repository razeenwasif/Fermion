// The app's tabs, in the side panel and the nav rail.
import {
  LayoutGrid, Play, BarChart3, Cpu, Terminal, GitCompareArrows,
  FlaskConical, Package, Network, BookOpen, MessageSquare, Sparkles,
} from 'lucide-react';
import type { LucideIcon } from 'lucide-react';

export interface NavItem {
  id: string;
  icon: LucideIcon;
  label: string;
  description: string;
}

export interface NavGroup {
  label: string;
  items: NavItem[];
}

// Two groups — Operations (live state) and Reference (how it's built /
// why those choices). Reference parallels Oracle's Research + Systems
// tabs; Operations is Fermion's bread-and-butter.
export const NAV_GROUPS: NavGroup[] = [
  {
    label: 'Operations',
    items: [
      { id: 'cluster',   icon: LayoutGrid, label: 'Fleet',     description: 'GPU cluster vitals' },
      { id: 'mission',   icon: Play,       label: 'Mission',   description: 'Training jobs' },
      { id: 'sweeps',    icon: FlaskConical, label: 'Sweeps',  description: 'Trials of a job, side by side' },
      { id: 'compare',   icon: GitCompareArrows, label: 'Compare', description: 'Overlay runs · spec diff' },
      { id: 'models',    icon: Package,    label: 'Models',    description: 'Artifacts and the model registry' },
      { id: 'inference', icon: Sparkles,   label: 'Inference', description: 'Serve a model on the cluster' },
      { id: 'analytics', icon: BarChart3,  label: 'Experiments', description: 'Every run\'s config and results' },
      { id: 'hardware',  icon: Cpu,        label: 'Silicon',   description: 'Per-node instrument panels' },
      { id: 'terminal',  icon: Terminal,   label: 'Console',   description: 'Fleet and run events' },
    ],
  },
  {
    label: 'Reference',
    items: [
      { id: 'architecture', icon: Network,        label: 'Architecture', description: 'Control plane, agents, schema' },
      { id: 'methodology',  icon: BookOpen,       label: 'Methodology',  description: 'Design rationale + rollout' },
      { id: 'feedback',     icon: MessageSquare,  label: 'Feedback',     description: 'Bugs · feature requests' },
    ],
  },
];

export const findNavItem = (id: string): NavItem | null => {
  for (const g of NAV_GROUPS) for (const i of g.items) if (i.id === id) return i;
  return null;
};
