import React, { useEffect, useState } from "react";
import toast from "react-hot-toast";
import Modal from "../Modal.jsx";
import { spareStockService } from "../../services/spareStockService.js";
import { fmtDate, fmtStamp, num } from "../../lib/format.js";

// Opening stock from ERP's live stock, no Excel (2 Dec 2026: "erp k live stock
// se app chle hme manual stock file na upload karni pade opening stock k liye"
// - "baaki ka 0 kar de"). Preview first; Apply sets every active part's In
// Stock to ERP's closing stock, 0 where ERP does not list the part.
const rupees = (v) => (v == null ? "—" : `₹${Number(v).toLocaleString("en-IN", { maximumFractionDigits: 0 })}`);

export default function ErpOpeningDialog({ open, onClose, storeCode, onDone }) {
  const [pv, setPv] = useState(null);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [typed, setTyped] = useState("");
  const [done, setDone] = useState(null);

  useEffect(() => {
    if (!open) return undefined;
    let alive = true;
    setPv(null); setDone(null); setTyped(""); setLoading(true);
    spareStockService.erpOpeningPreview(storeCode)
      .then((r) => { if (alive) setPv(r.data.data); })
      .catch((e) => { if (alive) toast.error(e?.response?.data?.message || "Could not read ERP's stock"); })
      .finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
  }, [open, storeCode]);

  const apply = async () => {
    if (busy) return;
    setBusy(true);
    try {
      const r = (await spareStockService.erpOpeningApply(storeCode)).data;
      setDone(r.data);
      toast.success(r.message || "Opening stock set from ERP");
      onDone?.();
    } catch (e) {
      toast.error(e?.response?.data?.message || "Could not set the opening stock");
    } finally {
      setBusy(false);
    }
  };

  const canApply = pv && pv.erp_fresh && !pv.old_rows && !done && typed.trim().toUpperCase() === "ERP";
  return (
    <Modal open={open} onClose={busy ? () => {} : onClose} size="xl" title="Opening stock from ERP live stock"
      footer={<>
        <button type="button" className="btn-secondary" onClick={onClose} disabled={busy}>{done ? "Close" : "Cancel"}</button>
        {!done && (
          <button type="button" className="btn-primary" disabled={!canApply || busy} onClick={apply}>
            {busy ? "Setting stock…" : "Set opening stock"}
          </button>
        )}
      </>}>
      {loading && <p className="py-8 text-center text-sm text-slate-400">Reading ERP's stock…</p>}
      {!loading && pv && !done && (
        <div className="space-y-3 text-sm">
          <div className={`rounded-lg px-3 py-2 text-[12.5px] ${pv.erp_fresh
            ? "bg-sky-50 text-sky-800 dark:bg-sky-500/10 dark:text-sky-200"
            : "bg-rose-50 text-rose-700 dark:bg-rose-500/10 dark:text-rose-300"}`}>
            ERP stock read {pv.erp_read_at ? fmtStamp(pv.erp_read_at) : "never"}
            {pv.erp_age_minutes != null && <> ({num(pv.erp_age_minutes)} min ago)</>}
            {pv.count_as_of && <> · ERP figure of <b>{fmtDate(pv.count_as_of)}</b> — GRNs after it are added when accepted</>}
            {!pv.erp_fresh && <> · older than {pv.max_age_hours} hours — check the ERP connection first</>}
            {pv.old_rows > 0 && <> · the last read was partial ({num(pv.old_rows)} part(s) carry an older figure) — try after the next ERP read</>}
          </div>
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
            {[["Parts", pv.parts], ["Will change", pv.will_change], ["Same already", pv.unchanged],
              ["Not in ERP → 0", pv.to_zero]].map(([l, v]) => (
              <div key={l} className="rounded-lg border border-slate-200 px-3 py-2 dark:border-navy-700">
                <div className="text-[11px] text-slate-500">{l}</div>
                <div className="text-lg font-bold tabular text-slate-800 dark:text-white">{num(v)}</div>
              </div>
            ))}
          </div>
          <p className="text-[12.5px] text-slate-600 dark:text-slate-300">
            Stock value {rupees(pv.value_before)} → <b>{rupees(pv.value_after)}</b> (rated parts).
            {pv.under_inspection_parts > 0 && <> {num(pv.under_inspection_parts)} part(s) have material under QC in ERP — not in stock, added when quality accepts it.</>}
            {pv.label_parts > 0 && <span className="font-semibold text-rose-600"> {num(pv.label_parts)} part(s) have more QR labels on the shelf than ERP's stock — their {num(pv.labels_cancel)} oldest label(s) will be cancelled (taken as issued), so labels match the stock.</span>}
          </p>
          {pv.rows.length > 0 && (
            <div className="max-h-[45vh] overflow-auto rounded-lg border border-slate-200 dark:border-navy-700">
              <table className="w-full text-left text-[12px]">
                <thead className="text-[10.5px] uppercase tracking-wide text-slate-500">
                  <tr>
                    <th className="px-2 py-1.5">Part No</th><th className="px-2 py-1.5">Item Description</th>
                    <th className="px-2 py-1.5 text-right">App now</th><th className="px-2 py-1.5 text-right">ERP</th>
                    <th className="px-2 py-1.5 text-right">Change</th><th className="px-2 py-1.5 text-right">Value</th>
                    <th className="px-2 py-1.5">Note</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-slate-100 dark:divide-navy-800">
                  {pv.rows.map((r) => (
                    <tr key={r.part_id} className={r.labels_cancel ? "bg-rose-50/60 dark:bg-rose-500/[0.06]" : ""}>
                      <td className="px-2 py-1 font-mono">{r.part_no}</td>
                      <td className="max-w-[220px] truncate px-2 py-1 text-slate-500" title={r.item_description}>{r.item_description}</td>
                      <td className="px-2 py-1 text-right tabular">{r.app_qty == null ? "not counted" : num(r.app_qty)}</td>
                      <td className="px-2 py-1 text-right tabular font-semibold">{num(r.erp_qty)}</td>
                      <td className={`px-2 py-1 text-right tabular ${r.change < 0 ? "text-rose-600" : "text-emerald-700"}`}>{r.change > 0 ? "+" : ""}{num(r.change)}</td>
                      <td className="px-2 py-1 text-right tabular">{rupees(r.value_change)}</td>
                      <td className="px-2 py-1 text-[11px] text-slate-500">
                        {r.labels_cancel ? `${num(r.labels_cancel)} oldest label(s) (${num(r.labels_cancel_qty)}) cancelled` : !r.in_erp ? "not in ERP → 0" : r.under_insp ? `${num(r.under_insp)} in QC` : ""}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          <label className="block text-[12.5px] font-semibold text-slate-700 dark:text-slate-200">
            Type <span className="font-mono">ERP</span> to set every part's In Stock to ERP's figure
            <input className="input-field mt-1 w-40 font-mono uppercase" value={typed} onChange={(e) => setTyped(e.target.value)}
              disabled={!pv.erp_fresh} autoComplete="off" />
          </label>
        </div>
      )}
      {done && (
        <div className="space-y-2 text-sm">
          <p className="font-semibold text-emerald-700 dark:text-emerald-300">
            Done — {num(done.updated)} part(s) changed, {num(done.unchanged)} already the same.
          </p>
          <p className="text-[12.5px] text-slate-600 dark:text-slate-300">
            Counted as of {fmtDate(done.count_as_of)} · ledger reference <span className="font-mono">{done.reference}</span>
            {done.qc_waiting_noted > 0 && <> · {num(done.qc_waiting_noted)} GRN line(s) in QC noted, added when accepted</>}
          </p>
          {done.labels?.length > 0 && (
            <p className="text-[12.5px] text-rose-600">
              {num(done.labels_cancelled)} oldest label(s) cancelled to match ERP's stock: {done.labels.slice(0, 8).map((b) => b.part_no).join(", ")}
              {done.labels.length > 8 ? ` and ${done.labels.length - 8} more` : ""}
            </p>
          )}
        </div>
      )}
    </Modal>
  );
}
