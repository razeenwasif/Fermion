// Runtime coordinator capabilities from /v1/capabilities (Direct Mode) or Firebase mode defaults.

import { useEffect, useState } from 'react';
import { apiFetch, isDirectMode } from './mode';

export interface Capabilities {
  edition: 'core' | 'pro';
  core_repo: string;
  pro_repo: string;
  features: {
    direct_ui: boolean;
    firebase_bridge: boolean;
    cloud_relay: boolean;
    team_rbac: boolean;
    cloud_storage: boolean;
    pro_notifiers: boolean;
    [key: string]: boolean;
  };
  plugins: {
    relays: string[];
    auth: string[];
    notifiers: string[];
    storage: string[];
  };
}

const DEFAULT_DIRECT: Capabilities = {
  edition: 'core',
  core_repo: 'Fermion',
  pro_repo: 'Fermion-Pro',
  features: {
    direct_ui: true,
    firebase_bridge: false,
    cloud_relay: false,
    team_rbac: false,
    cloud_storage: false,
    pro_notifiers: false,
  },
  plugins: { relays: [], auth: [], notifiers: [], storage: [] },
};

const DEFAULT_FIREBASE: Capabilities = {
  edition: 'pro',
  core_repo: 'Fermion',
  pro_repo: 'Fermion-Pro',
  features: {
    direct_ui: false,
    firebase_bridge: true,
    cloud_relay: true,
    team_rbac: false,
    cloud_storage: false,
    pro_notifiers: true,
  },
  plugins: { relays: ['firebase'], auth: [], notifiers: [], storage: [] },
};

export function useCapabilities(): Capabilities {
  const direct = isDirectMode();
  const [caps, setCaps] = useState<Capabilities>(() => (direct ? DEFAULT_DIRECT : DEFAULT_FIREBASE));

  useEffect(() => {
    if (!direct) return;
    let alive = true;
    apiFetch('/v1/capabilities')
      .then((r) => r.json())
      .then((d: Capabilities) => {
        if (alive && d && d.features) setCaps(d);
      })
      .catch(() => {});
    return () => { alive = false; };
  }, [direct]);

  return direct ? caps : DEFAULT_FIREBASE;
}
