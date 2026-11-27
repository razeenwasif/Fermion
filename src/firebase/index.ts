import { initializeApp, type FirebaseApp } from 'firebase/app';
import { getAuth, GoogleAuthProvider, type Auth } from 'firebase/auth';
import { getFirestore, type Firestore } from 'firebase/firestore';
import { getStorage, type FirebaseStorage } from 'firebase/storage';
import { getDatabase, type Database } from 'firebase/database';
import { hasFirebaseConfig, isDirectMode } from '../lib/mode';

// VITE_FIREBASE_DATABASE_URL is optional — if unset we derive the
// default-region URL from the project_id. Override the env var if
// your RTDB lives in a non-US region (URL would end in
// `.<region>.firebasedatabase.app/` instead of `.firebaseio.com/`).
const projectId = import.meta.env.VITE_FIREBASE_PROJECT_ID;
const defaultDatabaseURL = projectId
  ? `https://${projectId}-default-rtdb.firebaseio.com`
  : undefined;

const firebaseConfig = {
  apiKey:            import.meta.env.VITE_FIREBASE_API_KEY,
  authDomain:        import.meta.env.VITE_FIREBASE_AUTH_DOMAIN,
  projectId,
  storageBucket:     import.meta.env.VITE_FIREBASE_STORAGE_BUCKET,
  messagingSenderId: import.meta.env.VITE_FIREBASE_MESSAGING_SENDER_ID,
  appId:             import.meta.env.VITE_FIREBASE_APP_ID,
  databaseURL:       import.meta.env.VITE_FIREBASE_DATABASE_URL || defaultDatabaseURL,
};

const enabled = !isDirectMode() && hasFirebaseConfig();

export const firebaseApp = (enabled ? initializeApp(firebaseConfig) : null) as unknown as FirebaseApp;
export const auth = (enabled ? getAuth(firebaseApp) : null) as unknown as Auth;
export const googleProvider = (enabled ? new GoogleAuthProvider() : null) as unknown as GoogleAuthProvider;
export const db = (enabled ? getFirestore(firebaseApp) : null) as unknown as Firestore;
export const storage = (enabled ? getStorage(firebaseApp) : null) as unknown as FirebaseStorage;
export const rtdb = (enabled ? getDatabase(firebaseApp) : null) as unknown as Database;
