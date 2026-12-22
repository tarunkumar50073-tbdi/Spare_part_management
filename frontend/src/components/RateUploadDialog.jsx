import React, { useState } from "react";
import toast from "react-hot-toast";
import { FileSpreadsheet } from "lucide-react";
import Modal from "./Modal.jsx";
import { partService } from "../services/partService.js";

// Rate Upload on Part Master (22 Dec 2026, "excel upload ka bna de, usme se
// part number, rate jo chahiye sirf vo use kar liyo"). Any Excel with a
// Part No / Item Code column and a Rate column; only those two are read.
// Preview first (old -> new), then Apply. The file also joins the Rate List
// that a part made later takes its rate from.

const money = (v) => (v == null ? "—" : Number(v).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 }));
const SHOW = 300;

function Rows({ rows, kind }) {
  if (!rows?.length) return <p className="text-sm text-slate-400 py-3">None.</p>;
  return (
    <div className="max-h-[45vh] overflow-auto border rounded-lg dark:border-slate-700">
      <table className="w-full text-sm">
        <thead className="sticky top-0 bg-slate-50 dark:bg-slate-800 text-xs uppercase text-slate-500">
          <tr>
            <th className="text-left px-3 py-2">Part No</th>
            {kind === "part" && <th className="text-left px-3 py-2">Item Description</th>}
            {kind === "part" && <th className="text-right px-3 py-2">Rate Now</th>}
            <th className="text-right px-3 py-2">{kind === "bad" ? "Rate in File" : "New Rate"}</th>
            {kind === "bad" && <th className="text-right px-3 py-2">Excel Row</th>}
          </tr>
        </thead>
        <tbody>
          {rows.slice(0, SHOW).map((r, i) => (
            <tr key={`${r.part_no}-${i}`} className="border-t dark:border-slate-700">
              <td className="px-3 py-1.5 font-medium">{r.part_no}</td>
              {kind === "part" && <td className="px-3 py-1.5 text-slate-600 dark:text-slate-300">{r.part_name}</td>}
              {kind === "part" && <td className="px-3 py-1.5 text-right text-slate-500">{r.old ? money(r.old) : "No rate"}</td>}
              <td className="px-3 py-1.5 text-right font-semibold">{kind === "bad" ? String(r.rate) : money(r.new ?? r.rate)}</td>
              {kind === "bad" && <td className="px-3 py-1.5 text-right text-slate-500">{r.row}</td>}
            </tr>
          ))}
        </tbody>
      </table>
      {rows.length > SHOW && <p className="text-xs text-slate-400 px-3 py-2">First {SHOW} of {rows.length.toLocaleString("en-IN")} shown.</p>}
    </div>
  );
}

export default function RateUploadDialog({ open, onClose, onDone }) {
  const [file, setFile] = useState(null);
  const [pv, setPv] = useState(null);
  const [tab, setTab] = useState("change");
  const [busy, setBusy] = useState(false);

  const reset = () => { setFile(null); setPv(null); setTab("change"); };
  const close = () => { if (!busy) { reset(); onClose(); } };

  const pick = async (f) => {
    if (!f) return;
    setFile(f); setPv(null); setBusy(true);
    try {
      const res = await partService.previewRates(f);
      setPv(res.data?.data || res.data);
      setTab("change");
    } catch (e) {
      toast.error(e?.response?.data?.message || "Could not read the file");
      setFile(null);
    } finally {
      setBusy(false);
    }
  };

  const apply = async () => {
    setBusy(true);
    try {
      const res = await partService.applyRates(file);
      const d = res.data?.data || res.data;
      toast.success(`${d.changed.toLocaleString("en-IN")} rates changed, ${d.filled.toLocaleString("en-IN")} filled`);
      reset();
      onDone?.();
      onClose();
    } catch (e) {
      toast.error(e?.response?.data?.message || "Rates were not saved");
    } finally {
      setBusy(false);
    }
  };

  const c = pv?.counts;
  const todo = c ? c.change + c.fill : 0;
  const tabs = c ? [
    ["change", `Rate will change ${c.change}`, pv.change, "part"],
    ["fill", `Rate will be filled ${c.fill}`, pv.fill, "part"],
    ["missing", `Not in app ${c.not_in_app}`, pv.not_in_app, "plain"],
    ["bad", `No rate in file ${c.bad}`, pv.bad, "bad"],
  ] : [];
  const cur = tabs.find((t) => t[0] === tab);

  return (
    <Modal open={open} onClose={close} title="Rate Upload" size="wide"
      footer={(
        <div className="flex justify-end gap-2">
          <button type="button" className="btn-secondary" onClick={close} disabled={busy}>Cancel</button>
          {pv && (
            <button type="button" className="btn-primary" onClick={apply} disabled={busy || todo === 0}>
              {busy ? "Saving…" : todo ? `Yes, update ${todo.toLocaleString("en-IN")} rates` : "Nothing to update"}
            </button>
          )}
        </div>
      )}>
      <div className="space-y-4">
        <p className="text-sm text-slate-600 dark:text-slate-300">
          Pick any Excel that has a <b>Part No</b> (or Item Code) column and a <b>Rate</b> column — the
          store's Rate List works as it is. Only Part No and Rate are read; stock, UOM and every other
          field stay as they are. Parts made later take their rate from this list too.
        </p>
        <label className="flex items-center gap-3 border-2 border-dashed rounded-xl p-4 cursor-pointer hover:bg-slate-50 dark:hover:bg-slate-800 dark:border-slate-600">
          <FileSpreadsheet size={22} className="text-emerald-600" aria-hidden="true" />
          <span className="text-sm">{busy && !pv ? "Reading…" : file ? file.name : "Choose Excel file (.xlsx)"}</span>
          <input type="file" accept=".xlsx" className="hidden" disabled={busy}
            onChange={(e) => { pick(e.target.files?.[0]); e.target.value = ""; }} />
        </label>

        {pv && (
          <>
            <p className="text-xs text-slate-500">
              Sheet <b>{pv.sheet}</b>, headings on row {pv.header_row} · {c.rows.toLocaleString("en-IN")} parts with a rate ·
              {" "}{c.same.toLocaleString("en-IN")} already the same
              {c.clash ? ` · ${c.clash} Part No repeated with a different rate (the last row is used)` : ""}
            </p>
            <div className="flex flex-wrap gap-2" role="tablist">
              {tabs.map(([k, label]) => (
                <button key={k} type="button" role="tab" aria-selected={tab === k}
                  className={`px-3 py-1.5 rounded-full text-sm border ${tab === k ? "bg-red-600 text-white border-red-600" : "border-slate-300 dark:border-slate-600"}`}
                  onClick={() => setTab(k)}>{label}</button>
              ))}
            </div>
            {cur && <Rows rows={cur[2]} kind={cur[3]} />}
          </>
        )}
      </div>
    </Modal>
  );
}
