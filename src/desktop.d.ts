// Bridge exposed by electron/preload.cjs. Absent on the hosted site.
interface NexusDesktopBridge {
  isDesktop: true;
  platform: string;
  version: string | null;
  googleSignIn: () => Promise<boolean>;
  onGoogleCredential: (cb: (cred: { idToken: string | null; accessToken: string | null }) => void) => () => void;
}

/** Where this copy of the app was built (vite.config.ts). */
declare const __BUILD__: { commit: string; host: string; at: string };

interface Window {
  nexusDesktop?: NexusDesktopBridge;
}
