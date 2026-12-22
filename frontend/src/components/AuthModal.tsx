import React, { useState } from 'react';
import { KeyRound, LogOut, Mail, ShieldCheck, X } from 'lucide-react';
import {
  isFirebaseConfigured,
  linkAnonymousWithEmail,
  signInEmailAccount,
  signOutAndStartGuest,
} from '../firebase';
import type { AuthUserState } from '../types';

interface Props {
  authUser: AuthUserState | null;
  onClose: () => void;
  onAuthChanged: (nextUser: AuthUserState, notice: string) => Promise<void>;
}

export const AuthModal: React.FC<Props> = ({ authUser, onClose, onAuthChanged }) => {
  const [tab, setTab] = useState<'save' | 'signin'>('save');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const isLinkedEmail = Boolean(authUser && !authUser.isAnonymous && authUser.email);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setBusy(true);
    try {
      const next =
        tab === 'save'
          ? await linkAnonymousWithEmail(email, password)
          : await signInEmailAccount(email, password);
      await onAuthChanged(
        next,
        tab === 'save'
          ? `Workspace saved to ${next.email}. Your balance sheet, holdings, and audit trail now sync across devices.`
          : `Signed in as ${next.email}. Loaded your isolated treasury workspace.`
      );
      onClose();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Authentication failed');
    } finally {
      setBusy(false);
    }
  };

  const handleSignOut = async () => {
    setError(null);
    setBusy(true);
    try {
      const guest = await signOutAndStartGuest();
      await onAuthChanged(guest, 'Signed out. Switched to a fresh isolated guest workspace.');
      onClose();
    } catch (err: unknown) {
      setError(err instanceof Error ? err.message : 'Failed to sign out');
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 bg-slate-950/80 backdrop-blur-sm flex items-center justify-center p-4">
      <div className="w-full max-w-md rounded-2xl bg-slate-900 border border-slate-700 p-5 space-y-4 shadow-2xl">
        <div className="flex items-start justify-between gap-2">
          <div className="flex items-center gap-2">
            <ShieldCheck className="h-5 w-5 text-emerald-400" />
            <div>
              <h2 className="text-sm font-bold text-white">
                {isLinkedEmail ? 'Account & Workspace Isolation' : 'Save Your Treasury Workspace'}
              </h2>
              <p className="text-[11px] text-slate-400">
                Your session is already isolated. Link an email to access your data on other devices.
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="text-slate-400 hover:text-white cursor-pointer"
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        {!isFirebaseConfigured && (
          <div className="rounded-xl bg-amber-950/60 border border-amber-700/50 p-3 text-xs text-amber-200">
            Local session isolation is active (<code>{authUser?.uid}</code>). Add{' '}
            <code>VITE_FIREBASE_*</code> variables to enable cloud Email/Password sync.
          </div>
        )}

        {isLinkedEmail ? (
          <div className="space-y-3 text-xs">
            <div className="rounded-xl bg-slate-950 border border-emerald-500/40 p-3 space-y-1">
              <div className="text-slate-400">Signed in as</div>
              <div className="font-bold text-emerald-300">{authUser?.email}</div>
              <div className="text-[10px] font-mono text-slate-500">UID: {authUser?.uid}</div>
            </div>
            <button
              type="button"
              disabled={busy}
              onClick={handleSignOut}
              className="w-full inline-flex items-center justify-center gap-1.5 py-2 rounded-xl font-bold bg-rose-950/70 hover:bg-rose-900/70 text-rose-200 border border-rose-700/60 cursor-pointer"
            >
              <LogOut className="h-4 w-4" />
              {busy ? 'Signing out...' : 'Sign Out to Fresh Guest Session'}
            </button>
          </div>
        ) : (
          isFirebaseConfigured && (
            <>
              <div className="grid grid-cols-2 p-1 rounded-xl bg-slate-950 border border-slate-800 text-xs font-bold">
                <button
                  type="button"
                  onClick={() => setTab('save')}
                  className={`py-1.5 rounded-lg cursor-pointer ${
                    tab === 'save' ? 'bg-emerald-500 text-slate-950' : 'text-slate-400 hover:text-white'
                  }`}
                >
                  Save Guest Data
                </button>
                <button
                  type="button"
                  onClick={() => setTab('signin')}
                  className={`py-1.5 rounded-lg cursor-pointer ${
                    tab === 'signin' ? 'bg-indigo-500 text-white' : 'text-slate-400 hover:text-white'
                  }`}
                >
                  Sign In Existing
                </button>
              </div>

              <form onSubmit={handleSubmit} className="space-y-3 text-xs">
                <div>
                  <label className="block text-[11px] text-slate-400 mb-1">Work Email</label>
                  <div className="relative">
                    <Mail className="h-3.5 w-3.5 text-slate-500 absolute left-3 top-1/2 -translate-y-1/2" />
                    <input
                      type="email"
                      required
                      value={email}
                      onChange={(e) => setEmail(e.target.value)}
                      placeholder="owner@umkm.co.id"
                      className="w-full pl-9 pr-3 py-2 rounded-xl bg-slate-950 border border-slate-800 text-slate-100"
                    />
                  </div>
                </div>
                <div>
                  <label className="block text-[11px] text-slate-400 mb-1">Password (min 6 chars)</label>
                  <div className="relative">
                    <KeyRound className="h-3.5 w-3.5 text-slate-500 absolute left-3 top-1/2 -translate-y-1/2" />
                    <input
                      type="password"
                      required
                      minLength={6}
                      value={password}
                      onChange={(e) => setPassword(e.target.value)}
                      placeholder="••••••••"
                      className="w-full pl-9 pr-3 py-2 rounded-xl bg-slate-950 border border-slate-800 text-slate-100"
                    />
                  </div>
                </div>

                {error && (
                  <div className="rounded-lg bg-rose-950/70 border border-rose-500/50 px-3 py-2 text-rose-200">
                    {error}
                  </div>
                )}

                <button
                  type="submit"
                  disabled={busy}
                  className="w-full py-2.5 rounded-xl font-bold bg-emerald-500 hover:bg-emerald-400 disabled:bg-slate-700 text-slate-950 cursor-pointer"
                >
                  {busy
                    ? 'Authenticating...'
                    : tab === 'save'
                    ? 'Link Email & Preserve Current Data'
                    : 'Sign In to Existing Account'}
                </button>
              </form>
            </>
          )
        )}
      </div>
    </div>
  );
};
