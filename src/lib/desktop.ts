/** The macOS desktop app draws its window buttons over the page's top-left corner. */
export const HAS_WINDOW_BUTTONS = typeof window !== 'undefined' && window.nexusDesktop?.platform === 'darwin';
