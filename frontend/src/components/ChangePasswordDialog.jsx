import React, { useEffect, useState } from "react";
import toast from "react-hot-toast";
import Modal from "./Modal.jsx";
import api from "../services/api";

// A signed-in user changes their own password (30 Nov 2026): the current one
// is required. Other sign-ins of this user end; this one stays.
export default function ChangePasswordDialog({ open, onClose }) {
  const [oldPw, setOldPw] = useState("");
  const [newPw, setNewPw] = useState("");
  const [again, setAgain] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const close = () => { setOldPw(""); setNewPw(""); setAgain(""); setErr(""); onClose(); };
  // A fresh dialog every time it opens (2 Dec 2026 audit: a late error showed next time).
  useEffect(() => { if (open) setErr(""); }, [open]);
  const save = async () => {
    if (busy) return;                     // Enter twice / Enter + click: one request only
    setErr("");
    if (!oldPw) { setErr("Type your current password"); return; }
    if (newPw.length < 8) { setErr("The new password needs at least 8 characters"); return; }
    if (newPw !== again) { setErr("The two new passwords do not match"); return; }
    setBusy(true);
    try {
      await api.post("/auth/change-password", { old_password: oldPw, new_password: newPw });
      toast.success("Password changed");
      close();
    } catch (e) {
      setErr(e?.response?.data?.message || "Could not change the password");
    } finally {
      setBusy(false);
    }
  };
  return (
    <Modal open={open} onClose={close} size="md" title="Change my password"
      footer={<>
        <button type="button" className="btn-secondary" onClick={close}>Cancel</button>
        <button type="button" className="btn-primary" disabled={busy} onClick={save}>{busy ? "Saving…" : "Change password"}</button>
      </>}>
      <div className="space-y-3">
        {[["Current password", oldPw, setOldPw, "current-password"], ["New password", newPw, setNewPw, "new-password"],
          ["New password again", again, setAgain, "new-password"]].map(([label, v, set, ac]) => (
          <label key={label} className="block text-sm font-semibold text-slate-700 dark:text-slate-200">
            {label}
            <input type="password" autoComplete={ac} className="input-field mt-1 w-full" value={v}
              onChange={(e) => { set(e.target.value); setErr(""); }}
              onKeyDown={(e) => { if (e.key === "Enter") save(); }} />
          </label>
        ))}
        {err && <p className="text-sm font-semibold text-rose-600">{err}</p>}
        <p className="text-xs text-slate-500">Your other sign-ins (other PCs, phones) end; this one stays signed in.</p>
      </div>
    </Modal>
  );
}
