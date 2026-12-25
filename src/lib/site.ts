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
  // The family palette. Keep `accent` in step with --nexus-accent in index.css.
  chartPrimary: '#D4D4DC',
  chartSeries: ['#7A89FF', '#4BC3F7', '#34D399', '#FBBF24', '#E88255', '#A78BFA'],
  accent: '#7A89FF',
  vramBar: '#7A89FF',
  hbmBar: '#D4D4DC',
  saturationBar: '#8E8E99',
  vitalsBall: { training: '#7A89FF', idle: '#D4D4DC' },
  vitalsSpot: '#D4D4DC',
};
