// Auth: the signed-in user and their tier, from AuthProvider (AuthProvider.tsx). This module holds the
// context, the hook and the tier tables, so fast refresh can reload the provider on its own.
import { createContext, useContext } from 'react';
import type { User } from 'firebase/auth';
import type { NexusMode } from './mode';

export type Tier = 'free' | 'pro' | 'field' | 'admin';

export interface AuthState {
  mode: NexusMode;
  authRequired: boolean;
  user: User | null;
  loading: boolean;
  realTier: Tier;
  effectiveTier: Tier;
  isAdmin: boolean;
  viewingAs: Tier | null;
  signIn: (email: string, password: string) => Promise<void>;
  signUp: (email: string, password: string, displayName?: string) => Promise<void>;
  signInWithGoogle: () => Promise<void>;
  signOut: () => Promise<void>;
  viewAsTier: (tier: Tier | null) => void;
  upgradeTier: (tier: Exclude<Tier, 'admin'>) => Promise<void>;
  cancelSubscription: () => Promise<void>;
}

export const AuthContext = createContext<AuthState | null>(null);

export const useAuth = (): AuthState => {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error('useAuth must be used inside AuthProvider');
  return ctx;
};

// Tier capability map — Fermion Core vs Fermion-Pro / Team capabilities
export const tierCapabilities = (tier: Tier) => ({
  cloudRelay:     tier !== 'free',
  mobilePush:     tier !== 'free',
  cloudArtifacts: tier !== 'free',
  teamRbac:       tier === 'field' || tier === 'admin',
  priorityQuotas: tier === 'field' || tier === 'admin',
  maxNodes:       tier === 'free' ? 4 : Infinity,
});

export const tierMeta: Record<Tier, { label: string; color: string; bg: string; description: string }> = {
  free:  { label: 'Core',  color: '#8E8E99', bg: 'rgba(142,142,153,0.15)', description: 'Local cluster control plane & tracking' },
  pro:   { label: 'Pro',   color: '#7A89FF', bg: 'rgba(122,137,255,0.15)',  description: 'Cloud Relay, iOS push & Face ID tickets' },
  field: { label: 'Team',  color: '#34D399', bg: 'rgba(52,211,153,0.15)',  description: 'Pro + multi-user RBAC, quotas & cloud artifacts' },
  admin: { label: 'Admin', color: '#A78BFA', bg: 'rgba(167,139,250,0.15)',  description: 'Full cluster access' },
};
