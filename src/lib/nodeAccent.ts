import type { Pod } from './fleet';

// Node identity colours. forge copper and mini lavender carry over from
// Duet; every machine added later takes the next unused colour in this
// order (the coordinator assigns it, see cluster/nexus_cluster/accents.py,
// which must list the same names in the same order). They mark *which
// machine* — the app's indigo accent stays for controls and "live" state.
// `ink` is the lighter tone for text.
export const NODE_ACCENTS = {
  copper:   { rgb: '233,161,91',  hex: '#E9A15B', ink: '#F2BB84' },
  lavender: { rgb: '169,154,245', hex: '#A99AF5', ink: '#C3B8FA' },
  sky:      { rgb: '125,183,238', hex: '#7DB7EE', ink: '#A9D0F5' },
  teal:     { rgb: '95,196,208',  hex: '#5FC4D0', ink: '#93DAE3' },
  rose:     { rgb: '238,148,180', hex: '#EE94B4', ink: '#F5B9CE' },
  gold:     { rgb: '227,198,110', hex: '#E3C66E', ink: '#EEDA9C' },
  coral:    { rgb: '240,143,126', hex: '#F08F7E', ink: '#F6B5A9' },
  pine:     { rgb: '141,191,106', hex: '#8DBF6A', ink: '#B2D695' },
  orchid:   { rgb: '209,139,230', hex: '#D18BE6', ink: '#E2B3F0' },
  sand:     { rgb: '205,183,154', hex: '#CDB79A', ink: '#DFD0BC' },
  steel:    { rgb: '154,168,189', hex: '#9AA8BD', ink: '#BEC8D6' },
  ruby:     { rgb: '224,122,143', hex: '#E07A8F', ink: '#EDA3B2' },
  neutral:  { rgb: '180,198,230', hex: '#B4C6E6', ink: '#D8DCEC' },   // a node with no colour yet
} as const;

export type PodAccent = keyof typeof NODE_ACCENTS;

export const isPodAccent = (v: unknown): v is PodAccent => typeof v === 'string' && v in NODE_ACCENTS;

export const podAccent = (pod: Pick<Pod, 'accent'> | null | undefined) => NODE_ACCENTS[pod?.accent ?? 'neutral'];
