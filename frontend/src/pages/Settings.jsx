import React, { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import toast from "react-hot-toast";
import { useQueryClient } from "@tanstack/react-query";
import {
  ShieldCheck, Users, Mail, FileText, Boxes, Grid3x3, Factory,
  Store as StoreIcon, Tag, ServerCog, ChevronRight, Lock, Printer, DatabaseBackup,
} from "lucide-react";
import { settingsService } from "../services/settingsService.js";
import { fmtStamp } from "../lib/format.js";
import { barcodeService } from "../services/barcodeService.js";
import { useAuth } from "../context/AuthContext.jsx";
import { useStores } from "../context/StoreContext.jsx";
import Glyph from "../components/Glyph.jsx";
import BarcodeLabel from "../components/BarcodeLabel.jsx";
import PrinterStatus from "../components/label/PrinterStatus.jsx";
import { printerStatusKey } from "../components/label/usePrinterStatus.js";
import { downloadFile } from "../utils/download.js";
import { helperStatus } from "../utils/labelHelper.js";
import { partKioskService } from "../services/partKioskService.js";
import { Search as KioskIcon, Database as ErpIcon } from "lucide-react";
import api from "../services/api";

// Shortcuts to the admin-manageable screens that already exist — one place to
// reach everything, instead of rebuilding them here.
const HUB = [
  { to: "/admin", label: "User Management", desc: "Users, roles, per-module rights, passwords", icon: Users },
  { to: "/departments", label: "Department Emails", desc: "Reorder / low-stock mail recipients", icon: Mail },
  { to: "/report-recipients", label: "Report Recipients", desc: "Who gets the daily window-time sheet", icon: FileText },
  { to: "/parts", label: "Part Master", desc: "Min / reorder / max, rate, category", icon: Boxes },
  // Child Parts Store only — hidden while that store is switched off.
  { to: "/rack-bins", label: "Rack / Bin Master", desc: "Bin capacity, block / unblock", icon: Grid3x3, store: "CHILD_PART" },
  { to: "/suppliers", label: "Supplier Master", desc: "Supplier list and details", icon: Factory },
];

// QR is the internal label's code (it carries only the Part No.); the 1D codes
// stay selectable for scanners that cannot read a QR.
const SYMBOLOGIES = [
  { key: "QR", label: "QR code" },
  { key: "CODE128", label: "Code-128" },
  { key: "CODE39", label: "Code-39" },
];

// The label preview shows the template on a sample part (spec 3's example),
// not a real one — it is the layout being checked here, not a part's data.
const SAMPLE = { partNo: "SP-10254", description: "Proximity Sensor", location: "A1-03" };

const PRINTER_CONNECTIONS = [
  { key: "BROWSER", label: "Browser print dialog" },
  { key: "NETWORK", label: "Network printer (host + port)" },
];

function SectionHead({ icon: Icon, title, hint }) {
  return (
    <div className="mb-4 flex items-start gap-3">
      <span className="grid h-9 w-9 shrink-0 place-items-center rounded-xl bg-toyotared/10 text-toyotared">
        <Icon size={18} />
      </span>
      <div>
        <h3 className="text-base font-bold text-slate-800 dark:text-white">{title}</h3>
        {hint && <p className="text-xs text-slate-400">{hint}</p>}
      </div>
    </div>
  );
}

// A small on/off switch.
function Toggle({ on, onClick, disabled }) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      role="switch"
      aria-checked={on}
      className={`relative inline-flex h-6 w-11 shrink-0 items-center rounded-full transition-colors disabled:opacity-50
        ${on ? "bg-emerald-500" : "bg-slate-300 dark:bg-navy-700"}`}
    >
      <span className={`inline-block h-5 w-5 transform rounded-full bg-white shadow transition-transform ${on ? "translate-x-5" : "translate-x-0.5"}`} />
    </button>
  );
}

function YesNo({ ok, yes = "On", no = "Off" }) {
  return (
    <span className={`inline-block rounded-full px-2 py-0.5 text-[11px] font-semibold ${
      ok ? "bg-emerald-100 text-emerald-700 dark:bg-emerald-500/20 dark:text-emerald-300"
         : "bg-slate-100 text-slate-500 dark:bg-navy-800 dark:text-slate-400"}`}>
      {ok ? yes : no}
    </span>
  );
}

function Row({ label, children }) {
  return (
    <div className="flex items-center justify-between gap-3 py-1.5 text-sm">
      <span className="text-slate-500 dark:text-slate-400">{label}</span>
      <span className="font-medium text-slate-700 dark:text-slate-200">{children}</span>
    </div>
  );
}

// A backup file's size, e.g. "16.9 MB".
const fmtSize = (bytes) => {
  if (bytes == null) return "—";
  if (bytes >= 1024 * 1024) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  return `${Math.max(1, Math.round(bytes / 1024))} KB`;
};

// The daily database backup (the store's "Roz ka automatic backup", 16 Oct
// 2026): when it runs, the newest good copy, the last failure if the last try
// failed, and "Back up now" for a copy on the spot (e.g. before a big change).
function BackupBox({ backup, onDone }) {
  const [running, setRunning] = useState(false);
  const { last, newest } = backup;
  const failed = last && last.ok === false;

  const backUpNow = async () => {
    setRunning(true);
    try {
      const res = await settingsService.backupNow();
      if (res.data.data?.ok) toast.success(res.data.message || "Backup saved");
      else toast.error(res.data.message || "Backup not made");
    } catch (e) {
      toast.error(e?.response?.data?.message || "Could not run the backup");
    } finally {
      setRunning(false);
      onDone();
    }
  };

  return (
    <div className="rounded-xl border border-slate-200 p-4 sm:col-span-2 lg:col-span-3 dark:border-navy-800">
      <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
        <p className="flex items-center gap-2 text-sm font-semibold text-slate-800 dark:text-white">
          <DatabaseBackup size={15} className="text-toyotared" /> Database backup
        </p>
        {backup.available && (
          <button type="button" onClick={backUpNow} disabled={running} className="btn-secondary disabled:opacity-50">
            {running ? "Backing up…" : "Back up now"}
          </button>
        )}
      </div>
      {!backup.available ? (
        <p className="text-sm text-slate-500 dark:text-slate-400">
          {backup.error || "Not available — this database is not a file, so there is nothing to copy."}
        </p>
      ) : (
        <>
          <Row label="Automatic backup">
            <YesNo ok={backup.enabled} yes={`Daily at ${backup.time}`} no="Off" />
          </Row>
          <Row label="Last backup">
            <span className="block text-right">
              {newest
                ? `${fmtStamp(newest.at)} · ${newest.file} · ${fmtSize(newest.size_bytes)} · kept ${backup.keep_days} days`
                : "None yet"}
            </span>
          </Row>
          {/* "Back up now" copies have their own name, so the night's automatic
              backup never replaces the copy taken before a big change (review,
              16 Oct 2026). */}
          <Row label="Last “Back up now”">
            <span className="block text-right">
              {backup.newest_manual
                ? `${fmtStamp(backup.newest_manual.at)} · ${backup.newest_manual.file} · ${fmtSize(backup.newest_manual.size_bytes)} · newest ${backup.keep_manual ?? 10} kept`
                : "None"}
            </span>
          </Row>
          {failed && (
            <p className="mt-1 rounded-lg bg-red-50 px-3 py-2 text-xs text-red-700 dark:bg-red-500/10 dark:text-red-300">
              Last try failed ({fmtStamp(last.at)}): {last.error}
            </p>
          )}
          {backup.error && !(failed && last.error === backup.error) && (
            <p className="mt-1 rounded-lg bg-red-50 px-3 py-2 text-xs text-red-700 dark:bg-red-500/10 dark:text-red-300">
              {backup.error}
            </p>
          )}
          {backup.future_dated?.length > 0 && (
            <p className="mt-1 rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-800 dark:bg-amber-500/10 dark:text-amber-300">
              Dated in the future (the clock was ahead when it was made), so not counted as a backup:{" "}
              <span className="break-all font-mono">{backup.future_dated.join(", ")}</span>. Check the server’s date and time.
            </p>
          )}
          <Row label="Folder">
            <span className="block text-right">
              <span className="break-all font-mono text-xs">{backup.folder}</span>
              <span className="text-slate-400"> · {backup.count} daily · {backup.manual_count ?? 0} “Back up now”</span>
            </span>
          </Row>
          <p className="mt-1 text-[11px] text-slate-400">
            A verified copy of the database every day; the newest {backup.keep_days} are kept. “Back up now” copies are
            kept apart (newest {backup.keep_manual ?? 10}) and the hand-made backup_before_* copies are never touched. The
            time, days kept and the on/off switch are set in the server’s <code>.env</code> (BACKUP_TIME,
            BACKUP_KEEP_DAYS, BACKUP_KEEP_MANUAL, BACKUP_ENABLED).
          </p>
        </>
      )}
    </div>
  );
}

// Direct label printing (5 Nov 2026: "ek file iske admin section me dal de m
// usko install kru or setup doone us pc pr"): the DX label helper for a PC with
// a label printer, to download and install there, and whether it runs on the
// PC this page is open on.
function LabelHelperBox() {
  const [st, setSt] = useState(undefined);       // undefined = checking, null = not running
  const [busy, setBusy] = useState(false);
  const check = () => {
    setSt(undefined);
    helperStatus().then(setSt);
  };
  useEffect(check, []);
  const download = async () => {
    setBusy(true);
    try {
      await downloadFile("/admin/label-helper.zip", "DX Label Helper.zip");
    } catch {
      toast.error("Could not download the label helper");
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="grid gap-6 lg:grid-cols-[1fr_minmax(0,22rem)]">
      <div className="max-w-2xl space-y-3 text-sm text-slate-600 dark:text-slate-300">
        <p>
          With the helper on a PC that has a label printer, <b>Print</b> on Packets &amp; QR Labels sends the labels
          straight to the printer at their exact size: no print window, no date or link line, no paper size to set in
          the printer driver. Without it, the browser's print window opens.
        </p>
        <ol className="list-decimal space-y-1 pl-5">
          <li>On that PC, install the label printer's Windows driver (GoDEX G530: the GoDEX driver).</li>
          <li>Open this page on that PC and click <b>Download label helper</b>.</li>
          <li>Extract the zip, e.g. to <code>C:\DX_Store\label-helper</code>.</li>
          <li>Double-click <b>install-autostart.bat</b> in it: the helper starts now, hidden, and with Windows from then on.</li>
          <li>Click <b>Check again</b> here: it should say Running. If Chrome / Edge asks to let the site reach this device, choose <b>Allow</b>.</li>
        </ol>
        <p className="text-[12px] text-slate-500 dark:text-slate-400">
          To remove it: <b>remove-autostart.bat</b> in the same folder. Its log: %LOCALAPPDATA%\DXStore\label-helper.log.
        </p>
        <button type="button" onClick={download} disabled={busy} className="btn-primary">
          <Printer size={15} aria-hidden="true" /> {busy ? "Downloading…" : "Download label helper"}
        </button>
      </div>
      <div className="space-y-2 rounded-xl border border-slate-200 p-4 dark:border-navy-800">
        <p className="kpi-label">On this PC</p>
        {st === undefined && <p className="text-sm text-slate-500">Checking…</p>}
        {st === null && (
          <p className="text-sm font-semibold text-amber-700 dark:text-amber-300">Not running — labels print through the print window here.</p>
        )}
        {st && (
          <>
            <p className="text-sm font-semibold text-emerald-700 dark:text-emerald-300">Running — direct print is on</p>
            <p className="text-[12px] text-slate-500 dark:text-slate-400">Printers: {(st.printers || []).join(", ") || "none"}</p>
          </>
        )}
        <button type="button" onClick={check} className="text-[12px] font-semibold text-toyotared hover:underline">Check again</button>
      </div>
    </div>
  );
}

// The Part Search kiosk link (17 Nov 2026: "kiosk bina id password k chalega"):
// an address that opens the kiosk with no login. Anyone with it can search parts
// (stock, place, photo — no rate, no change); New link stops the old one at once.
function KioskLinkBox() {
  const [link, setLink] = useState(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => { partKioskService.getLink().then((r) => setLink(r.data.data)).catch(() => setLink({ enabled: false })); }, []);
  const save = async (body, ok) => {
    setBusy(true);
    try { setLink((await partKioskService.setLink(body)).data.data); toast.success(ok); }
    catch (e) { toast.error(e?.response?.data?.message || "Could not save"); }
    finally { setBusy(false); }
  };
  const url = link?.key ? `${window.location.origin}/k/${link.key}` : "";
  const copy = async () => { try { await navigator.clipboard.writeText(url); toast.success("Link copied"); } catch { toast.error("Copy it from the box"); } };
  if (!link) return <p className="text-sm text-slate-500">Loading…</p>;
  return (
    <div className="max-w-3xl space-y-3 text-sm text-slate-600 dark:text-slate-300">
      <p>Open this link on the kiosk PC: Part Search opens straight away, <b>no ID or password</b>. It shows parts, stock, place
        and photo only — no rate, nothing can be changed. Anyone who has the link can see that, so keep it on the kiosk only.</p>
      <div className="flex flex-wrap items-center gap-2">
        <span className={`badge ${link.enabled ? "bg-emerald-100 text-emerald-800 dark:bg-emerald-500/15 dark:text-emerald-200" : "bg-slate-100 text-slate-600 dark:bg-navy-800 dark:text-slate-300"}`}>
          {link.enabled ? "Link is ON" : "Link is OFF"}</span>
        <button type="button" disabled={busy} className={link.enabled ? "btn-secondary" : "btn-primary"}
          onClick={() => save({ enabled: !link.enabled }, link.enabled ? "Kiosk link turned off" : "Kiosk link turned on")}>
          {link.enabled ? "Turn off" : "Turn on"}</button>
        {link.key && <button type="button" disabled={busy} className="btn-secondary"
          onClick={() => save({ new: true }, "New link made — the old one no longer opens")}>New link</button>}
      </div>
      {link.enabled && url && (
        <div className="flex flex-wrap items-center gap-2">
          <input readOnly value={url} onFocus={(e) => e.target.select()} className="input-field min-w-0 flex-1 font-mono text-[12.5px]" />
          <button type="button" className="btn-primary" onClick={copy}>Copy</button>
          <a href={url} target="_blank" rel="noreferrer" className="btn-secondary">Open</a>
        </div>
      )}
    </div>
  );
}

// ERP Settings (30 Nov 2026: "setting page me erp setting k naam se paramters
// ... with restart button ... cancel and restart button"): this machine's ERP
// connection - IP, port, database, login, how often it reads. Cancel puts back
// what is saved; Save & Restart writes them and reconnects to ERP at once.
function ErpSettingsBox() {
  const [data, setData] = useState(null);
  const [form, setForm] = useState({});
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState(null);
  const load = () => api.get("/erp/settings").then((r) => {
    const d = r.data.data;
    setData(d);
    setForm(Object.fromEntries(d.fields.map((f) => [f.key, f.kind === "secret" ? "" : String(f.value ?? "")])));
  }).catch(() => setData(false));
  useEffect(() => { load(); }, []);
  if (data === null) return <p className="text-sm text-slate-500">Loading…</p>;
  if (data === false) return <p className="text-sm text-rose-600">Could not load the ERP settings.</p>;
  const original = Object.fromEntries(data.fields.map((f) => [f.key, f.kind === "secret" ? "" : String(f.value ?? "")]));
  const dirty = Object.keys(form).some((k) => form[k] !== original[k]);
  const cancel = () => { setForm(original); setResult(null); };
  const showResult = (r) => {
    setResult(r);
    if (r?.ok) toast.success(`Connected to ERP (${r.database || "database"}) — reading now`);
    else toast.error(r?.error || "ERP not reachable");
  };
  const saveRestart = async () => {
    setBusy(true);
    try {
      const values = Object.fromEntries(Object.entries(form).filter(([k, v]) => v !== original[k]));
      const res = (await api.put("/erp/settings", { values, restart: true })).data;
      toast.success(res.message);
      const d = res.data?.settings;
      // Saved even if the reply carries no settings (2 Dec 2026 audit): read them again.
      if (d) {
        setData(d);
        setForm(Object.fromEntries(d.fields.map((f) => [f.key, f.kind === "secret" ? "" : String(f.value ?? "")])));
      } else {
        load();
      }
      if (res.data?.restart) showResult(res.data.restart);
    } catch (e) {
      toast.error(e?.response?.data?.message || "Could not save");
    } finally {
      setBusy(false);
    }
  };
  const restartOnly = async () => {
    setBusy(true);
    try { showResult((await api.post("/erp/settings/restart")).data.data); }
    catch (e) { toast.error(e?.response?.data?.message || "Could not restart"); }
    finally { setBusy(false); }
  };
  return (
    <div className="space-y-4">
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {data.fields.map((f) => (
          <label key={f.key} className="text-[12px] font-semibold text-slate-600 dark:text-slate-300">
            {f.label}
            <input
              type={f.kind === "secret" ? "password" : f.kind === "int" ? "number" : "text"}
              min={f.min ?? undefined} max={f.max ?? undefined}
              // "new-password": Chrome never fills the DX Store login password
              // into the ERP password box (2 Dec 2026 audit).
              autoComplete={f.kind === "secret" ? "new-password" : "off"}
              placeholder={f.kind === "secret" ? (f.set ? "•••••• (saved — type to change)" : "not set") : ""}
              className={`input-field mt-1 w-full font-mono text-[13px] ${form[f.key] !== original[f.key] ? "ring-2 ring-amber-400" : ""}`}
              value={form[f.key] ?? ""} onChange={(e) => setForm((p) => ({ ...p, [f.key]: e.target.value }))} />
            <span className="mt-0.5 block text-[10.5px] font-normal text-slate-400">{f.key}</span>
          </label>
        ))}
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <button type="button" className="btn-primary" disabled={busy || !dirty} onClick={saveRestart}>
          {busy ? "Working…" : "Save & Restart"}
        </button>
        <button type="button" className="btn-secondary" disabled={busy || !dirty} onClick={cancel}>Cancel</button>
        <button type="button" className="btn-secondary" disabled={busy || dirty} onClick={restartOnly}
          title={dirty ? "Save or cancel the changes first" : "Reconnect to ERP with the saved settings and read now"}>
          Restart ERP connection
        </button>
        {result && (
          <span className={`badge ${result.ok ? "bg-emerald-100 text-emerald-800 dark:bg-emerald-500/15 dark:text-emerald-200" : "bg-rose-100 text-rose-700 dark:bg-rose-500/15 dark:text-rose-200"}`}>
            {result.ok ? `Connected · ${result.database}` : `Not connected · ${result.error}`}
          </span>
        )}
      </div>
      <p className="text-[12px] text-slate-500">
        Saved in this machine&apos;s backend {data.env_file} (the old file is kept as a copy). Restart reconnects to ERP only —
        the app keeps running and nobody is signed out.
      </p>
    </div>
  );
}

export default function Settings() {
  const { user } = useAuth();
  const { stores: liveStores } = useStores();
  const hub = HUB.filter((h) => !h.store || liveStores.some((s) => s.code === h.store));
  const [status, setStatus] = useState(null);
  const [visibility, setVisibility] = useState([]);
  const [label, setLabel] = useState(null);
  const [savingLabel, setSavingLabel] = useState(false);
  // Label printer: undefined = loading, null = could not load.
  const [printer, setPrinter] = useState(undefined);
  const [savingPrinter, setSavingPrinter] = useState(false);
  const qc = useQueryClient();

  // Re-read System status, e.g. after "Back up now" so the new copy shows.
  const reloadStatus = () => settingsService.systemStatus().then((r) => setStatus(r.data.data)).catch(() => {});

  useEffect(() => {
    if (!user?.is_admin) return;
    settingsService.systemStatus().then((r) => setStatus(r.data.data)).catch(() => {});
    settingsService.storeVisibility().then((r) => setVisibility(r.data.data || [])).catch(() => {});
    settingsService.labelConfig().then((r) => setLabel(r.data.data)).catch(() => {});
    barcodeService.labelPrinter().then((r) => setPrinter(r.data.data || null)).catch(() => setPrinter(null));
  }, [user?.is_admin]);

  const toggleStore = async (code, next) => {
    try {
      await settingsService.setStoreActive(code, next);
      setVisibility((v) => v.map((s) => (s.code === code ? { ...s, is_active: next } : s)));
      toast.success(next ? "Store shown" : "Store hidden");
    } catch (e) {
      toast.error(e?.response?.data?.message || "Could not update the store");
    }
  };

  const toggleSection = async (code, id, next) => {
    try {
      await settingsService.setSectionActive(id, next);
      setVisibility((v) => v.map((s) => (s.code === code
        ? { ...s, sections: s.sections.map((sec) => (sec.id === id ? { ...sec, is_active: next } : sec)) }
        : s)));
    } catch (e) {
      toast.error(e?.response?.data?.message || "Could not update the section");
    }
  };

  const setLabelField = (k, val) => setLabel((l) => ({ ...l, [k]: val }));

  const saveLabel = async () => {
    setSavingLabel(true);
    try {
      const res = await settingsService.setLabelConfig({
        width_mm: Number(label.width_mm),
        height_mm: Number(label.height_mm),
        symbology: label.symbology,
        show_part_no: !!label.show_part_no,
        show_description: !!label.show_description,
        show_location: label.show_location !== false,
        description_max_chars: Number(label.description_max_chars),
      });
      setLabel(res.data.data);
      // Every print dialog reads the template from this shared cache.
      qc.invalidateQueries({ queryKey: ["label-config"] });
      toast.success("Label settings saved");
    } catch (e) {
      toast.error(e?.response?.data?.message || "Could not save label settings");
    } finally {
      setSavingLabel(false);
    }
  };

  const setPrinterField = (k, val) => setPrinter((p) => ({ ...p, [k]: val }));
  const printerNetwork = printer?.connection === "NETWORK";

  const savePrinter = async () => {
    const name = (printer?.name || "").trim();
    const host = (printer?.host || "").trim();
    const port = Number(printer?.port);
    if (!name) { toast.error("Give the printer a name"); return; }
    if (printerNetwork && !host) { toast.error("A network printer needs its host (IP address or name)"); return; }
    if (printerNetwork && !(Number.isInteger(port) && port >= 1 && port <= 65535)) {
      toast.error("Port must be a whole number from 1 to 65535"); return;
    }
    setSavingPrinter(true);
    try {
      const res = await barcodeService.saveLabelPrinter({
        name,
        connection: printer.connection || "BROWSER",
        host: host || null,
        port: Number.isInteger(port) && port > 0 ? port : 9100,
      });
      if (res.data.data) setPrinter(res.data.data);
      // Re-check with the new settings (a network printer is dialled again).
      qc.invalidateQueries({ queryKey: printerStatusKey });
      toast.success("Label printer saved");
    } catch (e) {
      toast.error(e?.response?.data?.message || "Could not save the label printer");
    } finally {
      setSavingPrinter(false);
    }
  };

  // A saved symbology this screen no longer offers (e.g. an old EAN13) stays
  // visible in the list rather than silently reading as something else.
  const symbologies = label && !SYMBOLOGIES.some((s) => s.key === label.symbology) && label.symbology
    ? [...SYMBOLOGIES, { key: label.symbology, label: `${label.symbology} (prints as Code-128)` }]
    : SYMBOLOGIES;

  if (!user?.is_admin) {
    return (
      <div className="card max-w-lg mx-auto mt-10 text-center">
        <ShieldCheck size={28} className="mx-auto text-slate-300 mb-2" />
        <p className="text-sm text-slate-500 dark:text-slate-400">This page is for administrators only.</p>
      </div>
    );
  }

  return (
    <div className="space-y-6">
      <div>
        <h2 className="text-lg font-bold text-slate-800 dark:text-white">Settings</h2>
        <p className="text-xs text-slate-400">Everything an admin manages, in one place.</p>
      </div>

      {/* 1 — hub of existing admin screens */}
      <div className="card">
        <SectionHead icon={ServerCog} title="Admin & masters" hint="Open any management screen" />
        <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
          {hub.map(({ to, label: l, desc, icon: Icon }) => (
            <Link key={to} to={to}
              className="group flex items-center gap-3 rounded-xl border border-slate-200 bg-white p-3
                hover:border-toyotared/50 hover:shadow-sm dark:border-navy-800 dark:bg-navy-900">
              <span className="grid h-9 w-9 shrink-0 place-items-center rounded-lg bg-slate-100 text-slate-600
                group-hover:bg-toyotared/10 group-hover:text-toyotared dark:bg-navy-800 dark:text-slate-300">
                <Icon size={18} />
              </span>
              <span className="min-w-0 flex-1">
                <span className="block text-sm font-semibold text-slate-800 dark:text-white">{l}</span>
                <span className="block truncate text-xs text-slate-400">{desc}</span>
              </span>
              <ChevronRight size={16} className="text-slate-300 group-hover:text-toyotared" />
            </Link>
          ))}
        </div>
      </div>

      {/* 2 — store / section visibility */}
      <div className="card">
        <SectionHead icon={StoreIcon} title="Store & section visibility"
          hint="Turn a store or a section off to hide it everywhere — sidebar, store list and landing page" />
        <div className="space-y-3">
          {visibility.map((s) => (
            <div key={s.code} className="rounded-xl border border-slate-200 dark:border-navy-800">
              <div className="flex items-center justify-between gap-3 px-4 py-3">
                <div className="flex items-center gap-2 min-w-0">
                  <Glyph icon={s.icon || StoreIcon} size={18} className="shrink-0 text-slate-500 dark:text-slate-400" />
                  <div className="min-w-0">
                    <p className="text-sm font-semibold text-slate-800 dark:text-white truncate">{s.name}</p>
                    <p className="text-[11px] text-slate-400">{s.code}</p>
                  </div>
                </div>
                <div className="flex items-center gap-2">
                  <YesNo ok={s.is_active} yes="Visible" no="Hidden" />
                  <Toggle on={s.is_active} onClick={() => toggleStore(s.code, !s.is_active)} />
                </div>
              </div>
              {s.sections.length > 0 && (
                <div className="border-t border-slate-100 dark:border-navy-800 px-4 py-2">
                  {s.sections.map((sec) => (
                    <div key={sec.id} className="flex items-center justify-between py-1.5">
                      <span className={`text-sm ${sec.is_active ? "text-slate-700 dark:text-slate-200" : "text-slate-400 line-through"}`}>
                        {sec.name}
                      </span>
                      <Toggle on={sec.is_active} disabled={!s.is_active}
                        onClick={() => toggleSection(s.code, sec.id, !sec.is_active)} />
                    </div>
                  ))}
                </div>
              )}
            </div>
          ))}
          {visibility.length === 0 && <p className="text-sm text-slate-400">No stores.</p>}
        </div>
      </div>

      {/* 3 — barcode label editor */}
      {label && (
        <div className="card">
          <SectionHead icon={Tag} title="Part label"
            hint="The printed internal label — QR (Part No. only) + Part No., description and location" />
          <div className="grid gap-6 lg:grid-cols-[1fr_auto]">
            <div className="grid grid-cols-2 gap-3 max-w-lg">
              <label className="block">
                <span className="text-xs font-semibold text-slate-600 dark:text-slate-300">Width (mm)</span>
                <input type="number" min="20" max="300" value={label.width_mm}
                  onChange={(e) => setLabelField("width_mm", e.target.value)} className="input-field mt-1 w-full" />
              </label>
              <label className="block">
                <span className="text-xs font-semibold text-slate-600 dark:text-slate-300">Height (mm)</span>
                <input type="number" min="10" max="300" value={label.height_mm}
                  onChange={(e) => setLabelField("height_mm", e.target.value)} className="input-field mt-1 w-full" />
              </label>
              <label className="block">
                <span className="text-xs font-semibold text-slate-600 dark:text-slate-300">Symbology</span>
                <select value={label.symbology} onChange={(e) => setLabelField("symbology", e.target.value)}
                  className="input-field mt-1 w-full">
                  {symbologies.map((s) => <option key={s.key} value={s.key}>{s.label}</option>)}
                </select>
              </label>
              <label className="block">
                <span className="text-xs font-semibold text-slate-600 dark:text-slate-300">Description max chars</span>
                <input type="number" min="8" max="120" value={label.description_max_chars}
                  onChange={(e) => setLabelField("description_max_chars", e.target.value)} className="input-field mt-1 w-full" />
              </label>
              <label className="col-span-2 flex items-center gap-2 cursor-pointer select-none">
                <input type="checkbox" checked={!!label.show_part_no}
                  onChange={(e) => setLabelField("show_part_no", e.target.checked)} className="accent-toyotared" />
                <span className="text-sm text-slate-600 dark:text-slate-300">Show part number on label</span>
              </label>
              <label className="col-span-2 flex items-center gap-2 cursor-pointer select-none">
                <input type="checkbox" checked={!!label.show_description}
                  onChange={(e) => setLabelField("show_description", e.target.checked)} className="accent-toyotared" />
                <span className="text-sm text-slate-600 dark:text-slate-300">Show description on label</span>
              </label>
              <label className="col-span-2 flex items-center gap-2 cursor-pointer select-none">
                <input type="checkbox" checked={label.show_location !== false}
                  onChange={(e) => setLabelField("show_location", e.target.checked)} className="accent-toyotared" />
                <span className="text-sm text-slate-600 dark:text-slate-300">
                  Show location on label <span className="text-slate-400">(prints “Location: —” when a part has none)</span>
                </span>
              </label>
              <div className="col-span-2">
                <button onClick={saveLabel} disabled={savingLabel} className="btn-primary">
                  {savingLabel ? "Saving…" : "Save label settings"}
                </button>
              </div>
            </div>

            {/* live preview — the real label renderer, at the label's real proportion */}
            <div className="flex flex-col items-center gap-2">
              <div className="rounded-lg border-2 border-dashed border-slate-300 bg-slate-50 p-3 dark:border-navy-700 dark:bg-navy-800">
                <BarcodeLabel value={SAMPLE.partNo} partNo={SAMPLE.partNo} description={SAMPLE.description}
                  location={SAMPLE.location} config={label} maxWidth={280} maxHeight={170} />
              </div>
              <span className="text-[11px] text-slate-400">
                Sample part · {label.width_mm} × {label.height_mm} mm ·{" "}
                {(symbologies.find((s) => s.key === label.symbology) || {}).label || label.symbology}
              </span>
            </div>
          </div>
        </div>
      )}

      {/* 3b — the store label printer + its live status */}
      <div className="card">
        <SectionHead icon={Printer} title="Label printer"
          hint="The printer the part labels go to, and how the app checks it" />
        {printer === undefined && <div className="skeleton h-24 w-full max-w-lg" />}
        {printer === null && (
          <p className="text-sm text-slate-500 dark:text-slate-400">
            Could not load the label printer settings. Reload the page to try again.
          </p>
        )}
        {printer && (
          <div className="grid gap-6 lg:grid-cols-[1fr_minmax(0,22rem)]">
            <div className="grid max-w-lg grid-cols-2 gap-3">
              <label className="col-span-2 block">
                <span className="text-xs font-semibold text-slate-600 dark:text-slate-300">Name</span>
                <input value={printer.name || ""} maxLength={80}
                  onChange={(e) => setPrinterField("name", e.target.value)}
                  placeholder="Spare Parts Store Label Printer" className="input-field mt-1 w-full" />
              </label>
              <label className="col-span-2 block">
                <span className="text-xs font-semibold text-slate-600 dark:text-slate-300">Connection</span>
                <select value={printer.connection || "BROWSER"}
                  onChange={(e) => setPrinterField("connection", e.target.value)} className="input-field mt-1 w-full">
                  {PRINTER_CONNECTIONS.map((c) => <option key={c.key} value={c.key}>{c.label}</option>)}
                </select>
              </label>
              <label className="block">
                <span className="text-xs font-semibold text-slate-600 dark:text-slate-300">Host</span>
                <input value={printer.host || ""} disabled={!printerNetwork}
                  onChange={(e) => setPrinterField("host", e.target.value)}
                  placeholder="e.g. 192.168.1.50" className="input-field mt-1 w-full disabled:opacity-50" />
              </label>
              <label className="block">
                <span className="text-xs font-semibold text-slate-600 dark:text-slate-300">Port</span>
                <input type="number" min="1" max="65535" value={printer.port ?? 9100} disabled={!printerNetwork}
                  onChange={(e) => setPrinterField("port", e.target.value)}
                  className="input-field mt-1 w-full disabled:opacity-50" />
              </label>
              <div className="col-span-2">
                <button onClick={savePrinter} disabled={savingPrinter} className="btn-primary">
                  {savingPrinter ? "Saving…" : "Save label printer"}
                </button>
              </div>
            </div>

            <div className="space-y-2 rounded-xl border border-slate-200 p-4 dark:border-navy-800">
              <p className="kpi-label">Live status</p>
              <PrinterStatus />
              <p className="text-[11px] leading-relaxed text-slate-500 dark:text-slate-400">
                Labels always print through the browser's print dialog. With <b>Browser</b> the app cannot
                see the printer, so no status is shown. With <b>Network</b> the server tries a connection to
                host:port (a label printer's raw port is usually 9100) and shows <b>Reachable</b> or{" "}
                <b>Not reachable</b> with the time it checked — reachable means the printer answered on the
                network, not that it has labels loaded. Save first; the status shows the saved settings.
              </p>
            </div>
          </div>
        )}
      </div>

      {/* 3b2 — direct label printing: the helper for a label printer's PC */}
      <div className="card">
        <SectionHead icon={Printer} title="Direct label printing (label helper)"
          hint="Download the helper for a PC with a label printer, and see if it runs on this PC" />
        <LabelHelperBox />
      </div>

      {/* 3b2b — ERP connection settings (admin) */}
      {user?.is_admin && (
        <div className="card">
          <SectionHead icon={ErpIcon} title="ERP Settings"
            hint="ERP server IP, port, database and login, and how often the app reads ERP" />
          <ErpSettingsBox />
        </div>
      )}

      {/* 3b3 — the Part Search kiosk link, no login */}
      <div className="card">
        <SectionHead icon={KioskIcon} title="Kiosk link (no login)"
          hint="An address that opens Part Search on the kiosk without ID or password" />
        <KioskLinkBox />
      </div>

      {/* 3c — outgoing mail server (SMTP): the form moved to Email & Notifications */}
      <div className="card">
        <SectionHead icon={Mail} title="Mail server (SMTP)"
          hint="Moved to Email & Notifications, beside the mail queue, rules and logs." />
        <p className="max-w-2xl text-sm text-slate-600 dark:text-slate-300">
          The mail server settings and the test mail are now on the Email Configuration screen. Nothing
          was reset — the saved host, port and sender are the same ones, edited there.
        </p>
        <Link to="/email/configuration" className="btn-secondary mt-3">
          Open Email Configuration <ChevronRight size={16} aria-hidden="true" />
        </Link>
      </div>

      {/* 4 — read-only system status */}
      {status && (
        <div className="card">
          <SectionHead icon={ServerCog} title="System status" hint="Current operational settings (read-only)" />
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
            <div className="rounded-xl border border-slate-200 dark:border-navy-800 p-4">
              <p className="mb-2 flex items-center gap-2 text-sm font-semibold text-slate-800 dark:text-white">
                <Mail size={15} className="text-toyotared" /> Email
              </p>
              <Row label="SMTP configured"><YesNo ok={status.email.configured} yes="Yes" no="No" /></Row>
              <Row label="From">{status.email.from_display || "—"}</Row>
              <Row label="TLS / SSL">{status.email.use_ssl ? "SSL" : status.email.use_tls ? "STARTTLS" : "None"}</Row>
              {/* When each mail goes out is set per rule now; the .env flag and
                  hour this block used to show are only a rule's starting values. */}
              <Row label="Mail schedules">
                <Link to="/email/rules" className="text-toyotared hover:underline">Notification Rules</Link>
              </Row>
            </div>

            <div className="rounded-xl border border-slate-200 dark:border-navy-800 p-4">
              <p className="mb-2 flex items-center gap-2 text-sm font-semibold text-slate-800 dark:text-white">
                <ServerCog size={15} className="text-toyotared" /> ERP integration
              </p>
              <Row label="Read sync"><YesNo ok={status.erp.read_sync_configured} yes="Configured" no="Off" /></Row>
              <Row label="Pull horizon">{status.erp.sync_since_days} days</Row>
              <Row label="Sync interval">{status.erp.sync_poll_seconds ? `${status.erp.sync_poll_seconds}s` : "Manual"}</Row>
              <Row label="Ledger scan">{status.erp.ledger_poll_seconds ? `${status.erp.ledger_poll_seconds}s` : "Off"}</Row>
              <Row label="Stock write-back"><YesNo ok={status.erp.stock_write_active} yes="Live" no="Off (queued)" /></Row>
            </div>

            <div className="rounded-xl border border-slate-200 dark:border-navy-800 p-4">
              <p className="mb-2 flex items-center gap-2 text-sm font-semibold text-slate-800 dark:text-white">
                <Boxes size={15} className="text-toyotared" /> Uploads
              </p>
              <Row label="Max file size">{status.uploads.max_mb ? `${status.uploads.max_mb} MB` : "—"}</Row>
            </div>

            {status.backup && <BackupBox backup={status.backup} onDone={reloadStatus} />}
          </div>

          <div className="mt-4 flex items-start gap-2 rounded-lg bg-amber-50 px-3 py-2.5 text-xs text-amber-800 dark:bg-amber-500/10 dark:text-amber-300">
            <Lock size={14} className="mt-0.5 shrink-0" />
            <span>
              Secrets — SMTP password, ERP database credentials, the API key, the database URL and CORS —
              are kept in the server’s <code>.env</code> file and are never shown or editable here. Change
              those on the server, then restart the app.
            </span>
          </div>
        </div>
      )}
    </div>
  );
}
