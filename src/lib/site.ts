// Fermion — standalone deployment, single site, single Hosting target.
// The shared-codebase era's hostname-based SITE detection has been
// stripped; everything here is hardcoded to the Fermion shell.
//
// THEME_COLORS lives here so components that need bare hex strings
// (Recharts stroke props, three.js light + material colours, GlowBar
// inline-style color) can pull from a single source of truth without
// duplicating the palette across files.

export const SITE_HOSTNAME: string =
  typeof window !== 'undefined'
    ? window.location.hostname
    : (import.meta.env.VITE_SITE_HOSTNAME || 'localhost');

export const SITE_TAGLINE = 'Distributed Training Console';

// Theme colours for places Tailwind classes can't reach.
export interface ThemeColors {
  chartPrimary: string;
  chartSeries: string[];
  accent: string;
  vramBar: string;
  hbmBar: string;
  saturationBar: string;
  vitalsBall: { training: string; idle: string };
  vitalsSpot: string;
}

export const THEME_COLORS: ThemeColors = {
  // Velvet palette — keep `accent` in step with --nexus-accent in index.css.
  chartPrimary: '#d8dcec',
  chartSeries: ['#b4c6e6', '#c7b6f0', '#a9d6c0', '#ecb89a', '#9c9aab', '#e2e0ea'],
  accent: '#b4c6e6',
  vramBar: '#b4c6e6',
  hbmBar: '#d8dcec',
  saturationBar: '#9c9aab',
  vitalsBall: { training: '#b4c6e6', idle: '#d8dcec' },
  vitalsSpot: '#d8dcec',
};
