import { getApps, initializeApp, type FirebaseApp } from 'firebase/app';
import {
  EmailAuthProvider,
  getAuth,
  linkWithCredential,
  onAuthStateChanged,
  signInAnonymously,
  signInWithEmailAndPassword,
  signOut,
  type Auth,
  type User,
} from 'firebase/auth';
import type { AuthUserState } from './types';

const firebaseConfig = {
  apiKey: (import.meta.env.VITE_FIREBASE_API_KEY as string | undefined)?.trim() ?? '',
  authDomain: (import.meta.env.VITE_FIREBASE_AUTH_DOMAIN as string | undefined)?.trim() ?? '',
  projectId: (import.meta.env.VITE_FIREBASE_PROJECT_ID as string | undefined)?.trim() ?? '',
  appId: (import.meta.env.VITE_FIREBASE_APP_ID as string | undefined)?.trim() ?? '',
};

export const isFirebaseConfigured = Boolean(
  firebaseConfig.apiKey && firebaseConfig.authDomain && firebaseConfig.projectId
);

let appInstance: FirebaseApp | null = null;
let authInstance: Auth | null = null;

function ensureAuth(): Auth | null {
  if (!isFirebaseConfigured) return null;
  if (!appInstance) {
    appInstance = getApps().length > 0 ? getApps()[0] : initializeApp(firebaseConfig);
  }
  if (!authInstance) {
    authInstance = getAuth(appInstance);
  }
  return authInstance;
}

const LOCAL_SESSION_KEY = 'umkm_treasury_session_id';

export function getOrCreateLocalSessionId(): string {
  try {
    let sid = window.localStorage.getItem(LOCAL_SESSION_KEY);
    if (!sid) {
      sid =
        typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function'
          ? `sess_${crypto.randomUUID().replace(/-/g, '').slice(0, 16)}`
          : `sess_${Math.random().toString(36).slice(2, 14)}`;
      window.localStorage.setItem(LOCAL_SESSION_KEY, sid);
    }
    return sid;
  } catch {
    return 'default';
  }
}

function mapFirebaseUser(user: User): AuthUserState {
  return {
    uid: user.uid,
    isAnonymous: user.isAnonymous,
    email: user.email,
    provider: 'firebase',
  };
}

export async function initAuth(): Promise<AuthUserState> {
  const auth = ensureAuth();
  if (!auth) {
    return {
      uid: getOrCreateLocalSessionId(),
      isAnonymous: true,
      email: null,
      provider: 'session_fallback',
    };
  }

  const existing = await new Promise<User | null>((resolve) => {
    const unsub = onAuthStateChanged(auth, (u) => {
      unsub();
      resolve(u);
    });
  });

  if (existing) {
    return mapFirebaseUser(existing);
  }

  const cred = await signInAnonymously(auth);
  return mapFirebaseUser(cred.user);
}

export async function getAuthHeaders(): Promise<Record<string, string>> {
  const auth = ensureAuth();
  if (auth?.currentUser) {
    const token = await auth.currentUser.getIdToken();
    return { Authorization: `Bearer ${token}` };
  }
  return { 'X-Session-ID': getOrCreateLocalSessionId() };
}

export async function getSseAuthQuery(): Promise<string> {
  const auth = ensureAuth();
  if (auth?.currentUser) {
    const token = await auth.currentUser.getIdToken();
    return `token=${encodeURIComponent(token)}`;
  }
  return `session_id=${encodeURIComponent(getOrCreateLocalSessionId())}`;
}

export async function linkAnonymousWithEmail(
  email: string,
  password: string
): Promise<AuthUserState> {
  const auth = ensureAuth();
  if (!auth) {
    throw new Error('Firebase Authentication is not configured in this environment.');
  }
  if (!auth.currentUser) {
    await signInAnonymously(auth);
  }
  const user = auth.currentUser!;
  if (user.isAnonymous) {
    const cred = EmailAuthProvider.credential(email.trim(), password);
    const linked = await linkWithCredential(user, cred);
    await linked.user.getIdToken(true);
    return mapFirebaseUser(linked.user);
  }
  return mapFirebaseUser(user);
}

export async function signInEmailAccount(
  email: string,
  password: string
): Promise<AuthUserState> {
  const auth = ensureAuth();
  if (!auth) {
    throw new Error('Firebase Authentication is not configured in this environment.');
  }
  const cred = await signInWithEmailAndPassword(auth, email.trim(), password);
  await cred.user.getIdToken(true);
  return mapFirebaseUser(cred.user);
}

export async function signOutAndStartGuest(): Promise<AuthUserState> {
  const auth = ensureAuth();
  if (!auth) {
    try {
      window.localStorage.removeItem(LOCAL_SESSION_KEY);
    } catch {
      // ignore storage errors
    }
    return {
      uid: getOrCreateLocalSessionId(),
      isAnonymous: true,
      email: null,
      provider: 'session_fallback',
    };
  }
  await signOut(auth);
  const cred = await signInAnonymously(auth);
  return mapFirebaseUser(cred.user);
}
